"""Fasadpunkter (kontrakt K11): mätpunkter längs fasader, genererade ur byggnadsregistret.

Punkterna ingår inte i K1; de skapas av den här funktionen så att dagsljus, buller och luft får
samma punkter. Per fasadsegment (en kant i polygonen) läggs `ceil(L / steg_m)` punkter mitt i lika
långa delsegment; per våning en punkt på höjden
`lokal_mark + (v - 1) * vaningshojd_m + hojd_over_golv_m`.

`lokal_mark` är terrängen (`terrang.tif`, marken utan byggnader) i cellen `markprov_m` utanför
fasaden längs normalen, inte byggnadens `markhojd_rh2000`. I en slänt får nedförssidan därför
fler våningar och uppförssidan färre, och punkterna hamnar på fönsterhöjd över marken utanför.
Finns ingen terräng där (utanför rutorna eller NaN) används byggnadens markhöjd och punkten
märks med `mark_kalla = "byggnad"`.
Normalen pekar ut från byggnaden (in i innergårdar för hål). Fasader som sitter mot en annan
byggnad (gemensam brandvägg) ges inga punkter.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from numpy.typing import NDArray

from karna.geometri.lasa import RutaLike, alla_byggnader, las_terrang
from karna.geometri.rasterfil import GeometriFel
from markmodell.byggnadsregister import ByggnadsPost, Ring
from testsvit.k1_io import GeoTransformInfo

KONTRAKT_K11 = "K11/v2"
GRANNTEST_AVSTAND_M = 0.05
MARKPROV_AVSTAND_M = 0.5
"""Hur långt utanför fasaden (längs normalen) den lokala marken läses."""
MARK_KALLA_TERRANG = "terrang"
MARK_KALLA_BYGGNAD = "byggnad"


@dataclass(frozen=True)
class Fasadpunkter:
    """Kolumner som numpy-arrayer, lika långa. Se K11 i `docs/DATAKONTRAKT.md`."""

    fasadpunkt_id: NDArray[np.str_]
    byggnad_id: NDArray[np.str_]
    vaning: NDArray[np.int32]
    e_m: NDArray[np.float64]
    n_m: NDArray[np.float64]
    z_rh2000: NDArray[np.float64]
    hojd_over_mark_m: NDArray[np.float64]
    normal_azimut_grader: NDArray[np.float64]
    normal_e: NDArray[np.float64]
    normal_n: NDArray[np.float64]
    delbredd_m: NDArray[np.float64]
    mark_rh2000: NDArray[np.float64]
    mark_kalla: NDArray[np.str_]

    def __len__(self) -> int:
        return int(self.e_m.size)

    def till_geodataframe(self) -> Any:
        import geopandas as gpd

        return gpd.GeoDataFrame(
            {
                "fasadpunkt_id": self.fasadpunkt_id,
                "byggnad_id": self.byggnad_id,
                "vaning": self.vaning,
                "z_rh2000": self.z_rh2000,
                "hojd_over_mark_m": self.hojd_over_mark_m,
                "normal_azimut_grader": self.normal_azimut_grader,
                "normal_e": self.normal_e,
                "normal_n": self.normal_n,
                "delbredd_m": self.delbredd_m,
                "mark_rh2000": self.mark_rh2000,
                "mark_kalla": self.mark_kalla,
            },
            geometry=gpd.points_from_xy(self.e_m, self.n_m),
            crs="EPSG:3011",
        )

    def skriv_geoparquet(self, sokvag: str | Path) -> Path:
        mal = Path(sokvag)
        mal.parent.mkdir(parents=True, exist_ok=True)
        self.till_geodataframe().to_parquet(mal)
        return mal


def _kanter(post: ByggnadsPost) -> list[tuple[int, int, tuple[float, float], tuple[float, float]]]:
    """(ring, kant, start, slut) med yttre ring moturs och hål medurs (utåt = till höger)."""
    ut = []
    ringar: list[Ring] = [post.polygon, *post.hal]
    for r, ring in enumerate(ringar):
        for i, a in enumerate(ring):
            ut.append((r, i, a, ring[(i + 1) % len(ring)]))
    return ut


class _Terrang:
    """Terrängen i flera rutor; läses en gång per ruta, första rutan som täcker punkten gäller."""

    def __init__(self, rutor: Sequence[RutaLike]) -> None:
        self._rutor = list(rutor)
        self._cache: dict[int, tuple[NDArray[np.float32], GeoTransformInfo]] = {}

    def _ruta(self, i: int) -> tuple[NDArray[np.float32], GeoTransformInfo]:
        if i not in self._cache:
            self._cache[i] = las_terrang(self._rutor[i])
        return self._cache[i]

    def z(self, e: float, n: float) -> float | None:
        for i in range(len(self._rutor)):
            data, geo = self._ruta(i)
            kol = math.floor((e - geo.x_min) / geo.pixelstorlek_x)
            rad = math.floor((geo.y_max - n) / geo.pixelstorlek_y)
            if 0 <= rad < geo.hojd and 0 <= kol < geo.bredd:
                v = float(data[rad, kol])
                if math.isfinite(v):
                    return v
        return None


def fasadpunkter(
    rutor: Sequence[RutaLike],
    steg_m: float,
    vaningshojd_m: float,
    *,
    hojd_over_golv_m: float = 1.5,
    markprov_m: float = MARKPROV_AVSTAND_M,
) -> Fasadpunkter:
    """Fasadpunkter för alla byggnader i `rutor`, en gång per `byggnad_id` (sorterat på id).

    En byggnad som finns i flera rutor ger punkter en gång. Våningarna räknas från den lokala
    marken (terrängen `markprov_m` utanför fasaden). Antal våningar: registrets `vaningar` plus
    de hela våningar som marken ligger under byggnadens markhöjd, annars
    `max(1, floor((takhojd - lokal_mark) / vaningshojd_m))`; punkter vid eller över taket
    utelämnas, så en fasad där marken når taket får inga punkter.
    """
    if not (math.isfinite(steg_m) and steg_m > 0.0):
        raise GeometriFel(f"steg_m måste vara > 0, fick {steg_m}.")
    if not (math.isfinite(vaningshojd_m) and vaningshojd_m > 0.0):
        raise GeometriFel(f"vaningshojd_m måste vara > 0, fick {vaningshojd_m}.")
    if not (math.isfinite(markprov_m) and markprov_m >= 0.0):
        raise GeometriFel(f"markprov_m måste vara >= 0, fick {markprov_m}.")
    terrang = _Terrang(rutor)
    register = alla_byggnader(list(rutor))
    ordnade = [register[k] for k in sorted(register)]
    geoms = [b.geometri() for b in ordnade]
    traed = shapely.STRtree(geoms)

    kol: dict[str, list[Any]] = {
        k: []
        for k in (
            "id", "bid", "vaning", "e", "n", "z", "h", "az", "ne", "nn", "dl", "mz", "mk"
        )
    }
    for idx, post in enumerate(ordnade):
        tak = post.takhojd_rh2000
        grannar = [
            int(j) for j in traed.query(shapely.box(*geoms[idx].bounds).buffer(0.2)) if j != idx
        ]
        for r, k, (x0, y0), (x1, y1) in _kanter(post):
            dx, dy = x1 - x0, y1 - y0
            langd = math.hypot(dx, dy)
            if langd <= 0.0:
                continue
            ux, uy = dx / langd, dy / langd
            nx, ny = uy, -ux  # höger om färdriktningen = utåt
            antal = max(1, math.ceil(langd / steg_m - 1e-9))
            az = math.degrees(math.atan2(nx, ny)) % 360.0
            for i in range(antal):
                t = (i + 0.5) / antal
                px, py = x0 + dx * t, y0 + dy * t
                if grannar:
                    qx = np.array([px + nx * GRANNTEST_AVSTAND_M])
                    qy = np.array([py + ny * GRANNTEST_AVSTAND_M])
                    if any(bool(shapely.contains_xy(geoms[j], qx, qy)[0]) for j in grannar):
                        continue
                lokal = terrang.z(px + nx * markprov_m, py + ny * markprov_m)
                if lokal is None:
                    mark, mark_kalla = post.markhojd_rh2000, MARK_KALLA_BYGGNAD
                else:
                    mark, mark_kalla = lokal, MARK_KALLA_TERRANG
                if post.vaningar is not None and post.vaningar > 0:
                    under = max(0, math.floor((post.markhojd_rh2000 - mark) / vaningshojd_m + 1e-9))
                    antal_vaningar = post.vaningar + under
                else:
                    antal_vaningar = max(1, math.floor((tak - mark) / vaningshojd_m + 1e-9))
                for v in range(1, antal_vaningar + 1):
                    h = (v - 1) * vaningshojd_m + hojd_over_golv_m
                    if mark + h >= tak:
                        break
                    kol["id"].append(f"{post.byggnad_id}:{r}-{k}-{i}:{v}")
                    kol["bid"].append(post.byggnad_id)
                    kol["vaning"].append(v)
                    kol["e"].append(px)
                    kol["n"].append(py)
                    kol["z"].append(mark + h)
                    kol["h"].append(h)
                    kol["az"].append(az)
                    kol["ne"].append(nx)
                    kol["nn"].append(ny)
                    kol["dl"].append(langd / antal)
                    kol["mz"].append(mark)
                    kol["mk"].append(mark_kalla)
    return Fasadpunkter(
        fasadpunkt_id=np.array(kol["id"], dtype=np.str_),
        byggnad_id=np.array(kol["bid"], dtype=np.str_),
        vaning=np.array(kol["vaning"], dtype=np.int32),
        e_m=np.array(kol["e"], dtype=np.float64),
        n_m=np.array(kol["n"], dtype=np.float64),
        z_rh2000=np.array(kol["z"], dtype=np.float64),
        hojd_over_mark_m=np.array(kol["h"], dtype=np.float64),
        normal_azimut_grader=np.array(kol["az"], dtype=np.float64),
        normal_e=np.array(kol["ne"], dtype=np.float64),
        normal_n=np.array(kol["nn"], dtype=np.float64),
        delbredd_m=np.array(kol["dl"], dtype=np.float64),
        mark_rh2000=np.array(kol["mz"], dtype=np.float64),
        mark_kalla=np.array(kol["mk"], dtype=np.str_),
    )
