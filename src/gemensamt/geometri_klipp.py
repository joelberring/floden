"""Överflödessäker klippning av 2D-segment, polylinjer och polygonringar mot en rektangel."""

from __future__ import annotations

import math
from collections.abc import Sequence
from fractions import Fraction

Punkt = tuple[float, float]
_STOR_KOORD_GRANS = 1e9
_STOR_SUM_GRANS = 1e150


def _clampa_punkt(x: float, y: float, xmin: float, ymin: float, xmax: float, ymax: float) -> Punkt:
    return (min(max(x, xmin), xmax), min(max(y, ymin), ymax))


def klipp_segment_med_t(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> tuple[Punkt, Punkt, float, float] | None:
    """Liang-Barsky-klippning av `(ax, ay) -> (bx, by)` mot `[xmin, xmax] × [ymin, ymax]`.

    Returnerar `((cx0, cy0), (cx1, cy1), t0, t1)` där `t0, t1 in [0, 1]`, eller `None` om
    segmentet inte skär rektangeln. Använder exakt bråkräkning för extrema koordinater (> 1e9)
    så att `float64`-subtraktion aldrig svämmar över till `inf`/`NaN`.
    """
    if not (
        math.isfinite(ax)
        and math.isfinite(ay)
        and math.isfinite(bx)
        and math.isfinite(by)
        and math.isfinite(xmin)
        and math.isfinite(ymin)
        and math.isfinite(xmax)
        and math.isfinite(ymax)
    ):
        return None
    if xmin > xmax or ymin > ymax:
        return None
    if max(ax, bx) < xmin or min(ax, bx) > xmax or max(ay, by) < ymin or min(ay, by) > ymax:
        return None
    if min(ax, bx) >= xmin and max(ax, bx) <= xmax and min(ay, by) >= ymin and max(ay, by) <= ymax:
        return ((float(ax), float(ay)), (float(bx), float(by)), 0.0, 1.0)

    max_abs = max(
        abs(ax), abs(ay), abs(bx), abs(by), abs(xmin), abs(ymin), abs(xmax), abs(ymax)
    )
    if max_abs <= _STOR_KOORD_GRANS:
        dx = bx - ax
        dy = by - ay
        t0 = 0.0
        t1 = 1.0
        for p, q in (
            (-dx, ax - xmin),
            (dx, xmax - ax),
            (-dy, ay - ymin),
            (dy, ymax - ay),
        ):
            if p == 0.0:
                if q < 0.0:
                    return None
            else:
                r = q / p
                if p < 0.0:
                    if r > t1:
                        return None
                    if r > t0:
                        t0 = r
                else:
                    if r < t0:
                        return None
                    if r < t1:
                        t1 = r
        cx0 = ax + t0 * dx if t0 > 0.0 else ax
        cy0 = ay + t0 * dy if t0 > 0.0 else ay
        cx1 = ax + t1 * dx if t1 < 1.0 else bx
        cy1 = ay + t1 * dy if t1 < 1.0 else by
        return (
            _clampa_punkt(cx0, cy0, xmin, ymin, xmax, ymax),
            _clampa_punkt(cx1, cy1, xmin, ymin, xmax, ymax),
            t0,
            t1,
        )

    fx0, fy0 = Fraction(ax), Fraction(ay)
    fx1, fy1 = Fraction(bx), Fraction(by)
    fxmin, fymin = Fraction(xmin), Fraction(ymin)
    fxmax, fymax = Fraction(xmax), Fraction(ymax)
    fdx = fx1 - fx0
    fdy = fy1 - fy0
    ft0 = Fraction(0)
    ft1 = Fraction(1)
    for fp, fq in (
        (-fdx, fx0 - fxmin),
        (fdx, fxmax - fx0),
        (-fdy, fy0 - fymin),
        (fdy, fymax - fy0),
    ):
        if fp == 0:
            if fq < 0:
                return None
        else:
            fr = fq / fp
            if fp < 0:
                if fr > ft1:
                    return None
                if fr > ft0:
                    ft0 = fr
            else:
                if fr < ft0:
                    return None
                if fr < ft1:
                    ft1 = fr
    fcx0 = fx0 + ft0 * fdx if ft0 > 0 else fx0
    fcy0 = fy0 + ft0 * fdy if ft0 > 0 else fy0
    fcx1 = fx0 + ft1 * fdx if ft1 < 1 else fx1
    fcy1 = fy0 + ft1 * fdy if ft1 < 1 else fy1
    return (
        _clampa_punkt(float(fcx0), float(fcy0), xmin, ymin, xmax, ymax),
        _clampa_punkt(float(fcx1), float(fcy1), xmin, ymin, xmax, ymax),
        float(ft0),
        float(ft1),
    )


def klipp_segment_till_box(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> tuple[Punkt, Punkt] | None:
    """Klipper segmentet `(ax, ay) -> (bx, by)` mot `[xmin, xmax] × [ymin, ymax]`."""
    res = klipp_segment_med_t(ax, ay, bx, by, xmin, ymin, xmax, ymax)
    if res is None:
        return None
    return res[0], res[1]


def klipp_polylinje_till_box(
    punkter: Sequence[tuple[float, float]],
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> list[list[Punkt]]:
    """Klipper en polylinje mot `[xmin, xmax] × [ymin, ymax]` till en lista sammanhängande delar."""
    if len(punkter) < 2:
        return []
    delar: list[list[Punkt]] = []
    aktiv: list[Punkt] = []
    for (ax, ay), (bx, by) in zip(punkter[:-1], punkter[1:], strict=True):
        kl = klipp_segment_till_box(
            float(ax), float(ay), float(bx), float(by), xmin, ymin, xmax, ymax
        )
        if kl is None:
            if len(aktiv) >= 2:
                delar.append(aktiv)
            aktiv = []
            continue
        p0, p1 = kl
        if not aktiv:
            aktiv = [p0, p1]
        elif aktiv[-1] == p0:
            if p1 != aktiv[-1]:
                aktiv.append(p1)
        else:
            if len(aktiv) >= 2:
                delar.append(aktiv)
            aktiv = [p0, p1]
    if len(aktiv) >= 2:
        delar.append(aktiv)
    return delar


def _skarning_plan_f(
    ax: Fraction,
    ay: Fraction,
    bx: Fraction,
    by: Fraction,
    sida: int,
    grans: Fraction,
) -> tuple[Fraction, Fraction]:
    if sida in (0, 1):  # x == grans
        dx = bx - ax
        t = (grans - ax) / dx if dx != 0 else Fraction(0)
        return grans, ay + t * (by - ay)
    dy = by - ay
    t = (grans - ay) / dy if dy != 0 else Fraction(0)
    return ax + t * (bx - ax), grans


def _skarning_plan_float(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    sida: int,
    grans: float,
) -> Punkt:
    if sida in (0, 1):
        dx = bx - ax
        t = (grans - ax) / dx if dx != 0.0 else 0.0
        return (grans, ay + t * (by - ay))
    dy = by - ay
    t = (grans - ay) / dy if dy != 0.0 else 0.0
    return (ax + t * (bx - ax), grans)


def klipp_ring_till_box(
    ring: Sequence[tuple[float, float]],
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> tuple[Punkt, ...]:
    """Sutherland-Hodgman-klippning av en polygonring mot `[xmin, xmax] × [ymin, ymax]`.

    Bevarar ringens omloppsriktning och använder exakt bråkräkning vid extrema koordinater.
    """
    pts = [(float(p[0]), float(p[1])) for p in ring]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    if len(pts) < 3:
        return ()
    if not all(math.isfinite(x) and math.isfinite(y) for x, y in pts):
        return ()
    if not (
        math.isfinite(xmin)
        and math.isfinite(ymin)
        and math.isfinite(xmax)
        and math.isfinite(ymax)
        and xmin <= xmax
        and ymin <= ymax
    ):
        return ()

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    if max(xs) < xmin or min(xs) > xmax or max(ys) < ymin or min(ys) > ymax:
        return ()
    if min(xs) >= xmin and max(xs) <= xmax and min(ys) >= ymin and max(ys) <= ymax:
        return tuple(pts)

    max_abs = max(
        max(abs(x) for x in xs),
        max(abs(y) for y in ys),
        abs(xmin),
        abs(ymin),
        abs(xmax),
        abs(ymax),
    )

    if max_abs <= _STOR_KOORD_GRANS:
        poly = list(pts)
        granser = ((0, xmin), (1, xmax), (2, ymin), (3, ymax))
        for sida, grans in granser:
            if not poly:
                return ()
            ut: list[Punkt] = []
            prev = poly[-1]

            def _inne_fl(p: Punkt, s: int = sida, g: float = grans) -> bool:
                if s == 0:
                    return p[0] >= g
                if s == 1:
                    return p[0] <= g
                if s == 2:
                    return p[1] >= g
                return p[1] <= g

            prev_inne = _inne_fl(prev)
            for cur in poly:
                cur_inne = _inne_fl(cur)
                if cur_inne:
                    if not prev_inne:
                        ut.append(
                            _skarning_plan_float(prev[0], prev[1], cur[0], cur[1], sida, grans)
                        )
                    ut.append(cur)
                elif prev_inne:
                    ut.append(_skarning_plan_float(prev[0], prev[1], cur[0], cur[1], sida, grans))
                prev = cur
                prev_inne = cur_inne
            poly = ut
        ren: list[Punkt] = []
        for p in poly:
            cp = _clampa_punkt(p[0], p[1], xmin, ymin, xmax, ymax)
            if not ren or ren[-1] != cp:
                ren.append(cp)
        if len(ren) > 1 and ren[0] == ren[-1]:
            ren.pop()
        return tuple(ren) if len(ren) >= 3 else ()

    fpoly: list[tuple[Fraction, Fraction]] = [(Fraction(x), Fraction(y)) for x, y in pts]
    fgranser = (
        (0, Fraction(xmin)),
        (1, Fraction(xmax)),
        (2, Fraction(ymin)),
        (3, Fraction(ymax)),
    )
    for sida, fgrans in fgranser:
        if not fpoly:
            return ()
        fut: list[tuple[Fraction, Fraction]] = []
        fprev = fpoly[-1]

        def _inne_fr(
            p: tuple[Fraction, Fraction], s: int = sida, g: Fraction = fgrans
        ) -> bool:
            if s == 0:
                return p[0] >= g
            if s == 1:
                return p[0] <= g
            if s == 2:
                return p[1] >= g
            return p[1] <= g

        fprev_inne = _inne_fr(fprev)
        for fcur in fpoly:
            fcur_inne = _inne_fr(fcur)
            if fcur_inne:
                if not fprev_inne:
                    fut.append(
                        _skarning_plan_f(fprev[0], fprev[1], fcur[0], fcur[1], sida, fgrans)
                    )
                fut.append(fcur)
            elif fprev_inne:
                fut.append(_skarning_plan_f(fprev[0], fprev[1], fcur[0], fcur[1], sida, fgrans))
            fprev = fcur
            fprev_inne = fcur_inne
        fpoly = fut

    fren: list[Punkt] = []
    for fx, fy in fpoly:
        cp = _clampa_punkt(float(fx), float(fy), xmin, ymin, xmax, ymax)
        if not fren or fren[-1] != cp:
            fren.append(cp)
    if len(fren) > 1 and fren[0] == fren[-1]:
        fren.pop()
    return tuple(fren) if len(fren) >= 3 else ()


def saker_medelpunkt(punkter: Sequence[tuple[float, float]]) -> Punkt:
    """Beräknar medelvärdet `(cx, cy)` utan mellanliggande summationsspill."""
    n = len(punkter)
    if n == 0:
        raise ValueError("Kan inte beräkna medelpunkt för tom punktlista.")
    xs = [float(p[0]) for p in punkter]
    ys = [float(p[1]) for p in punkter]

    def _medel(vals: list[float]) -> float:
        max_abs = max(abs(v) for v in vals)
        if max_abs == 0.0:
            return 0.0
        if max_abs <= _STOR_SUM_GRANS:
            return sum(vals) / n
        return max_abs * (sum(v / max_abs for v in vals) / n)

    return (_medel(xs), _medel(ys))
