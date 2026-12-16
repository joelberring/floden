"""Ett inbäddat höjdraster (`floden-hojdraster/v1`): bearbetad terräng i ett planförslag.

En terräng ur en 3D-modell (eller annan markprojektering) läggs i förslaget som en K9 `markhojd`
med egenskapen `terrang`. Rastret bäddas in i ändringen, så att scenariot och dess nyckel bär hela
indata (inga sökvägar), och kodas kompakt:

- höjden i millimeter (`skala_m` = 0,001) som heltal över `noll_m`, radvis, zlib och base64:
  `typ` `u2` (uint16, 65535 = saknas) när spannet är under 65,5 m, annars `u4` (uint32);
- `transform` = `(dx, 0, x_min, 0, -dy, y_max)` i EPSG:3011, höjder i m RH 2000.

Millimeter och inte centimeter: avrundning på ±5 mm på plana ytor räckte för att flytta överfall
och ge falska fynd i skarvkontrollen där terrängen och befintlig mark är lika.

`forbered_terrang` gör ett råraster från importen färdigt för ett förslag: samplar om till
cellstorleken, fyller hål inne i terrängen med närmaste värde (t.ex. under hus där modellen
saknar mark) och ger ytans yttre kant som polygon.
Själva tillämpningen (mjuk skarv mot befintlig mark) sker i `lapp.markniva`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
import threading
import zlib
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from lapp.kontrakt import LappFel

FORMAT_HOJDRASTER = "floden-hojdraster/v1"
SKALA_M = 0.001
"""Millimeter: centimeter räckte inte, ±5 mm på plana ytor flyttade överfall i skarvkontrollen."""
SAKNAS = {"u2": 0xFFFF, "u4": 0xFFFFFFFF}
"""Värdet för saknad höjd per heltalstyp: `u2` när spannet ryms (< 65,5 m), annars `u4`."""
#: Högst så många celler (rutnätets bredd × höjd): 4 miljoner ger högst cirka 8 MB okomprimerat
#: i förslaget, t.ex. 2 × 2 km med 1 m celler.
MAX_CELLER = 4_000_000
_CACHE_MAX = 8
_cache: OrderedDict[str, tuple[NDArray[np.float32], tuple[float, ...]]] = OrderedDict()
_cache_las = threading.Lock()


def koda_hojdraster(
    hojd_m: NDArray[np.floating[Any]], transform: tuple[float, float, float, float, float, float]
) -> dict[str, Any]:
    """Kodar ett höjdraster (NaN = saknas) till `floden-hojdraster/v1`."""
    z = np.asarray(hojd_m, dtype=np.float64)
    if z.ndim != 2 or z.size == 0:
        raise LappFel("Höjdrastret måste vara tvådimensionellt och icke-tomt.")
    if z.size > MAX_CELLER:
        raise LappFel(f"Höjdrastret har fler än {MAX_CELLER} celler; välj större celler.")
    fin = np.isfinite(z)
    if not np.any(fin):
        raise LappFel("Höjdrastret saknar höjder.")
    noll = math.floor(float(z[fin].min()) * 100.0) / 100.0
    steg = np.rint((z[fin] - noll) / SKALA_M).astype(np.int64)
    typ = "u2" if int(steg.max()) < SAKNAS["u2"] else "u4"
    if int(steg.max()) >= SAKNAS["u4"]:
        raise LappFel("Höjdrastrets spann är för stort.")
    heltal = np.full(z.shape, SAKNAS[typ], dtype=np.int64)
    heltal[fin] = steg
    data = zlib.compress(heltal.astype(f"<{typ}").tobytes(), 9)
    dx, _, x0, _, ndy, y0 = (float(v) for v in transform)
    if not (dx > 0 and ndy < 0 and all(math.isfinite(v) for v in (dx, x0, ndy, y0))):
        raise LappFel("Höjdrastrets transform måste vara (dx, 0, x_min, 0, -dy, y_max).")
    return {
        "format": FORMAT_HOJDRASTER,
        "transform": [dx, 0.0, x0, 0.0, ndy, y0],
        "bredd": int(z.shape[1]),
        "hojd": int(z.shape[0]),
        "noll_m": noll,
        "skala_m": SKALA_M,
        "typ": typ,
        "data": base64.b64encode(data).decode("ascii"),
    }


def avkoda_hojdraster(
    d: Mapping[str, Any],
) -> tuple[NDArray[np.float32], tuple[float, float, float, float, float, float]]:
    """Avkodar `floden-hojdraster/v1` till (höjd m RH 2000 med NaN, transform). Cachas."""
    if not isinstance(d, Mapping) or d.get("format") != FORMAT_HOJDRASTER:
        raise LappFel(f"Terrängen måste vara ett objekt med format '{FORMAT_HOJDRASTER}'.")
    data = d.get("data")
    if not isinstance(data, str) or not data:
        raise LappFel("Terrängen saknar data.")
    nyckel = hashlib.sha256(
        f"{d.get('transform')}|{d.get('bredd')}|{d.get('hojd')}|{d.get('noll_m')}|"
        f"{d.get('skala_m')}|{d.get('typ')}|".encode()
        + data.encode("ascii", errors="replace")
    ).hexdigest()
    with _cache_las:
        if nyckel in _cache:
            _cache.move_to_end(nyckel)
            z_c, t_c = _cache[nyckel]
            return z_c, t_c  # type: ignore[return-value]
    try:
        bredd, hojd = int(d["bredd"]), int(d["hojd"])
        noll, skala = float(d["noll_m"]), float(d.get("skala_m", SKALA_M))
        typ = str(d.get("typ", "u2"))
        t = tuple(float(v) for v in d["transform"])
    except (KeyError, TypeError, ValueError) as exc:
        raise LappFel(f"Terrängens huvud är ogiltigt: {exc}") from exc
    if (
        len(t) != 6
        or bredd < 1
        or hojd < 1
        or bredd * hojd > MAX_CELLER
        or not (t[0] > 0 and t[4] < 0)
        or not all(math.isfinite(v) for v in (*t, noll, skala))
        or skala <= 0
        or typ not in SAKNAS
    ):
        raise LappFel("Terrängens storlek, transform eller skala är ogiltig.")
    storlek = bredd * hojd * (2 if typ == "u2" else 4)
    try:
        ra = zlib.decompress(base64.b64decode(data, validate=True), bufsize=storlek)
    except (binascii.Error, ValueError, zlib.error) as exc:
        raise LappFel(f"Terrängens data kan inte avkodas: {exc}") from exc
    if len(ra) != storlek:
        raise LappFel("Terrängens data har fel längd.")
    heltal = np.frombuffer(ra, dtype=f"<{typ}").reshape(hojd, bredd)
    z = np.where(heltal == SAKNAS[typ], np.nan, noll + heltal.astype(np.float64) * skala).astype(
        np.float32
    )
    z.setflags(write=False)
    transform = (t[0], 0.0, t[2], 0.0, t[4], t[5])
    with _cache_las:
        _cache[nyckel] = (z, transform)
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return z, transform


def sampla(
    d: Mapping[str, Any], x: NDArray[np.float64], y: NDArray[np.float64]
) -> NDArray[np.float64]:
    """Bilinjär höjd ur rastret i punkterna (cellmitt); NaN utanför eller där en granne saknas."""
    z, (dx, _, x0, _, ndy, y0) = avkoda_hojdraster(d)
    h, b = z.shape
    gx = (np.asarray(x, dtype=np.float64) - x0) / dx - 0.5
    gy = (np.asarray(y, dtype=np.float64) - y0) / ndy - 0.5
    ute = (gx < -0.5) | (gy < -0.5) | (gx > b - 0.5) | (gy > h - 0.5) | ~np.isfinite(gx + gy)
    gx = np.clip(np.nan_to_num(gx), 0.0, b - 1.0)
    gy = np.clip(np.nan_to_num(gy), 0.0, h - 1.0)
    k0 = np.minimum(np.floor(gx).astype(np.int64), max(b - 2, 0))
    r0 = np.minimum(np.floor(gy).astype(np.int64), max(h - 2, 0))
    k1 = np.minimum(k0 + 1, b - 1)
    r1 = np.minimum(r0 + 1, h - 1)
    fx, fy = gx - k0, gy - r0
    zf = z.astype(np.float64)
    ut = (zf[r0, k0] * (1 - fx) + zf[r0, k1] * fx) * (1 - fy) + (
        zf[r1, k0] * (1 - fx) + zf[r1, k1] * fx
    ) * fy
    ut[ute] = np.nan
    return np.asarray(ut, dtype=np.float64)


@dataclass(frozen=True)
class FordeladTerrang:
    """En terräng färdig att läggas i ett förslag."""

    terrang: dict[str, Any]
    """`floden-hojdraster/v1`."""
    polygon: tuple[tuple[float, float], ...]
    """Terrängytans yttre kant (EPSG:3011), sluten ring."""
    cellstorlek_m: float
    celler: int
    fyllda_celler: int
    area_m2: float
    kodad_byte: int

    def som_dict(self) -> dict[str, Any]:
        return {
            "cellstorlek_m": self.cellstorlek_m,
            "celler": self.celler,
            "fyllda_celler": self.fyllda_celler,
            "area_m2": self.area_m2,
            "kodad_byte": self.kodad_byte,
        }


def _polygoner(g: Any) -> list[Any]:
    """Polygonerna i en geometri (Polygon, MultiPolygon eller GeometryCollection)."""
    from shapely.geometry import Polygon  # noqa: PLC0415

    if isinstance(g, Polygon):
        return [] if g.is_empty else [g]
    return [p for d in getattr(g, "geoms", []) for p in _polygoner(d)]


def forbered_terrang(
    hojd_m: NDArray[np.floating[Any]],
    transform: tuple[float, float, float, float, float, float],
    *,
    cellstorlek_m: float,
    min_del_andel: float = 0.01,
) -> FordeladTerrang:
    """Samplar om en terräng till `cellstorlek_m`, fyller hål och ger ytans kant.

    Ytan är unionen av de sammanhängande delar som har minst `min_del_andel` av cellerna (små
    lösa flak tas bort); hål inne i ytan fylls med närmaste höjd. Kanten förenklas med en halv
    cell och flyttas en halv cell inåt, så att den ligger där rastret har höjd.
    """
    from scipy import ndimage  # noqa: PLC0415
    from shapely.geometry import Polygon, shape  # noqa: PLC0415
    from shapely.ops import unary_union  # noqa: PLC0415

    if not (math.isfinite(cellstorlek_m) and cellstorlek_m > 0):
        raise LappFel("cellstorlek_m måste vara > 0.")
    z_in = np.asarray(hojd_m, dtype=np.float64)
    dx_in, _, x0, _, ndy_in, y0 = (float(v) for v in transform)
    bredd_m = z_in.shape[1] * dx_in
    hojd_m_ut = z_in.shape[0] * -ndy_in
    b = max(1, math.ceil(bredd_m / cellstorlek_m))
    h = max(1, math.ceil(hojd_m_ut / cellstorlek_m))
    if b * h > MAX_CELLER:
        raise LappFel(f"Terrängen blir {b} × {h} celler med {cellstorlek_m} m; välj större celler.")
    t_ut = (cellstorlek_m, 0.0, x0, 0.0, -cellstorlek_m, y0)
    # Omsampling: medel av de fina celler som ligger i varje grov cell (NaN räknas inte).
    if abs(cellstorlek_m - dx_in) < 1e-9 and abs(cellstorlek_m + ndy_in) < 1e-9:
        z = z_in.copy()
    elif cellstorlek_m < max(dx_in, -ndy_in):
        # Finare än indata: närmaste cell (ett medel skulle lämna tomma celler mellan de fina).
        ki = ((np.arange(b) + 0.5) * cellstorlek_m / dx_in).astype(int)
        ri = ((np.arange(h) + 0.5) * cellstorlek_m / -ndy_in).astype(int)
        ki, ri = np.clip(ki, 0, z_in.shape[1] - 1), np.clip(ri, 0, z_in.shape[0] - 1)
        z = z_in[np.ix_(ri, ki)]
    else:
        kol = ((np.arange(z_in.shape[1]) + 0.5) * dx_in // cellstorlek_m).astype(int)
        rad = ((np.arange(z_in.shape[0]) + 0.5) * -ndy_in // cellstorlek_m).astype(int)
        kol, rad = np.clip(kol, 0, b - 1), np.clip(rad, 0, h - 1)
        rr, kk = np.meshgrid(rad, kol, indexing="ij")
        fin = np.isfinite(z_in)
        summa = np.zeros((h, b))
        antal = np.zeros((h, b))
        np.add.at(summa, (rr[fin], kk[fin]), z_in[fin])
        np.add.at(antal, (rr[fin], kk[fin]), 1.0)
        with np.errstate(invalid="ignore", divide="ignore"):
            z = np.where(antal > 0, summa / antal, np.nan)
    finns = np.isfinite(z)
    if not np.any(finns):
        raise LappFel("Terrängen saknar höjder.")
    etiketter, _ = ndimage.label(finns)
    storlek = np.bincount(etiketter.ravel())[1:]
    behall = np.flatnonzero(storlek >= max(1, min_del_andel * storlek.sum())) + 1
    yta = ndimage.binary_fill_holes(np.isin(etiketter, behall))
    hal = yta & ~finns
    if np.any(hal):
        _, (ri, ki) = ndimage.distance_transform_edt(~finns, return_indices=True)
        z = z.copy()
        z[hal] = z[ri[hal], ki[hal]]
    z[~yta] = np.nan

    # Ytans kant i cellkoordinater, sedan till EPSG:3011.
    import rasterio.features  # noqa: PLC0415
    from rasterio.transform import Affine  # noqa: PLC0415

    aff = Affine(cellstorlek_m, 0.0, x0, 0.0, -cellstorlek_m, y0)
    delar = [
        shape(g)
        for g, v in rasterio.features.shapes(yta.astype(np.uint8), mask=yta, transform=aff)
        if v == 1
    ]
    # Cellpolygoner som möts i ett hörn kan ge en GeometryCollection; den största polygonen är ytan.
    union = unary_union([Polygon(p.exterior).buffer(0) for p in delar])
    storsta = max(_polygoner(union), key=lambda g: g.area, default=None)
    if storsta is None:
        raise LappFel("Terrängytan är för liten för den valda cellstorleken.")
    kant = Polygon(storsta.exterior).buffer(-0.5 * cellstorlek_m).simplify(0.5 * cellstorlek_m)
    kant = max(_polygoner(kant), key=lambda g: g.area, default=Polygon())
    if kant.is_empty or kant.area <= 0:
        raise LappFel("Terrängytan är för liten för den valda cellstorleken.")
    ring = tuple((float(x), float(y)) for x, y in kant.exterior.coords)
    kodad = koda_hojdraster(z, t_ut)
    return FordeladTerrang(
        terrang=kodad,
        polygon=ring,
        cellstorlek_m=float(cellstorlek_m),
        celler=int(np.count_nonzero(yta)),
        fyllda_celler=int(np.count_nonzero(hal)),
        area_m2=float(kant.area),
        kodad_byte=len(kodad["data"]),
    )
