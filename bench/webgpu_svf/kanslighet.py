"""Varför SVF avvek 0,0126 i webbläsarprovet 2026-11-23 (docs/SNABBSKISS-PLAN.md, punkt 2).

Emulerar `dagsljus_horisont.wgsl` i f32 på CPU (samma stegning, en riktning i taget över hela
fältet) på provfallet `dagsljus-kvarter300` och jämför med serverns f64-facit
(`benchmark.provfall`).
Sedan störs riktningsvektorn (ex, ey) med lika fördelat brus av olika storlek, som ett grafikkort
vars `sin`/`cos` är mindre exakta (WGSL tillåter absolut fel 2^-11 i [-pi, pi]), med och utan
"diagonalsnäpp" (|ex| och |ey| sätts lika när de skiljer mindre än 1e-3).

    PYTHONPATH=src python bench/webgpu_svf/kanslighet.py      # ca 1 min

Inga tal härifrån används som resultat; skriptet mäter bara känsligheten. Sedan etapp 1 (2026-12-04)
räknas riktningarna på processorn och skickas till skuggaren; skriptet visar läget före det.
"""

from __future__ import annotations

import math

import numpy as np
from numpy.typing import NDArray

from benchmark.provfall import dagsljus_facit, dagsljus_indata_kvarter300

f = np.float32
SNAPP_TOL = 1e-3


def sekvens(ex: float, ey: float, rmax: float, snapp: bool) -> list[tuple[int, int, np.float32]]:
    """Stegningen i `horisont_riktning` (WGSL), i f32. Samma följd gäller alla celler."""
    if snapp and abs(abs(ex) - abs(ey)) < SNAPP_TOL:
        m = (abs(ex) + abs(ey)) / 2
        ex, ey = math.copysign(m, ex), math.copysign(m, ey)
    fx_, fy_ = f(ex), f(ey)
    if abs(fx_) < f(1e-6):
        fx_ = f(0)
    if abs(fy_) < f(1e-6):
        fy_ = f(0)
    aex, aey = abs(fx_), abs(fy_)
    sx = 1 if fx_ >= 0 else -1
    sy = 1 if fy_ >= 0 else -1
    tdx = f(1) / aex if fx_ != 0 else f(1e30)
    tdy = f(1) / aey if fy_ != 0 else f(1e30)
    ix = iy = dj = di = 0
    ut: list[tuple[int, int, np.float32]] = []
    for _ in range(int(2 * rmax) + 4):
        fx, fy = f(ix) + f(0.5), f(iy) + f(0.5)
        tmx = fx * tdx if fx_ != 0 else f(1e30)
        tmy = fy * tdy if fy_ != 0 else f(1e30)
        t = f(min(float(tmx), float(tmy)))
        if t > f(rmax):
            break
        lhs = fx * aey if fx_ != 0 else f(1e30)
        rhs = fy * aex if fy_ != 0 else f(1e30)
        tie = fx_ != 0 and fy_ != 0 and abs(lhs - rhs) <= f(1e-5) * f(max(float(lhs), float(rhs)))
        if fx_ != 0 and (tie or lhs < rhs):
            dj += sx
            ix += 1
        if fy_ != 0 and (tie or rhs < lhs):
            di += sy
            iy += 1
        ut.append((dj, di, t))
    return ut


def horisont(
    z: NDArray[np.float32], cell: float, seq: list[tuple[int, int, np.float32]]
) -> NDArray[np.float32]:
    ny, nx = z.shape
    best = np.zeros_like(z)
    for dj, di, t in seq:
        a0, a1, q0, q1 = max(0, -di), min(ny, ny - di), max(0, -dj), min(nx, nx - dj)
        if a0 >= a1 or q0 >= q1:
            continue
        dz = z[a0 + di : a1 + di, q0 + dj : q1 + dj] - z[a0:a1, q0:q1]
        lut = np.where(dz > 0, dz / (f(max(float(t), 1e-5)) * f(cell)), f(0)).astype(f)
        np.maximum(best[a0:a1, q0:q1], lut, out=best[a0:a1, q0:q1])
    return np.arctan(best).astype(f)


def svf(
    z: NDArray[np.float64], cell: float, rmax: float, k: int, brus: float, snapp: bool
) -> NDArray[np.float32]:
    rng = np.random.default_rng(20261123)
    z32 = z.astype(f)
    s = np.zeros_like(z32)
    for i in range(k):
        phi = float(f(2 * math.pi) * f(i) / f(k))
        ex, ey = math.sin(phi), -math.cos(phi)
        if brus:
            ex += rng.uniform(-brus, brus)
            ey += rng.uniform(-brus, brus)
        c = np.cos(horisont(z32, cell, sekvens(ex, ey, rmax, snapp))).astype(f)
        s += c * c
    return s / f(k)


def main() -> None:
    ind = dagsljus_indata_kvarter300()
    z, cell, rmax, k = ind["z_m"], ind["cell_m"], ind["rmax_celler"], ind["n_riktningar"]
    facit, _ = dagsljus_facit(z, cell, rmax, k, np.array([-1.0]), np.array([0.0]), ind["steg_h"])
    print(f"Fält {z.shape[1]} x {z.shape[0]}, K = {k}, rmax = {rmax:g} celler. Fel mot f64-facit:")
    for snapp in (False, True):
        for brus in (0.0, 1e-6, 1e-5, 1e-4, 4.9e-4):
            d = np.abs(svf(z, cell, rmax, k, brus, snapp) - facit)
            print(
                f"  {'med' if snapp else 'utan'} diagonalsnäpp, brus {brus:g}: "
                f"största fel {d.max():.2g}, "
                f"celler > 0,01: {int((d > 0.01).sum())}, celler > 0,005: {int((d > 0.005).sum())}"
            )


if __name__ == "__main__":
    main()
