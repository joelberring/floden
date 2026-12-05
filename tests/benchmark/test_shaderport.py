"""Skuggarna har aldrig körts på riktigt grafikkort. Det här testet kör deras *logik*.

Dagsljusskuggaren `dagsljus_horisont.wgsl` är översatt rad för rad till Python (f64) och jämförs
med serverns facit (`benchmark.provfall.dagsljus_facit`) på ett litet fält. Stämmer de inte är
antingen skuggaren eller facit fel, och det vet vi innan någon sätter sig vid ett grafikkort.
f32-avrundningen och GPU:ns `pow`/`atan` provas inte här; det gör webbläsarprovet.

Vattenskuggaren provas på samma sätt: serverns schema (`vatten_schema`) körs i f64 och i f32 och
ska hålla massbalansen; punktformeln i `vatten_2d.wgsl` finns redan i tests/test_wgsl_referens.py.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

import numpy as np
import pytest

from benchmark.provfall import (
    dagsljus_facit,
    vatten_indata_lutande_plan,
    vatten_massbalans_rel,
    vatten_schema,
)

SHADER = Path(__file__).resolve().parents[2] / "webb" / "src" / "gpu" / "shaders"
TWO_PI = 2.0 * math.pi


def _konstant(kod: str, namn: str) -> float:
    m = re.search(rf"const {namn}: f32 = ([0-9.e+-]+);", kod)
    assert m, namn
    return float(m.group(1))


AXEL_NOLL_F64 = (
    1e-12  # som `_AXEL_NOLL` i dagsljus.horisont och riktningsvektor() i dagsljusLayout.ts
)


def _riktning(phi: float) -> tuple[float, float]:
    """`riktningsvektor` i webb/src/gpu/dagsljusLayout.ts: (sin phi, -cos phi) i f64, avrundad
    till f32 när den skickas till skuggaren. Skuggaren räknar ingen trigonometri själv."""
    ex, ey = math.sin(phi), -math.cos(phi)
    ex = 0.0 if abs(ex) < AXEL_NOLL_F64 else ex
    ey = 0.0 if abs(ey) < AXEL_NOLL_F64 else ey
    return float(np.float32(ex)), float(np.float32(ey))


def _horisont_lutning(
    z: np.ndarray,
    cell: float,
    rmax: float,
    z_max: float,
    r0: int,
    c0: int,
    ex: float,
    ey: float,
    axel_noll: float,
    t_min: float,
) -> float:
    """Översättning av `horisont_lutning` i dagsljus_horisont.wgsl: tan(h) i riktningen (ex, ey)."""
    ny, nx = z.shape
    z0 = z[r0, c0]
    if abs(ex) < axel_noll:
        ex = 0.0
    if abs(ey) < axel_noll:
        ey = 0.0
    aex, aey = abs(ex), abs(ey)
    sx = 1 if ex >= 0.0 else -1
    sy = 1 if ey >= 0.0 else -1
    tdx = 1.0 / aex if ex != 0.0 else 1e30
    tdy = 1.0 / aey if ey != 0.0 else 1e30
    ix = iy = 0
    cj, ci = c0, r0
    max_lutning = 0.0
    for _ in range(int(2.0 * rmax) + 4):
        fx, fy = ix + 0.5, iy + 0.5
        tmx = fx * tdx if ex != 0.0 else 1e30
        tmy = fy * tdy if ey != 0.0 else 1e30
        t = min(tmx, tmy)
        if t > rmax:
            break
        namnare = max(t, t_min) * cell
        if (z_max - z0) / namnare <= max_lutning:  # tidig avbrytning (exakt)
            break
        lhs = fx * aey if ex != 0.0 else 1e30
        rhs = fy * aex if ey != 0.0 else 1e30
        tie = ex != 0.0 and ey != 0.0 and abs(lhs - rhs) <= 1e-5 * max(lhs, rhs)
        if ex != 0.0 and (tie or lhs < rhs):
            cj += sx
            ix += 1
        if ey != 0.0 and (tie or rhs < lhs):
            ci += sy
            iy += 1
        if cj < 0 or cj >= nx or ci < 0 or ci >= ny:
            break
        dz = z[ci, cj] - z0
        if dz > 0.0:
            max_lutning = max(max_lutning, dz / namnare)
    return max_lutning


def _skugga_dagsljus(
    z: np.ndarray,
    cell: float,
    rmax: float,
    k: int,
    sol_h: np.ndarray,
    sol_az: np.ndarray,
    steg_h: float,
) -> tuple[np.ndarray, np.ndarray]:
    kod = (SHADER / "dagsljus_horisont.wgsl").read_text(encoding="utf-8")
    axel_noll = _konstant(kod, "AXEL_NOLL")
    t_min = _konstant(kod, "T_MIN")
    ny, nx = z.shape
    z_max = float(z.max())
    rikt = [_riktning(TWO_PI * i / k) for i in range(k)]
    sol = [(math.tan(h), *_riktning(a)) for h, a in zip(sol_h, sol_az, strict=True) if h > 0.0]
    svf = np.zeros((ny, nx))
    timmar = np.zeros((ny, nx))
    for r in range(ny):
        for c in range(nx):
            s = 0.0
            for ex, ey in rikt:
                m = _horisont_lutning(z, cell, rmax, z_max, r, c, ex, ey, axel_noll, t_min)
                s += 1.0 / (1.0 + m * m)
            svf[r, c] = s / k
            n = 0
            for tan_h, ex, ey in sol:
                if tan_h > _horisont_lutning(z, cell, rmax, z_max, r, c, ex, ey, axel_noll, t_min):
                    n += 1
            timmar[r, c] = n * steg_h
    return svf, timmar


def _litet_falt() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    z = np.zeros((30, 34))
    z[5:12, 4:20] = 12.0
    z[18:26, 22:30] = 20.0
    z[14:17, 8:11] = 6.0
    sol_h = np.radians([-5.0, 3.0, 9.0, 17.0, 26.0, 33.0, 18.0, 8.0, -2.0])
    sol_az = np.radians([60.0, 75.0, 98.0, 131.0, 180.0, 221.0, 255.0, 281.0, 300.0])
    return z, sol_h, sol_az


def test_dagsljusskuggaren_ar_samma_beraknning_som_serverns_facit() -> None:
    z, sol_h, sol_az = _litet_falt()
    cell, rmax, k, steg_h = 1.0, 14.0, 16, 0.5
    svf_s, sol_s = _skugga_dagsljus(z, cell, rmax, k, sol_h, sol_az, steg_h)
    svf_f, sol_f = dagsljus_facit(z, cell, rmax, k, sol_h, sol_az, steg_h)
    # Samma algoritm; skillnaden är facits f32-lagrade horisontvinkel och f32-riktningarna.
    assert np.abs(svf_s - svf_f).max() < 1e-6
    assert np.abs(sol_s - sol_f).max() <= steg_h  # högst en solposition i någon cell vid en kant
    assert np.mean(sol_s == sol_f) > 0.995
    assert 0.0 < svf_f.min() < 1.0 and sol_f.min() < sol_f.max()


def test_dagsljusets_facit_pa_fri_plan_ar_svf_1_och_alla_solpositioner() -> None:
    z = np.zeros((16, 16))
    sol_h = np.radians([-3.0, 10.0, 25.0])
    svf, sol = dagsljus_facit(z, 1.0, 8.0, 8, sol_h, np.radians([10.0, 90.0, 200.0]), 1.0)
    assert np.allclose(svf, 1.0)
    assert np.allclose(sol, 2.0)  # två av tre positioner är över horisonten


def test_dagsljusskuggarens_uniform_och_binding_matchar_klientens_packning() -> None:
    kod = (SHADER / "dagsljus_horisont.wgsl").read_text(encoding="utf-8")
    struct = re.search(r"struct Params \{(.*?)\};", kod, re.S)
    assert struct
    falt = re.findall(r"(\w+):\s*(u32|f32)", struct.group(1))
    # Fyra u32, fyra f32 och fyra u32 = 48 byte, som packaDagsljusParams skriver.
    assert [t for _, t in falt] == ["u32"] * 4 + ["f32"] * 4 + ["u32"] * 4
    assert [n for n, _ in falt] == [
        "nx", "ny", "n_riktningar", "n_solsteg",
        "cell_m", "rmax_celler", "steg_h", "z_max",
        "rad_start", "rad_antal", "_pad0", "_pad1",
    ]  # fmt: skip


# ---------------------------------------------------------------- riktningarna (planens punkt 2)


def _sekvens_f32(ex: float, ey: float, rmax: float) -> list[tuple[int, int, np.float32]]:
    """Skuggarens stegning i f32 för en riktning (samma för alla celler; utan tidig avbrytning,
    som inte ändrar resultatet)."""
    f = np.float32
    fx_, fy_ = f(ex), f(ey)
    fx_ = f(0) if abs(fx_) < f(1e-6) else fx_
    fy_ = f(0) if abs(fy_) < f(1e-6) else fy_
    aex, aey = abs(fx_), abs(fy_)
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
            dj += 1 if fx_ >= 0 else -1
            ix += 1
        if fy_ != 0 and (tie or rhs < lhs):
            di += 1 if fy_ >= 0 else -1
            iy += 1
        ut.append((dj, di, t))
    return ut


def _svf_f32(
    z: np.ndarray, cell: float, rmax: float, riktningar: list[tuple[float, float]]
) -> np.ndarray:
    """SVF som skuggaren räknar den, i f32 över hela fältet en riktning i taget."""
    f = np.float32
    z32 = z.astype(f)
    ny, nx = z32.shape
    s = np.zeros_like(z32)
    for ex, ey in riktningar:
        m = np.zeros_like(z32)
        for dj, di, t in _sekvens_f32(ex, ey, rmax):
            a0, a1, q0, q1 = max(0, -di), min(ny, ny - di), max(0, -dj), min(nx, nx - dj)
            if a0 >= a1 or q0 >= q1:
                continue
            dz = z32[a0 + di : a1 + di, q0 + dj : q1 + dj] - z32[a0:a1, q0:q1]
            lut = np.where(dz > 0, dz / (f(max(float(t), 1e-5)) * f(cell)), f(0)).astype(f)
            np.maximum(m[a0:a1, q0:q1], lut, out=m[a0:a1, q0:q1])
        s += (f(1) / (f(1) + m * m)).astype(f)
    return s / f(len(riktningar))


def _riktningar_som_skuggaren_far(
    k: int, gpu_trig_fel: float, frö: int
) -> list[tuple[float, float]]:
    """Riktningarna som skuggaren faktiskt räknar med. Anropar skuggaren sin/cos själv (äldre
    versioner) får de grafikkortets fel, här lika fördelat brus av storleken `gpu_trig_fel`; kommer
    de som buffert från processorn påverkas de inte av grafikkortet."""
    kod = re.sub(r"//.*", "", (SHADER / "dagsljus_horisont.wgsl").read_text(encoding="utf-8"))
    rng = np.random.default_rng(frö)
    if re.search(r"\b(sin|cos)\s*\(", kod):
        ut = []
        for i in range(k):
            phi = float(np.float32(TWO_PI) * np.float32(i) / np.float32(k))
            ut.append(
                (
                    math.sin(phi) + rng.uniform(-gpu_trig_fel, gpu_trig_fel),
                    -math.cos(phi) + rng.uniform(-gpu_trig_fel, gpu_trig_fel),
                )
            )
        return ut
    return [_riktning(TWO_PI * i / k) for i in range(k)]


def test_skuggaren_anropar_ingen_trigonometri() -> None:
    kod = re.sub(r"//.*", "", (SHADER / "dagsljus_horisont.wgsl").read_text(encoding="utf-8"))
    assert not re.search(r"\b(sin|cos|tan|atan|atan2|asin|acos)\s*\(", kod)
    assert "var<storage, read> riktningar: array<vec2<f32>>" in kod


def test_svf_tal_grafikkortets_trigonometrifel_pa_kvarter300() -> None:
    """Provfallet `dagsljus-kvarter300` (K = 64): ett trigonometrifel på 1e-5 och WGSL:s gräns 2^-11
    i grafikkortets sin/cos ska inte flytta SVF över toleransen 0,01 (provet 2026-11-23 gav 0,0126).
    Faller med en skuggare som räknar riktningarna själv (diagonalerna 45, 135, 225, 315 grader
    träffar cellhörn; bench/webgpu_svf/kanslighet.py)."""
    from benchmark.provfall import dagsljus_indata_kvarter300

    ind = dagsljus_indata_kvarter300()
    z, cell, rmax, k = ind["z_m"], ind["cell_m"], ind["rmax_celler"], ind["n_riktningar"]
    facit, _ = dagsljus_facit(z, cell, rmax, k, np.array([-1.0]), np.array([0.0]), ind["steg_h"])
    for fel in (1e-5, 2.0**-11):
        svf = _svf_f32(z, cell, rmax, _riktningar_som_skuggaren_far(k, fel, 20261123))
        storsta = float(np.abs(svf - facit).max())
        assert storsta < 1e-5, f"trigonometrifel {fel:g}: största SVF-fel {storsta:.4f}"


def test_vattenschemat_haller_massan_och_f32_ligger_nara_f64() -> None:
    ind = vatten_indata_lutande_plan()
    maxd64, slut64, vol64 = vatten_schema(ind, np.float64)
    maxd32, slut32, vol32 = vatten_schema(ind, np.float32)
    assert abs(vatten_massbalans_rel(ind, vol64)) < 1e-12
    assert abs(vatten_massbalans_rel(ind, vol32)) < 1e-5
    assert maxd64.max() > 0.05  # provet mäter något: vatten samlas i sänkan
    assert np.abs(maxd32 - maxd64).max() < 1e-4
    assert np.abs(slut32 - slut64).max() < 1e-4
    # Byggnadsceller (aktiv = 0) förblir torra.
    assert maxd64[ind.aktiv == 0].max() == 0.0


def test_vattenschemats_regn_och_steg_matchar_skuggarens_uniform() -> None:
    kod = (SHADER / "vatten_2d.wgsl").read_text(encoding="utf-8")
    struct = re.search(r"struct VattenParams \{(.*?)\};", kod, re.S)
    assert struct
    assert re.findall(r"(\w+):\s*(u32|f32)", struct.group(1)) == [
        ("nx", "u32"),
        ("ny", "u32"),
        ("dx", "f32"),
        ("dy", "f32"),
        ("dt", "f32"),
        ("theta", "f32"),
        ("min_djup", "f32"),
        ("regn_m", "f32"),
    ]
    ind = vatten_indata_lutande_plan()
    assert ind.dt == 0.25
    assert sum(a for a, _ in ind.steg) == 1000
    assert ind.steg[0][1] == pytest.approx(120e-3 / 3600 * 0.25)
