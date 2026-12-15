"""Närfält för fasadpunkter: närmaste byggnader räknas mot fotavtrycken, inte mot rastret.

Nära en fasadpunkt ger rastreringen av byggnader på ett `cell_m`-rutnät stora vinkelfel: en
snedställd vägg blir en trappa som sticker ut upp till en halv cellprojektion, och i hörn och
indragningar ligger den trappan bara någon meter från punkten. Radiance-valideringen på Haga
(2026-12-15) visade att de största VSC-felen (upp till 6,4 procentenheter) satt på punkter under
1,1 m från ett hörn i fotavtrycket.

Här räknas horisonten därför i tre delar och den största vinkeln gäller:

1. **Byggnader inom `radie_m`:** exakt mot fotavtrycken (yttre ring och hål) som lodräta prismor
   med platt tak på `takhojd_rh2000`, samma geometri som K1 v2 och Radiance-exporten använder.
   Vinkeln är `atan((tak - z0) / d)` där `d` är avståndet längs strålen till fotavtrycket.
2. **Mark inom `radie_m`:** samma raster, men med byggnadscellerna satta till bar mark
   (`terrang_z_m`), så att terräng och vegetation i närområdet finns kvar.
3. **Allt bortom `radie_m`:** det vanliga rastret (`horisont_mipmap` med `start_avstand_m`).

Utan `terrang_z_m` (K1 v1) går det inte att skilja byggnad från mark, och närfältet används inte.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np
import shapely
from numpy.typing import NDArray

from dagsljus.horisont import Hojdfalt, MaxPyramid, horisont_mipmap

STANDARD_NARFALT_RADIE_M = 50.0
"""Radie (m) inom vilken byggnader räknas mot fotavtrycken.

Trappan i en rastrerad snedställd vägg sticker ut upp till en halv cellprojektion, och strålar
som går nästan längs en sådan vägg träffar trappan långt före väggen. På 10 m kvarstod därför
fel nära 0,9 procentenheter i ett syntetiskt L-hus (15 m högt, vridet 15–45°); på 50 m försvann
de (`tests/dagsljus/test_narfalt.py`). Bortom 50 m är vinkelfelet från en halv cell under 0,2°.
"""

_MIN_AVSTAND_M = 1e-3


@dataclass(frozen=True)
class Narfalt:
    """Fotavtryck och markfält för närfältet kring fasadpunkter."""

    radie_m: float
    polygoner: NDArray[Any]  # shapely.Polygon per byggnad
    tak_rh2000: NDArray[np.float64]
    trad: Any  # shapely.STRtree över polygonerna
    falt_utan_byggnader: Hojdfalt
    pyramid_utan_byggnader: MaxPyramid

    def horisont(
        self,
        x_m: NDArray[np.float64],
        y_m: NDArray[np.float64],
        z0_m: NDArray[np.float64],
        phi_rad: NDArray[np.float64],
    ) -> NDArray[np.float64]:
        """Horisontvinkel (rad) från byggnader och mark inom `radie_m` för varje stråle."""
        x_m, y_m, z0_m, phi_rad = (
            np.atleast_1d(np.asarray(a, dtype=np.float64)) for a in (x_m, y_m, z0_m, phi_rad)
        )
        mark = horisont_mipmap(
            self.falt_utan_byggnader,
            x_m,
            y_m,
            z0_m,
            phi_rad,
            self.radie_m,
            pyramid=self.pyramid_utan_byggnader,
        ).h_rad
        return np.maximum(mark, self._byggnader(x_m, y_m, z0_m, phi_rad))

    def _byggnader(
        self,
        x_m: NDArray[np.float64],
        y_m: NDArray[np.float64],
        z0_m: NDArray[np.float64],
        phi_rad: NDArray[np.float64],
    ) -> NDArray[np.float64]:
        n = x_m.size
        tan_max = np.zeros(n)
        if n == 0 or self.polygoner.size == 0:
            return tan_max
        x1 = x_m + self.radie_m * np.sin(phi_rad)
        y1 = y_m + self.radie_m * np.cos(phi_rad)
        coords = np.stack([np.stack([x_m, y_m], axis=1), np.stack([x1, y1], axis=1)], axis=1)
        stralar = shapely.linestrings(coords)
        si, bi = self.trad.query(stralar, predicate="intersects")
        if si.size == 0:
            return tan_max
        dz = self.tak_rh2000[bi] - z0_m[si]
        hog = dz > 0.0
        si, bi, dz = si[hog], bi[hog], dz[hog]
        if si.size == 0:
            return tan_max
        snitt = shapely.intersection(stralar[si], self.polygoner[bi])
        start = shapely.points(x_m[si], y_m[si])
        d = np.maximum(shapely.distance(start, snitt), _MIN_AVSTAND_M)
        np.maximum.at(tan_max, si, dz / d)
        return np.arctan(tan_max)


def bygg_narfalt(
    falt: Hojdfalt,
    byggnader: Iterable[Any],
    radie_m: float = STANDARD_NARFALT_RADIE_M,
) -> Narfalt | None:
    """Närfält över `falt` för byggnaderna (`ByggnadsPost`: `polygon`, `hal`, `takhojd_rh2000`).

    Ger `None` när närfältet inte kan eller ska användas: `radie_m <= 0` eller ett fält utan
    `terrang_z_m`.
    """
    if not (math.isfinite(radie_m) and radie_m > 0.0) or falt.terrang_z_m is None:
        return None
    poly: list[Any] = []
    tak: list[float] = []
    for b in byggnader:
        p = shapely.Polygon(b.polygon, list(b.hal))
        if not p.is_valid:
            p = shapely.make_valid(p)
        if p.is_empty:
            continue
        poly.append(p)
        tak.append(float(b.takhojd_rh2000))
    polygoner = np.array(poly, dtype=object)
    terr = np.asarray(falt.terrang_z_m, dtype=np.float64)
    z = np.asarray(falt.z_m, dtype=np.float64)
    if polygoner.size:
        # Celler vars mittpunkt ligger i (eller inom en halv celldiagonal från) ett fotavtryck
        # och som står över marken är byggnad i rastret: sätt dem till bar mark.
        rad, kol = np.nonzero(z - terr > 1e-3)
        cx = falt.x_min_m + (kol + 0.5) * falt.cell_m
        cy = falt.y_max_m - (rad + 0.5) * falt.cell_m
        unionen = shapely.union_all(polygoner).buffer(0.5 * math.sqrt(2.0) * falt.cell_m)
        shapely.prepare(unionen)
        i_bygg = shapely.contains_xy(unionen, cx, cy)
        z = z.copy()
        z[rad[i_bygg], kol[i_bygg]] = terr[rad[i_bygg], kol[i_bygg]]
    utan = Hojdfalt(
        z_m=z.astype(falt.z_m.dtype, copy=False),
        cell_m=falt.cell_m,
        x_min_m=falt.x_min_m,
        y_max_m=falt.y_max_m,
        terrang_z_m=falt.terrang_z_m,
    )
    return Narfalt(
        radie_m=float(radie_m),
        polygoner=polygoner,
        tak_rh2000=np.asarray(tak, dtype=np.float64),
        trad=shapely.STRtree(polygoner),
        falt_utan_byggnader=utan,
        pyramid_utan_byggnader=MaxPyramid.bygg(utan),
    )
