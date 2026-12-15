"""Horisontprofiler h(phi) över ett höjdfält (DSM = mark + byggnader).

Modell: höjdfältet är ett prismafält, varje cell är en rektangulär pelare med konstant höjd.
Från en punkt (x, y, z0) i azimut phi (norr = 0, medurs) är horisontvinkeln

    h(phi) = max(0, max över celler c som strålen korsar: atan((z_c - z0) / s_c))

där s_c är avståndet längs strålen (horisontellt) till den punkt där strålen går in i cellen.
För en prismacell är ingångspunkten den som ger störst vinkel, så modellen är exakt för
pelare (ingen punktsampling, ingen interpolation av kanter). Startcellen hoppas över.
Strålar avbryts vid `max_avstand_m`; strålar som lämnar fältet före det flaggas (`trunkerad`).

Tre implementationer med samma definition:

- `horisont_referens`: vektoriserad Amanatides–Woo-genomgång (cell för cell). Långsam men
  rättfram; facit för de andra.
- `horisont_riktning_ruta`: alla cellmittpunkter i en riktning på en gång. Alla mittpunkter ser
  samma relativa cellföljd, så den beräknas en gång och tillämpas som förskjutna skivor.
- `horisont_mipmap`: godtyckliga punkter (fasadpunkter) med hierarkisk genomgång över en
  max-pyramid; block hoppas över när deras högsta cell inte kan ge större vinkel än den hittills
  bästa. Ger samma resultat som referensen (testas).

Koordinater: EPSG:3011, rad 0 = norr. Cell (i, j) har mittpunkt
x = x_min + (j + 0,5)·cell_m, y = y_max - (i + 0,5)·cell_m.
"""

from __future__ import annotations

import io
import math
import os
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

from gemensamt.gpu import ar_gpu_backend, hamta_backend, synkronisera, till_enhet, till_numpy

Falt = NDArray[np.float64]

# Två skärningar i cellkoordinater (cellenheter) närmare än så räknas som träff i hörnet,
# och strålen går diagonalt utan att räkna den mellanliggande cellen (noll genomskärningslängd).
TIE_TOL = 1e-9
_T_MIN = (
    1e-9  # minsta ingångsavstånd (cellenheter): punkt exakt på cellkant, hinder på noll avstånd
)
_AXEL_NOLL = 1e-12  # |riktningskomponent| under detta räknas som 0 (strålen parallell med axeln)
# Närområde (celler) där bar mark interpoleras bilinjärt längs strålen.
TERRANG_BILIN_RADIE_CELLER = 24
# Höjd över terrang_z_m som klassas som lodrätt hinder (byggnad/vegetation).
_HINDER_TROSKEL_M = 1e-3


class HorisontFel(Exception):
    """Ogiltig indata till horisontberäkningen. Aldrig tyst: hellre fel än fel resultat."""


@dataclass(frozen=True)
class Hojdfalt:
    """Höjdfält (m, RH 2000) på ett regelbundet rutnät, rad 0 = norr.

    Om `terrang_z_m` (bar mark ur K1 v2 `terrang.tif`) anges behandlas bar mark som en
    kontinuerlig bilinjär yta i närområdet (`TERRANG_BILIN_RADIE_CELLER` celler) medan
    byggnader och övriga hinder över mark (`z_m - terrang_z_m > 1 mm`) behåller exakt
    prismageometri (ingångskant `t_entry`). Det eliminerar trappstegsöverskuggning på
    lutande terräng utan att mjuka upp lodräta fasader.
    """

    z_m: Falt
    cell_m: float
    x_min_m: float
    y_max_m: float
    terrang_z_m: NDArray[np.floating[Any]] | None = None

    def __post_init__(self) -> None:
        if self.z_m.ndim != 2 or self.z_m.size == 0:
            raise HorisontFel(f"Höjdfältet måste vara 2D och icke-tomt, fick {self.z_m.shape}.")
        if not (math.isfinite(self.cell_m) and self.cell_m > 0):
            raise HorisontFel(f"cell_m måste vara > 0, fick {self.cell_m}.")
        icke_andlig = int(np.size(self.z_m) - np.count_nonzero(np.isfinite(self.z_m)))
        if icke_andlig:
            raise HorisontFel(
                f"Höjdfältet har {icke_andlig} celler som inte är ändliga tal (NaN/inf). "
                "Fyll eller maska dem före horisontberäkningen; de ska inte gissas."
            )
        if self.terrang_z_m is not None:
            if self.terrang_z_m.shape != self.z_m.shape:
                raise HorisontFel(
                    f"terrang_z_m har form {self.terrang_z_m.shape}, förväntade {self.z_m.shape}."
                )
            t_icke = int(
                np.size(self.terrang_z_m) - np.count_nonzero(np.isfinite(self.terrang_z_m))
            )
            if t_icke:
                raise HorisontFel(
                    f"terrang_z_m har {t_icke} celler som inte är ändliga tal (NaN/inf)."
                )

    @property
    def hojd(self) -> int:
        return int(self.z_m.shape[0])

    @property
    def bredd(self) -> int:
        return int(self.z_m.shape[1])

    def cellkoord(self, x_m: Falt, y_m: Falt) -> tuple[Falt, Falt]:
        """(kolumn, rad) som flyttal i cellenheter (cell (i, j) täcker [j, j+1) x [i, i+1))."""
        return (
            np.asarray((x_m - self.x_min_m) / self.cell_m, dtype=np.float64),
            np.asarray((self.y_max_m - y_m) / self.cell_m, dtype=np.float64),
        )


@dataclass(frozen=True)
class StralHorisont:
    """Resultat per stråle."""

    h_rad: Falt  # horisontvinkel, >= 0
    trunkerad: NDArray[np.bool_]  # strålen lämnade höjdfältet före max_avstand
    inuti_hinder: NDArray[np.bool_]  # startpunkten ligger under höjden i sin egen cell


def riktningar_rad(antal: int) -> Falt:
    """`antal` jämnt fördelade azimuter (norr = 0, medurs), phi_k = 2 pi k / antal."""
    if isinstance(antal, bool) or not isinstance(antal, int) or antal < 4:
        raise HorisontFel(f"Antal riktningar måste vara ett heltal >= 4, fick {antal!r}.")
    return np.asarray(2.0 * math.pi * np.arange(antal) / antal, dtype=np.float64)


def _komponenter(phi_rad: Falt) -> tuple[Falt, Falt]:
    """Riktningsvektor i (kolumn, rad)-led: öster = +kolumn, norr = -rad."""
    ex = np.sin(phi_rad)
    ey = -np.cos(phi_rad)
    ex = np.where(np.abs(ex) < _AXEL_NOLL, 0.0, ex)
    ey = np.where(np.abs(ey) < _AXEL_NOLL, 0.0, ey)
    return np.asarray(ex, dtype=np.float64), np.asarray(ey, dtype=np.float64)


def _validera_avstand(max_avstand_m: float) -> None:
    if not (math.isfinite(max_avstand_m) and max_avstand_m > 0):
        raise HorisontFel(f"max_avstand_m måste vara > 0, fick {max_avstand_m}.")


def stralsekvens(
    phi_rad: float, rmax_celler: float
) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.float64]]:
    """Cellföljden (dj, di) och ingångsavstånd (cellenheter) för en stråle från en cellmittpunkt.

    Samma följd gäller för alla cellmittpunkter. Startcellen ingår inte.
    """
    ex, ey = (float(v[0]) for v in _komponenter(np.array([phi_rad])))
    return _sekvens_enkel(ex, ey, rmax_celler)


def _sekvens_enkel(
    ex: float, ey: float, rmax_celler: float
) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.float64]]:
    sx = 1 if ex > 0 else -1
    sy = 1 if ey > 0 else -1
    tdx = math.inf if ex == 0.0 else 1.0 / abs(ex)
    tdy = math.inf if ey == 0.0 else 1.0 / abs(ey)
    tmx, tmy = 0.5 * tdx, 0.5 * tdy
    dj = di = 0
    dj_l: list[int] = []
    di_l: list[int] = []
    t_l: list[float] = []
    while True:
        t = min(tmx, tmy)
        if t > rmax_celler or math.isinf(t):
            break
        tie = abs(tmx - tmy) <= TIE_TOL
        steg_x = tie or tmx < tmy
        steg_y = tie or tmy < tmx
        if steg_x:
            dj += sx
            tmx += tdx
        if steg_y:
            di += sy
            tmy += tdy
        dj_l.append(dj)
        di_l.append(di)
        t_l.append(t)
    return (
        np.asarray(dj_l, dtype=np.int64),
        np.asarray(di_l, dtype=np.int64),
        np.asarray(t_l, dtype=np.float64),
    )


def _trunkering(
    falt: Hojdfalt, ox: Falt, oy: Falt, ex: Falt, ey: Falt, rmax_celler: float
) -> NDArray[np.bool_]:
    """Sant om strålen lämnar fältet på ett avstånd < rmax (analytiskt, ej genomgången)."""
    with np.errstate(divide="ignore", invalid="ignore"):
        tx = np.where(
            ex > 0, (falt.bredd - ox) / ex, np.where(ex < 0, ox / -np.where(ex < 0, ex, 1), np.inf)
        )
        ty = np.where(
            ey > 0, (falt.hojd - oy) / ey, np.where(ey < 0, oy / -np.where(ey < 0, ey, 1), np.inf)
        )
    return np.asarray(np.minimum(tx, ty) < rmax_celler, dtype=np.bool_)


def _kontrollera_start(falt: Hojdfalt, ox: Falt, oy: Falt) -> None:
    ute = ~((ox >= 0) & (ox < falt.bredd) & (oy >= 0) & (oy < falt.hojd))
    if ute.any():
        raise HorisontFel(
            f"{int(ute.sum())} punkter ligger utanför höjdfältet (ingen extrapolering)."
        )


def _starttillstand(
    falt: Hojdfalt, ox: Falt, oy: Falt, ex: Falt, ey: Falt
) -> tuple[NDArray[np.int64], NDArray[np.int64], Falt, Falt]:
    """Startcell (rad, kol) och cellkantsavstånd tmx, tmy till första kantkorsningen."""
    cj = np.floor(ox).astype(np.int64)
    ci = np.floor(oy).astype(np.int64)
    with np.errstate(divide="ignore", invalid="ignore"):
        tmx = np.where(
            ex > 0,
            (cj + 1 - ox) / ex,
            np.where(ex < 0, (ox - cj) / -np.where(ex < 0, ex, 1), np.inf),
        )
        tmy = np.where(
            ey > 0,
            (ci + 1 - oy) / ey,
            np.where(ey < 0, (oy - ci) / -np.where(ey < 0, ey, 1), np.inf),
        )
    return ci, cj, np.asarray(tmx, dtype=np.float64), np.asarray(tmy, dtype=np.float64)


def _tdelta(e: Falt) -> Falt:
    with np.errstate(divide="ignore"):
        return np.asarray(
            np.where(e == 0.0, np.inf, 1.0 / np.abs(np.where(e == 0.0, 1, e))), dtype=np.float64
        )


def _bilin_steg(
    ex: float,
    ey: float,
    n_bilin: int,
    cell_m: float,
) -> list[tuple[int, int, float, float, float, float, float]]:
    """Förberäknar bilinjära terrängsteg `(i0, j0, w00..w11, 1/(s*cell_m))` för s=1..n_bilin."""
    steg: list[tuple[int, int, float, float, float, float, float]] = []
    for s in range(1, n_bilin + 1):
        dx = s * ex
        dy = s * ey
        j0 = int(math.floor(dx))
        i0 = int(math.floor(dy))
        fx = dx - j0
        fy = dy - i0
        steg.append(
            (
                i0,
                j0,
                (1.0 - fx) * (1.0 - fy),
                fx * (1.0 - fy),
                (1.0 - fx) * fy,
                fx * fy,
                1.0 / (s * cell_m),
            )
        )
    return steg


def horisont_referens(
    falt: Hojdfalt,
    x_m: Falt,
    y_m: Falt,
    z0_m: Falt,
    phi_rad: Falt,
    max_avstand_m: float,
) -> StralHorisont:
    """Referensimplementation: en stråle per element i `x_m, y_m, z0_m, phi_rad` (lika långa)."""
    _validera_avstand(max_avstand_m)
    x_m, y_m, z0_m, phi_rad = (
        np.atleast_1d(np.asarray(a, dtype=np.float64)) for a in (x_m, y_m, z0_m, phi_rad)
    )
    if not (x_m.shape == y_m.shape == z0_m.shape == phi_rad.shape) or x_m.ndim != 1:
        raise HorisontFel("x, y, z0 och phi måste vara endimensionella och lika långa.")
    n = x_m.size
    rmax_c = max_avstand_m / falt.cell_m
    ox, oy = falt.cellkoord(x_m, y_m)
    _kontrollera_start(falt, ox, oy)
    ex, ey = _komponenter(phi_rad)
    ci, cj, tmx, tmy = _starttillstand(falt, ox, oy, ex, ey)
    tdx, tdy = _tdelta(ex), _tdelta(ey)
    sx = np.where(ex > 0, 1, -1).astype(np.int64)
    sy = np.where(ey > 0, 1, -1).astype(np.int64)
    inuti = falt.z_m[ci, cj] > z0_m + 1e-9
    best = np.zeros(n)

    terr = falt.terrang_z_m
    n_bilin = (
        min(int(math.floor(rmax_c)), TERRANG_BILIN_RADIE_CELLER) if terr is not None else 0
    )
    if terr is not None and n_bilin > 0:
        ny, nx = terr.shape
        ox_c = ox - 0.5
        oy_c = oy - 0.5
        for s in range(1, n_bilin + 1):
            px = ox_c + s * ex
            py = oy_c + s * ey
            j0 = np.floor(px).astype(np.int64)
            i0 = np.floor(py).astype(np.int64)
            ok_b = (i0 >= 0) & (i0 + 1 < ny) & (j0 >= 0) & (j0 + 1 < nx)
            if not ok_b.any():
                continue
            ii_b = i0[ok_b]
            jj_b = j0[ok_b]
            fx = px[ok_b] - jj_b
            fy = py[ok_b] - ii_b
            zt = (
                (1.0 - fx) * (1.0 - fy) * terr[ii_b, jj_b]
                + fx * (1.0 - fy) * terr[ii_b, jj_b + 1]
                + (1.0 - fx) * fy * terr[ii_b + 1, jj_b]
                + fx * fy * terr[ii_b + 1, jj_b + 1]
            )
            slope_b = (zt - z0_m[ok_b]) / (s * falt.cell_m)
            best[ok_b] = np.maximum(best[ok_b], slope_b)

    hinder_mask = (
        (falt.z_m - terr) > _HINDER_TROSKEL_M if terr is not None and n_bilin > 0 else None
    )
    idx = np.arange(n)
    max_steg = int(2 * rmax_c) + 8
    for _ in range(max_steg):
        if idx.size == 0:
            break
        t = np.minimum(tmx, tmy)
        ok = (t <= rmax_c) & np.isfinite(t)
        tie = np.abs(tmx - tmy) <= TIE_TOL
        steg_x = tie | (tmx < tmy)
        steg_y = tie | (tmy < tmx)
        cj = cj + np.where(steg_x, sx[idx], 0)
        ci = ci + np.where(steg_y, sy[idx], 0)
        tmx = np.where(steg_x, tmx + tdx[idx], tmx)
        tmy = np.where(steg_y, tmy + tdy[idx], tmy)
        ok &= (cj >= 0) & (cj < falt.bredd) & (ci >= 0) & (ci < falt.hojd)
        if not ok.all():
            idx, ci, cj, tmx, tmy, t = (a[ok] for a in (idx, ci, cj, tmx, tmy, t))
            if idx.size == 0:
                break
        slope = (falt.z_m[ci, cj] - z0_m[idx]) / (np.maximum(t, _T_MIN) * falt.cell_m)
        if hinder_mask is not None:
            ta_med = (t > n_bilin) | hinder_mask[ci, cj]
            best[idx] = np.where(ta_med, np.maximum(best[idx], slope), best[idx])
        else:
            best[idx] = np.maximum(best[idx], slope)
    else:
        if idx.size:
            raise HorisontFel("Referensgenomgången konvergerade inte (internt fel).")
    return StralHorisont(
        h_rad=np.arctan(best),
        trunkerad=_trunkering(falt, ox, oy, ex, ey, rmax_c),
        inuti_hinder=np.asarray(inuti, dtype=np.bool_),
    )


def _trunkering_ruta(
    falt: Hojdfalt,
    phi_rad: float,
    rmax_c: float,
    r_a: int,
    r_b: int,
    c_a: int,
    c_b: int,
) -> NDArray[np.bool_]:
    """Analytisk trunkeringsmask för cellmittpunkter i fönstret `(r_a:r_b, c_a:c_b)`."""
    ex, ey = (float(a[0]) for a in _komponenter(np.array([phi_rad])))
    ox_1d = np.arange(c_a, c_b, dtype=np.float64) + 0.5
    oy_1d = np.arange(r_a, r_b, dtype=np.float64) + 0.5
    if ex > 0.0:
        tr_x = (falt.bredd - ox_1d) / ex < rmax_c
    elif ex < 0.0:
        tr_x = ox_1d / (-ex) < rmax_c
    else:
        tr_x = np.zeros(c_b - c_a, dtype=np.bool_)
    if ey > 0.0:
        tr_y = (falt.hojd - oy_1d) / ey < rmax_c
    elif ey < 0.0:
        tr_y = oy_1d / (-ey) < rmax_c
    else:
        tr_y = np.zeros(r_b - r_a, dtype=np.bool_)
    return np.asarray(tr_y[:, None] | tr_x[None, :], dtype=np.bool_)


_CUDA_HORISONT_ALLA_KALLKOD = r"""
extern "C" __global__
void floden_horisont_alla_f32(
    const float* __restrict__ z,
    int ny,
    int nx,
    int r_a,
    int c_a,
    int fh,
    int fw,
    int antal_k,
    const int* __restrict__ offsets,
    const int* __restrict__ di,
    const int* __restrict__ dj,
    const float* __restrict__ w,
    float* __restrict__ ut_rad
) {
    int c_loc = blockIdx.x * blockDim.x + threadIdx.x;
    int r_loc = blockIdx.y * blockDim.y + threadIdx.y;
    int k_dir = blockIdx.z;
    if (c_loc >= fw || r_loc >= fh || k_dir >= antal_k) {
        return;
    }

    int r = r_a + r_loc;
    int c = c_a + c_loc;
    float zb = z[(long long)r * (long long)nx + (long long)c];
    long long ut_idx = (
        ((long long)k_dir * (long long)fh + (long long)r_loc) * (long long)fw + (long long)c_loc
    );
    if (isnan(zb)) {
        ut_rad[ut_idx] = zb;
        return;
    }

    int s0 = offsets[k_dir];
    int s1 = offsets[k_dir + 1];
    float best = 0.0f;
    for (int s = s0; s < s1; ++s) {
        int rr = r + di[s];
        int cc = c + dj[s];
        if ((unsigned int)rr < (unsigned int)ny && (unsigned int)cc < (unsigned int)nx) {
            float zs = z[(long long)rr * (long long)nx + (long long)cc];
            if (isnan(zs)) {
                best = zs;
                break;
            }
            float v = (zs - zb) * w[s];
            if (v > best) {
                best = v;
            }
        }
    }
    ut_rad[ut_idx] = atanf(best);
}
"""
_CUDA_HORISONT_TERRANG_ALLA_KALLKOD = r"""
extern "C" __global__
void floden_horisont_terrang_alla_f32(
    const float* __restrict__ z,
    const float* __restrict__ terr,
    int ny,
    int nx,
    int r_a,
    int c_a,
    int fh,
    int fw,
    int antal_k,
    const int* __restrict__ offsets,
    const int* __restrict__ bilin_slut,
    const int* __restrict__ di,
    const int* __restrict__ dj,
    const float* __restrict__ w,
    int n_bilin,
    const int* __restrict__ b_i0,
    const int* __restrict__ b_j0,
    const float* __restrict__ b_w00,
    const float* __restrict__ b_w01,
    const float* __restrict__ b_w10,
    const float* __restrict__ b_w11,
    const float* __restrict__ b_inv_s,
    float hinder_troskel,
    float* __restrict__ ut_rad
) {
    int c_loc = blockIdx.x * blockDim.x + threadIdx.x;
    int r_loc = blockIdx.y * blockDim.y + threadIdx.y;
    int k_dir = blockIdx.z;
    if (c_loc >= fw || r_loc >= fh || k_dir >= antal_k) {
        return;
    }

    int r = r_a + r_loc;
    int c = c_a + c_loc;
    float zb = z[(long long)r * (long long)nx + (long long)c];
    long long ut_idx = (
        ((long long)k_dir * (long long)fh + (long long)r_loc) * (long long)fw + (long long)c_loc
    );
    if (isnan(zb)) {
        ut_rad[ut_idx] = zb;
        return;
    }

    float best = 0.0f;
    int b0 = k_dir * n_bilin;
    int b1 = b0 + n_bilin;
    for (int b = b0; b < b1; ++b) {
        int ri0 = r + b_i0[b];
        int cj0 = c + b_j0[b];
        if (ri0 >= 0 && ri0 < ny - 1 && cj0 >= 0 && cj0 < nx - 1) {
            long long idx00 = (long long)ri0 * (long long)nx + (long long)cj0;
            float zt = terr[idx00] * b_w00[b];
            float w01 = b_w01[b];
            if (w01 != 0.0f) {
                zt += terr[idx00 + 1] * w01;
            }
            float w10 = b_w10[b];
            if (w10 != 0.0f) {
                zt += terr[idx00 + (long long)nx] * w10;
            }
            float w11 = b_w11[b];
            if (w11 != 0.0f) {
                zt += terr[idx00 + (long long)nx + 1] * w11;
            }
            float v = (zt - zb) * b_inv_s[b];
            if (v > best) {
                best = v;
            }
        }
    }

    int s0 = offsets[k_dir];
    int s_split = bilin_slut[k_dir];
    int s1 = offsets[k_dir + 1];
    for (int s = s0; s < s_split; ++s) {
        int rr = r + di[s];
        int cc = c + dj[s];
        if ((unsigned int)rr < (unsigned int)ny && (unsigned int)cc < (unsigned int)nx) {
            long long idx = (long long)rr * (long long)nx + (long long)cc;
            float zs = z[idx];
            if (isnan(zs)) {
                best = zs;
                break;
            }
            if ((zs - terr[idx]) > hinder_troskel) {
                float v = (zs - zb) * w[s];
                if (v > best) {
                    best = v;
                }
            }
        }
    }
    if (!isnan(best)) {
        for (int s = s_split; s < s1; ++s) {
            int rr = r + di[s];
            int cc = c + dj[s];
            if ((unsigned int)rr < (unsigned int)ny && (unsigned int)cc < (unsigned int)nx) {
                float zs = z[(long long)rr * (long long)nx + (long long)cc];
                if (isnan(zs)) {
                    best = zs;
                    break;
                }
                float v = (zs - zb) * w[s];
                if (v > best) {
                    best = v;
                }
            }
        }
    }
    ut_rad[ut_idx] = atanf(best);
}
"""
_CUDA_HORISONT_KARNA_CACHE: dict[tuple[int, bool], Any] = {}


def _hamta_cuda_horisont_karna(xp: Any, *, med_terrang: bool = False) -> Any | None:
    """Returnerar kompilerad CuPy RawKernel för horisontberäkning om `xp` stöder det."""
    raw_kernel = getattr(xp, "RawKernel", None)
    if raw_kernel is None:
        return None
    nyckel = (id(xp), med_terrang)
    karna = _CUDA_HORISONT_KARNA_CACHE.get(nyckel)
    if karna is None:
        if med_terrang:
            karna = raw_kernel(
                _CUDA_HORISONT_TERRANG_ALLA_KALLKOD, "floden_horisont_terrang_alla_f32"
            )
        else:
            karna = raw_kernel(_CUDA_HORISONT_ALLA_KALLKOD, "floden_horisont_alla_f32")
        _CUDA_HORISONT_KARNA_CACHE[nyckel] = karna
    return karna


def _forbered_terrang_pa_enhet(
    falt: Hojdfalt,
    z_xp: Any,
    max_avstand_m: float,
    *,
    dtyp: type[np.float32] | type[np.float64],
    xp: Any,
) -> tuple[Any | None, Any | None]:
    """Laddar upp `terrang_z_m` till GPU en gång och beräknar `z_hinder_xp` på enheten."""
    rmax_c = max_avstand_m / falt.cell_m
    n_bilin = (
        min(int(math.floor(rmax_c)), TERRANG_BILIN_RADIE_CELLER)
        if falt.terrang_z_m is not None
        else 0
    )
    if falt.terrang_z_m is None or n_bilin <= 0:
        return None, None
    terr_xp = till_enhet(falt.terrang_z_m, xp, dtype=dtyp)
    z_under = dtyp(float(falt.z_m.min()) - 1e6)
    z_hinder_xp = xp.where((z_xp - terr_xp) > dtyp(_HINDER_TROSKEL_M), z_xp, z_under)
    return terr_xp, z_hinder_xp


def horisont_alla_riktningar_pa_enhet(
    falt: Hojdfalt,
    z_xp: Any,
    phi_rad_alla: NDArray[np.float64] | list[float] | tuple[float, ...],
    max_avstand_m: float,
    *,
    fonster: tuple[int, int, int, int] | None = None,
    dtyp: type[np.float32] | type[np.float64] = np.float32,
    xp: Any,
) -> NDArray[np.float32]:
    """Beräknar horisontvinklar för alla azimutriktningar `K` på GPU med minimerad Python-overhead.

    På CuPy/CUDA används en fuserad `RawKernel` (`floden_horisont_alla_f32` eller
    `floden_horisont_terrang_alla_f32` för K1 v2 med `terrang_z_m`) som kör samtliga
    `K` riktningar och alla strålsteg i en enda GPU-start och överför hela kuben `(K, fh, fw)`
    tillbaka till CPU i en överföring (ger samma resultat som `horisont_riktning_ruta_pa_enhet`
    och `horisont_riktning_ruta`). Om `xp` inte stöder `RawKernel` (eller `dtyp != np.float32`)
    faller funktionen deterministiskt tillbaka till `horisont_riktning_ruta_pa_enhet` med
    enhetsuppladdning utanför riktningsloopen.
    """
    _validera_avstand(max_avstand_m)
    phi_arr = np.asarray(phi_rad_alla, dtype=np.float64).ravel()
    antal_k = int(phi_arr.size)
    if antal_k == 0:
        raise HorisontFel("phi_rad_alla måste innehålla minst en azimutriktning.")

    ny, nx = falt.z_m.shape
    r_a, r_b, c_a, c_b = fonster if fonster is not None else (0, ny, 0, nx)
    if not (0 <= r_a < r_b <= ny and 0 <= c_a < c_b <= nx):
        raise HorisontFel(f"Ogiltigt fönster {fonster} för fält {ny}x{nx}.")
    fh = r_b - r_a
    fw = c_b - c_a

    rmax_c = max_avstand_m / falt.cell_m
    n_bilin = (
        min(int(math.floor(rmax_c)), TERRANG_BILIN_RADIE_CELLER)
        if falt.terrang_z_m is not None
        else 0
    )
    karna = (
        _hamta_cuda_horisont_karna(xp, med_terrang=(n_bilin > 0))
        if dtyp is np.float32
        else None
    )
    if karna is not None:
        offsets_l: list[int] = [0]
        bilin_slut_l: list[int] = []
        di_delar: list[NDArray[np.int32]] = []
        dj_delar: list[NDArray[np.int32]] = []
        w_delar: list[NDArray[np.float32]] = []
        b_i0_l: list[int] = []
        b_j0_l: list[int] = []
        b_w00_l: list[float] = []
        b_w01_l: list[float] = []
        b_w10_l: list[float] = []
        b_w11_l: list[float] = []
        b_inv_s_l: list[float] = []
        for phi in phi_arr:
            phi_f = float(phi)
            dj_k, di_k, t_k = stralsekvens(phi_f, rmax_c)
            di_delar.append(np.asarray(di_k, dtype=np.int32))
            dj_delar.append(np.asarray(dj_k, dtype=np.int32))
            w_delar.append((1.0 / (t_k * falt.cell_m)).astype(np.float32))
            if n_bilin > 0:
                split_k = int(np.searchsorted(t_k, float(n_bilin), side="right"))
                bilin_slut_l.append(offsets_l[-1] + split_k)
                ex_f, ey_f = (float(a[0]) for a in _komponenter(np.array([phi_f])))
                for i0, j0, w00, w01, w10, w11, inv_s in _bilin_steg(
                    ex_f, ey_f, n_bilin, falt.cell_m
                ):
                    b_i0_l.append(i0)
                    b_j0_l.append(j0)
                    b_w00_l.append(w00)
                    b_w01_l.append(w01)
                    b_w10_l.append(w10)
                    b_w11_l.append(w11)
                    b_inv_s_l.append(inv_s)
            offsets_l.append(offsets_l[-1] + int(di_k.size))

        offsets_np = np.asarray(offsets_l, dtype=np.int32)
        di_np = np.concatenate(di_delar) if di_delar else np.empty(0, dtype=np.int32)
        dj_np = np.concatenate(dj_delar) if dj_delar else np.empty(0, dtype=np.int32)
        w_np = np.concatenate(w_delar) if w_delar else np.empty(0, dtype=np.float32)

        z_c = xp.ascontiguousarray(z_xp, dtype=xp.float32)
        offsets_xp = xp.asarray(offsets_np, dtype=xp.int32)
        di_xp = xp.asarray(di_np, dtype=np.int32)
        dj_xp = xp.asarray(dj_np, dtype=xp.int32)
        w_xp = xp.asarray(w_np, dtype=xp.float32)
        ut_xp = xp.empty((antal_k, fh, fw), dtype=xp.float32)

        block = (16, 16, 1)
        grid = ((fw + 15) // 16, (fh + 15) // 16, antal_k)
        if n_bilin > 0:
            assert falt.terrang_z_m is not None
            terr_c = xp.ascontiguousarray(
                till_enhet(falt.terrang_z_m, xp, dtype=xp.float32), dtype=xp.float32
            )
            karna(
                grid,
                block,
                (
                    z_c,
                    terr_c,
                    np.int32(ny),
                    np.int32(nx),
                    np.int32(r_a),
                    np.int32(c_a),
                    np.int32(fh),
                    np.int32(fw),
                    np.int32(antal_k),
                    offsets_xp,
                    xp.asarray(np.asarray(bilin_slut_l, dtype=np.int32), dtype=xp.int32),
                    di_xp,
                    dj_xp,
                    w_xp,
                    np.int32(n_bilin),
                    xp.asarray(np.asarray(b_i0_l, dtype=np.int32), dtype=xp.int32),
                    xp.asarray(np.asarray(b_j0_l, dtype=np.int32), dtype=xp.int32),
                    xp.asarray(np.asarray(b_w00_l, dtype=np.float32), dtype=xp.float32),
                    xp.asarray(np.asarray(b_w01_l, dtype=np.float32), dtype=xp.float32),
                    xp.asarray(np.asarray(b_w10_l, dtype=np.float32), dtype=xp.float32),
                    xp.asarray(np.asarray(b_w11_l, dtype=np.float32), dtype=xp.float32),
                    xp.asarray(np.asarray(b_inv_s_l, dtype=np.float32), dtype=xp.float32),
                    np.float32(_HINDER_TROSKEL_M),
                    ut_xp,
                ),
            )
        else:
            karna(
                grid,
                block,
                (
                    z_c,
                    np.int32(ny),
                    np.int32(nx),
                    np.int32(r_a),
                    np.int32(c_a),
                    np.int32(fh),
                    np.int32(fw),
                    np.int32(antal_k),
                    offsets_xp,
                    di_xp,
                    dj_xp,
                    w_xp,
                    ut_xp,
                ),
            )
        synkronisera(xp)
        return np.ascontiguousarray(till_numpy(ut_xp), dtype=np.float32)

    terr_xp, z_hinder_xp = _forbered_terrang_pa_enhet(
        falt, z_xp, max_avstand_m, dtyp=dtyp, xp=xp
    )
    h_rad = np.zeros((antal_k, fh, fw), dtype=np.float32)
    for idx_k, phi in enumerate(phi_arr):
        h_k, _ = horisont_riktning_ruta_pa_enhet(
            falt,
            z_xp,
            float(phi),
            max_avstand_m,
            fonster=fonster,
            dtyp=dtyp,
            xp=xp,
            terr_xp=terr_xp,
            z_hinder_xp=z_hinder_xp,
        )
        h_rad[idx_k] = h_k
    return h_rad


def horisont_riktning_ruta_pa_enhet(
    falt: Hojdfalt,
    z_xp: Any,
    phi_rad: float,
    max_avstand_m: float,
    *,
    fonster: tuple[int, int, int, int] | None = None,
    dtyp: type[np.float32] | type[np.float64] = np.float32,
    xp: Any,
    terr_xp: Any | None = None,
    z_hinder_xp: Any | None = None,
) -> tuple[NDArray[np.float32], NDArray[np.bool_]]:
    """Beräknar horisontvinkel för en riktning med `z_xp` redan uppladdat i GPU-minne.

    Undviker att flytta höjdfältet mellan CPU och GPU per riktning. Alla skivoperationer
    köas på GPU utan blockvisa CPU-synkroniseringar.
    """
    _validera_avstand(max_avstand_m)
    ny, nx = falt.z_m.shape
    r_a, r_b, c_a, c_b = fonster if fonster is not None else (0, ny, 0, nx)
    if not (0 <= r_a < r_b <= ny and 0 <= c_a < c_b <= nx):
        raise HorisontFel(f"Ogiltigt fönster {fonster} för fält {ny}x{nx}.")
    rmax_c = max_avstand_m / falt.cell_m
    dj, di, t = stralsekvens(phi_rad, rmax_c)
    w = (1.0 / (t * falt.cell_m)).astype(dtyp)
    dj_l = dj.tolist()
    di_l = di.tolist()
    w_l = w.tolist()
    t_l = t.tolist()

    zb = z_xp[r_a:r_b, c_a:c_b]
    best = xp.zeros((r_b - r_a, c_b - c_a), dtype=dtyp)

    n_bilin = (
        min(int(math.floor(rmax_c)), TERRANG_BILIN_RADIE_CELLER)
        if falt.terrang_z_m is not None
        else 0
    )
    if falt.terrang_z_m is not None and n_bilin > 0:
        if terr_xp is None or z_hinder_xp is None:
            terr_xp, z_hinder_xp = _forbered_terrang_pa_enhet(
                falt, z_xp, max_avstand_m, dtyp=dtyp, xp=xp
            )
        assert terr_xp is not None
        ex_f, ey_f = (float(a[0]) for a in _komponenter(np.array([phi_rad])))
        for i0, j0, w00, w01, w10, w11, inv_s in _bilin_steg(ex_f, ey_f, n_bilin, falt.cell_m):
            a0 = max(r_a, -i0)
            a1 = min(r_b, ny - 1 - i0)
            q0 = max(c_a, -j0)
            q1 = min(c_b, nx - 1 - j0)
            if a0 >= a1 or q0 >= q1:
                continue
            tgt = (slice(a0 - r_a, a1 - r_a), slice(q0 - c_a, q1 - c_a))
            zt = terr_xp[a0 + i0 : a1 + i0, q0 + j0 : q1 + j0] * dtyp(w00)
            if w01:
                zt = zt + terr_xp[a0 + i0 : a1 + i0, q0 + j0 + 1 : q1 + j0 + 1] * dtyp(w01)
            if w10:
                zt = zt + terr_xp[a0 + i0 + 1 : a1 + i0 + 1, q0 + j0 : q1 + j0] * dtyp(w10)
            if w11:
                zt = zt + terr_xp[a0 + i0 + 1 : a1 + i0 + 1, q0 + j0 + 1 : q1 + j0 + 1] * dtyp(w11)
            v = (zt - zb[tgt]) * dtyp(inv_s)
            best[tgt] = xp.maximum(best[tgt], v)

    for k in range(len(dj_l)):
        wk = dtyp(w_l[k])
        djk, dik = dj_l[k], di_l[k]
        a0 = r_a if -dik < r_a else -dik
        a1 = r_b if ny - dik > r_b else ny - dik
        q0 = c_a if -djk < c_a else -djk
        q1 = c_b if nx - djk > c_b else nx - djk
        if a0 >= a1 or q0 >= q1:
            continue
        tgt = (slice(a0 - r_a, a1 - r_a), slice(q0 - c_a, q1 - c_a))
        src_xp = z_hinder_xp if (z_hinder_xp is not None and t_l[k] <= n_bilin) else z_xp
        v = (src_xp[a0 + dik : a1 + dik, q0 + djk : q1 + djk] - zb[tgt]) * wk
        best[tgt] = xp.maximum(best[tgt], v)

    h_xp = xp.arctan(best).astype(np.float32)
    synkronisera(xp)
    h = np.asarray(till_numpy(h_xp), dtype=np.float32)
    trunk = _trunkering_ruta(falt, phi_rad, rmax_c, r_a, r_b, c_a, c_b)
    return h, trunk


def horisont_riktning_ruta(
    falt: Hojdfalt,
    phi_rad: float,
    max_avstand_m: float,
    *,
    fonster: tuple[int, int, int, int] | None = None,
    radblock: int = 64,
    dtyp: type[np.float32] | type[np.float64] = np.float32,
    enhet: str = "cpu",
) -> tuple[NDArray[np.float32], NDArray[np.bool_]]:
    """Horisontvinkel (rad) och trunkeringsflagga för cellmittpunkter i en riktning.

    `fonster = (rad0, rad1, kol0, kol1)` begränsar vilka celler som beräknas (källa: hela
    fältet); utan fönster beräknas alla. Cellmittpunkten är punktens läge och z0 = höjden i den
    egna cellen (yta ovanpå marken eller taket). Resultatet är identiskt med
    `horisont_referens` i cellmittpunkterna (testat) inom flyttalsprecisionen för `dtyp`.

    `enhet` kan vara `"cpu"` (standard), `"cuda"` eller `"auto"` (använder CuPy om CUDA finns).
    """
    _validera_avstand(max_avstand_m)
    if enhet != "cpu":
        xp, _ = hamta_backend(enhet)
        if ar_gpu_backend(xp):
            z_xp = till_enhet(falt.z_m, xp, dtype=dtyp)
            return horisont_riktning_ruta_pa_enhet(
                falt,
                z_xp,
                phi_rad,
                max_avstand_m,
                fonster=fonster,
                dtyp=dtyp,
                xp=xp,
            )
    z = falt.z_m.astype(dtyp)
    ny, nx = z.shape
    r_a, r_b, c_a, c_b = fonster if fonster is not None else (0, ny, 0, nx)
    if not (0 <= r_a < r_b <= ny and 0 <= c_a < c_b <= nx):
        raise HorisontFel(f"Ogiltigt fönster {fonster} för fält {ny}x{nx}.")
    rmax_c = max_avstand_m / falt.cell_m
    dj, di, t = stralsekvens(phi_rad, rmax_c)
    w = (1.0 / (t * falt.cell_m)).astype(dtyp)
    dj_l = dj.tolist()
    di_l = di.tolist()
    w_l = w.tolist()
    t_l = t.tolist()
    z_max_glob = float(z.max())
    best = np.zeros((r_b - r_a, c_b - c_a), dtype=dtyp)

    n_bilin = (
        min(int(math.floor(rmax_c)), TERRANG_BILIN_RADIE_CELLER)
        if falt.terrang_z_m is not None
        else 0
    )
    terr_arr: NDArray[Any] | None = None
    z_hinder: NDArray[Any] | None = None
    bilin_steg: list[tuple[int, int, Any, Any, Any, Any, Any]] = []
    if falt.terrang_z_m is not None and n_bilin > 0:
        terr_arr = falt.terrang_z_m.astype(dtyp, copy=False)
        z_under = dtyp(float(z.min()) - 1e6)
        z_hinder = np.where((falt.z_m - falt.terrang_z_m) > _HINDER_TROSKEL_M, z, z_under)
        ex_f, ey_f = (float(a[0]) for a in _komponenter(np.array([phi_rad])))
        bilin_steg = [
            (i0, j0, dtyp(w00), dtyp(w01), dtyp(w10), dtyp(w11), dtyp(inv_s))
            for i0, j0, w00, w01, w10, w11, inv_s in _bilin_steg(
                ex_f, ey_f, n_bilin, falt.cell_m
            )
        ]

    for r0 in range(r_a, r_b, radblock):
        r1 = min(r_b, r0 + radblock)
        zb = z[r0:r1, c_a:c_b]
        max_dz = z_max_glob - float(zb.min())
        if max_dz <= 0.0:
            continue
        bb = best[r0 - r_a : r1 - r_a]
        buf = np.empty((r1 - r0, c_b - c_a), dtype=dtyp)
        if terr_arr is not None and bilin_steg:
            buf2 = np.empty_like(buf)
            for i0, j0, w00, w01, w10, w11, inv_s in bilin_steg:
                a0 = max(r0, -i0)
                a1 = min(r1, ny - 1 - i0)
                q0 = max(c_a, -j0)
                q1 = min(c_b, nx - 1 - j0)
                if a0 >= a1 or q0 >= q1:
                    continue
                tgt = (slice(a0 - r0, a1 - r0), slice(q0 - c_a, q1 - c_a))
                v = buf[tgt]
                t_tmp = buf2[tgt]
                np.multiply(terr_arr[a0 + i0 : a1 + i0, q0 + j0 : q1 + j0], w00, out=v)
                if w01:
                    np.multiply(
                        terr_arr[a0 + i0 : a1 + i0, q0 + j0 + 1 : q1 + j0 + 1], w01, out=t_tmp
                    )
                    np.add(v, t_tmp, out=v)
                if w10:
                    np.multiply(
                        terr_arr[a0 + i0 + 1 : a1 + i0 + 1, q0 + j0 : q1 + j0], w10, out=t_tmp
                    )
                    np.add(v, t_tmp, out=v)
                if w11:
                    np.multiply(
                        terr_arr[a0 + i0 + 1 : a1 + i0 + 1, q0 + j0 + 1 : q1 + j0 + 1],
                        w11,
                        out=t_tmp,
                    )
                    np.add(v, t_tmp, out=v)
                np.subtract(v, zb[tgt], out=v)
                np.multiply(v, inv_s, out=v)
                np.maximum(bb[tgt], v, out=bb[tgt])
        for k in range(len(dj_l)):
            wk = w_l[k]
            # Exakt övre gräns: om inte ens högsta punkten i hela fältet kan höja
            # den lägsta lutningen i blocket kan inget senare steg (större avstånd) göra det.
            if (k & 7) == 7 and max_dz * wk <= float(bb.min()):
                break
            djk, dik = dj_l[k], di_l[k]
            a0 = r0 if -dik < r0 else -dik
            a1 = r1 if ny - dik > r1 else ny - dik
            q0 = c_a if -djk < c_a else -djk
            q1 = c_b if nx - djk > c_b else nx - djk
            if a0 >= a1 or q0 >= q1:
                continue
            tgt = (slice(a0 - r0, a1 - r0), slice(q0 - c_a, q1 - c_a))
            v = buf[tgt]
            src_arr = z_hinder if (z_hinder is not None and t_l[k] <= n_bilin) else z
            np.subtract(src_arr[a0 + dik : a1 + dik, q0 + djk : q1 + djk], zb[tgt], out=v)
            np.multiply(v, wk, out=v)
            np.maximum(bb[tgt], v, out=bb[tgt])
    h = np.arctan(best).astype(np.float32)
    trunk = _trunkering_ruta(falt, phi_rad, rmax_c, r_a, r_b, c_a, c_b)
    return h, trunk


def uppdatera_horisont_inkrementellt(
    h_fore: NDArray[np.float32],
    falt_fore: Hojdfalt,
    falt_efter: Hojdfalt,
    max_avstand_m: float,
    *,
    fonster: tuple[int, int, int, int] | None = None,
    aktiva_riktningar: frozenset[int] | None = None,
) -> NDArray[np.float32]:
    """Uppdaterar en befintlig horisontkub `(K, r, c)` inkrementellt efter en lokal ändring.

    Räknar bara om det exakta skuggfönster i varje riktning `phi_k` vars strålar inom
    `max_avstand_m` kan träffa någon ändrad cell (`z_efter != z_fore`), plus de ändrade
    cellerna själva. Ger bitidentiskt resultat med full omräkning men hoppar över 80–97 %
    av cellerna vid en lokal byggnadsändring.

    **Fristående:** funktionen är testad (`tests/test_fysik_numerik_fixar.py`) men inte inkopplad i
    något användarflöde; ingen annan modul i `src` anropar den (se `STATUS.md`, 2026-11-23).
    """
    _validera_avstand(max_avstand_m)
    if falt_fore.z_m.shape != falt_efter.z_m.shape or falt_fore.cell_m != falt_efter.cell_m:
        raise HorisontFel("falt_fore och falt_efter måste ha samma rutnät.")
    ny, nx = falt_efter.z_m.shape
    r_a, r_b, c_a, c_b = fonster if fonster is not None else (0, ny, 0, nx)
    antal_k = int(h_fore.shape[0])
    if h_fore.shape != (antal_k, r_b - r_a, c_b - c_a):
        raise HorisontFel(
            f"h_fore har form {h_fore.shape}, väntade {(antal_k, r_b - r_a, c_b - c_a)}."
        )

    h_efter = h_fore.copy()
    andrad = falt_efter.z_m != falt_fore.z_m
    terr_andrad = False
    if (falt_fore.terrang_z_m is None) != (falt_efter.terrang_z_m is None):
        andrad = np.ones_like(andrad, dtype=np.bool_)
        terr_andrad = True
    elif falt_fore.terrang_z_m is not None and falt_efter.terrang_z_m is not None:
        t_diff = falt_efter.terrang_z_m != falt_fore.terrang_z_m
        if bool(np.any(t_diff)):
            andrad = andrad | t_diff
            terr_andrad = True
    if not bool(np.any(andrad)):
        return h_efter

    ri, ci = np.nonzero(andrad)
    ar0, ar1 = int(ri.min()), int(ri.max()) + 1
    ac0, ac1 = int(ci.min()), int(ci.max()) + 1
    rmax_c = max_avstand_m / falt_efter.cell_m
    bilin_marg = (
        min(int(math.floor(rmax_c)), TERRANG_BILIN_RADIE_CELLER) + 1
        if terr_andrad
        else 0
    )

    for k, phi in enumerate(riktningar_rad(antal_k)):
        if aktiva_riktningar is not None and k not in aktiva_riktningar:
            continue
        dj, di, _ = stralsekvens(float(phi), rmax_c)
        if dj.size > 0:
            # Celler (r, c) som når en ändrad cell (r + di, c + dj) i [ar0..ar1, ac0..ac1]
            # samt ändrade celler själva (di=0, dj=0).
            min_di = min(0, int(di.min())) - bilin_marg
            max_di = max(0, int(di.max())) + bilin_marg
            min_dj = min(0, int(dj.min())) - bilin_marg
            max_dj = max(0, int(dj.max())) + bilin_marg
        else:
            min_di = -bilin_marg
            max_di = bilin_marg
            min_dj = -bilin_marg
            max_dj = bilin_marg
        sr0 = max(r_a, ar0 - max_di)
        sr1 = min(r_b, ar1 - min_di)
        sc0 = max(c_a, ac0 - max_dj)
        sc1 = min(c_b, ac1 - min_dj)
        if sr0 >= sr1 or sc0 >= sc1:
            continue
        h_del, _ = horisont_riktning_ruta(
            falt_efter, float(phi), max_avstand_m, fonster=(sr0, sr1, sc0, sc1)
        )
        h_efter[k, sr0 - r_a : sr1 - r_a, sc0 - c_a : sc1 - c_a] = h_del
    return h_efter


def horisont_ruta_iter(
    falt: Hojdfalt,
    antal_riktningar: int,
    max_avstand_m: float,
    *,
    enhet: str = "cpu",
    **kw: object,
) -> Iterator[tuple[int, float, NDArray[np.float32], NDArray[np.bool_]]]:
    """Genererar `(k, phi_k, h_rad, trunkerad)` för alla riktningar (minnessnålt).

    Vid GPU-körning (`enhet="cuda"` eller `"auto"` med CUDA) laddas höjdfältet upp till
    GPU-minne en gång och återanvänds för alla riktningar.
    """
    if enhet != "cpu":
        xp, _ = hamta_backend(enhet)
        if ar_gpu_backend(xp):
            dtyp: Any = kw.get("dtyp", np.float32)
            fonster: Any = kw.get("fonster")
            z_xp = till_enhet(falt.z_m, xp, dtype=dtyp)
            terr_xp, z_hinder_xp = _forbered_terrang_pa_enhet(
                falt, z_xp, max_avstand_m, dtyp=dtyp, xp=xp
            )
            for k, phi in enumerate(riktningar_rad(antal_riktningar)):
                h, trunk = horisont_riktning_ruta_pa_enhet(
                    falt,
                    z_xp,
                    float(phi),
                    max_avstand_m,
                    fonster=fonster,
                    dtyp=dtyp,
                    xp=xp,
                    terr_xp=terr_xp,
                    z_hinder_xp=z_hinder_xp,
                )
                yield k, float(phi), h, trunk
            return
    for k, phi in enumerate(riktningar_rad(antal_riktningar)):
        h, trunk = horisont_riktning_ruta(falt, float(phi), max_avstand_m, **kw)  # type: ignore[arg-type]
        yield k, float(phi), h, trunk


@dataclass(frozen=True)
class MaxPyramid:
    """Max-pyramid över höjdfältet: nivå l har celler om 2^l x 2^l ursprungsceller."""

    nivaer: tuple[Falt, ...]

    @classmethod
    def bygg(cls, falt: Hojdfalt, max_niva: int = 9) -> MaxPyramid:
        niv = [falt.z_m]
        while len(niv) <= max_niva and max(niv[-1].shape) > 1:
            a = niv[-1]
            ph, pw = a.shape[0] % 2, a.shape[1] % 2
            if ph or pw:
                a = np.pad(a, ((0, ph), (0, pw)), constant_values=-np.inf)
            niv.append(
                np.maximum(
                    np.maximum(a[0::2, 0::2], a[1::2, 0::2]),
                    np.maximum(a[0::2, 1::2], a[1::2, 1::2]),
                )
            )
        return cls(tuple(niv))


def horisont_mipmap(
    falt: Hojdfalt,
    x_m: Falt,
    y_m: Falt,
    z0_m: Falt,
    phi_rad: Falt,
    max_avstand_m: float,
    *,
    pyramid: MaxPyramid | None = None,
    start_avstand_m: float = 0.0,
) -> StralHorisont:
    """Samma resultat som `horisont_referens`, men med hierarkiska hopp över max-pyramiden.

    `start_avstand_m > 0` hoppar över celler som strålen går in i före det avståndet (används
    av närfältet i `dagsljus.narfalt`, som räknar närmaste byggnader mot fotavtrycken i stället).

    Ett block hoppas över när (blockets högsta cell - z0) / (avstånd till blockets ingång)
    inte överstiger bästa vinkeln hittills; då kan ingen cell i blocket (alla på större avstånd
    och lägre höjd) förbättra den. Annars delas blocket. Cellnivån (0) utvärderas exakt.
    """
    _validera_avstand(max_avstand_m)
    x_m, y_m, z0_m, phi_rad = (
        np.atleast_1d(np.asarray(a, dtype=np.float64)) for a in (x_m, y_m, z0_m, phi_rad)
    )
    if not (x_m.shape == y_m.shape == z0_m.shape == phi_rad.shape) or x_m.ndim != 1:
        raise HorisontFel("x, y, z0 och phi måste vara endimensionella och lika långa.")
    pyr = pyramid or MaxPyramid.bygg(falt)
    lmax = len(pyr.nivaer) - 1
    n = x_m.size
    rmax_c = max_avstand_m / falt.cell_m
    ox, oy = falt.cellkoord(x_m, y_m)
    _kontrollera_start(falt, ox, oy)
    ex, ey = _komponenter(phi_rad)
    ci, cj, tmx, tmy = _starttillstand(falt, ox, oy, ex, ey)
    inuti = falt.z_m[ci, cj] > z0_m + 1e-9
    trunk = _trunkering(falt, ox, oy, ex, ey, rmax_c)
    best = np.zeros(n)
    # Aktiv mängd i kompakta arrayer.
    idx = np.arange(n)
    t = np.minimum(tmx, tmy)  # ingång till första cellen efter startcellen
    if start_avstand_m > 0.0:
        t = np.maximum(t, start_avstand_m / falt.cell_m)
    lev = np.zeros(n, dtype=np.int64)
    a_ox, a_oy, a_ex, a_ey, a_z0 = ox, oy, ex, ey, z0_m
    delta = TIE_TOL
    max_iter = 40 * (int(rmax_c) + 100)
    for _ in range(max_iter):
        if idx.size == 0:
            break
        tn = t + delta
        cx = np.floor(a_ox + tn * a_ex).astype(np.int64)
        cy = np.floor(a_oy + tn * a_ey).astype(np.int64)
        ok = (t <= rmax_c) & np.isfinite(t) & (cx >= 0) & (cx < falt.bredd) & (cy >= 0)
        ok &= cy < falt.hojd
        if not ok.all():
            idx, t, tn, lev, a_ox, a_oy, a_ex, a_ey, a_z0, cx, cy = (
                a[ok] for a in (idx, t, tn, lev, a_ox, a_oy, a_ex, a_ey, a_z0, cx, cy)
            )
            if idx.size == 0:
                break
        bx = cx >> lev
        by = cy >> lev
        m = np.empty(idx.size)
        for niva in np.unique(lev):
            sel = lev == niva
            m[sel] = pyr.nivaer[int(niva)][by[sel], bx[sel]]
        b = (1 << lev).astype(np.float64)
        with np.errstate(divide="ignore", invalid="ignore"):
            tx = np.where(
                a_ex > 0,
                ((bx + 1) * b - a_ox) / a_ex,
                np.where(a_ex < 0, (bx * b - a_ox) / np.where(a_ex < 0, a_ex, 1), np.inf),
            )
            ty = np.where(
                a_ey > 0,
                ((by + 1) * b - a_oy) / a_ey,
                np.where(a_ey < 0, (by * b - a_oy) / np.where(a_ey < 0, a_ey, 1), np.inf),
            )
        t_ut = np.maximum(np.minimum(tx, ty), tn)
        slope = (m - a_z0) / (np.maximum(t, _T_MIN) * falt.cell_m)
        cell = lev == 0
        # Cellnivå: utvärdera och gå vidare. Högre nivå: hoppa över eller dela.
        upd = cell | (slope > best[idx])
        best[idx] = np.where(cell, np.maximum(best[idx], slope), best[idx])
        gar_vidare = cell | ~upd
        delas = ~gar_vidare
        t = np.where(gar_vidare, t_ut, t)
        lev = np.where(gar_vidare, np.minimum(lev + 1, lmax), np.where(delas, lev - 1, lev))
    else:
        raise HorisontFel("Mipmap-genomgången konvergerade inte (internt fel).")
    return StralHorisont(
        h_rad=np.arctan(best), trunkerad=trunk, inuti_hinder=np.asarray(inuti, dtype=np.bool_)
    )


Metod = Literal["referens", "mipmap"]

KONTRAKT_HORISONT_LAGER = "floden-horisont-lager/v1"
HORISONT_PROFIL_FIL = "horisont.npz"
HORISONT_META_FIL = "horisont_meta.json"
_DETERMINISTISK_ZIP_TID = (1980, 1, 1, 0, 0, 0)


def kvantisera_horisont_uint16(h_rad: NDArray[np.float32]) -> NDArray[np.uint16]:
    """Kvantiserar horisontvinklar (rad) till `uint16` i 0,01 grader (`dagsljus-horisont/v1`)."""
    arr = np.asarray(h_rad, dtype=np.float64)
    if not np.isfinite(arr).all():
        raise HorisontFel("Horisontprofilen innehåller icke-ändliga värden (NaN/inf).")
    if arr.size > 0:
        min_v = float(arr.min())
        max_v = float(arr.max())
        if min_v < -1e-6 or max_v > math.pi / 2.0 + 1e-4:
            raise HorisontFel(
                f"Horisontvinklar utanför giltigt intervall [0, pi/2] rad: "
                f"min={min_v:.6f}, max={max_v:.6f}."
            )
    return np.asarray(
        np.clip(np.rint(np.degrees(arr) * 100.0), 0.0, 9000.0),
        dtype=np.uint16,
    )


def avkvantisera_horisont_uint16(h_centideg: NDArray[np.uint16]) -> NDArray[np.float32]:
    """Konverterar `uint16` (0,01 grader) tillbaka till `float32` radianer."""
    rad = np.radians(np.asarray(h_centideg, dtype=np.float64) / 100.0)
    return np.asarray(rad, dtype=np.float32)


def skriv_horisont_profil(
    sokvag: str | Path,
    h_rad: NDArray[np.float32],
    *,
    h0_rad: NDArray[np.float32] | None = None,
    lagra_exakt_f32: bool = True,
) -> Path:
    """Skriver en deterministisk, deflate-komprimerad horisontprofil (`.npz`) per K1-ruta.

    Innehåller alltid `h_centideg` (`uint16`, 0,01 grader) samt — när `lagra_exakt_f32=True`
    (förval) — exakt `h_rad` (`float32`, radianer) så att återanvändning i `dagsljus.svf_mark`,
    `dagsljus.soltimmar_mark` och `dagsljus.horisont` ger 100 % bitidentiskt resultat.
    ZIP-poster skrivs med fast tidsstämpel så att filens SHA-256 är reproducerbar byte för byte.
    """
    h32 = np.ascontiguousarray(h_rad, dtype=np.float32)
    if h32.ndim != 3 or h32.size == 0:
        raise HorisontFel(f"Horisontkuben måste vara 3D (K, rad, kol), fick {h32.shape}.")
    if not np.isfinite(h32).all():
        raise HorisontFel("Horisontkuben innehåller icke-ändliga värden (NaN/inf).")

    poster: dict[str, NDArray[Any]] = {
        "h_centideg.npy": kvantisera_horisont_uint16(h32),
    }
    if lagra_exakt_f32:
        poster["h_rad.npy"] = h32

    if h0_rad is not None:
        h0_32 = np.ascontiguousarray(h0_rad, dtype=np.float32)
        if h0_32.shape != h32.shape:
            raise HorisontFel(f"h0_rad har form {h0_32.shape}, väntade {h32.shape}.")
        if not np.isfinite(h0_32).all():
            raise HorisontFel("h0_rad innehåller icke-ändliga värden (NaN/inf).")
        if lagra_exakt_f32:
            poster["h0_rad.npy"] = h0_32
        else:
            poster["h0_centideg.npy"] = kvantisera_horisont_uint16(h0_32)

    mal = Path(sokvag)
    mal.parent.mkdir(parents=True, exist_ok=True)
    tmp = mal.parent / f".{mal.name}.tmp"
    try:
        with zipfile.ZipFile(
            tmp, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as zf:
            for namn in sorted(poster):
                buf = io.BytesIO()
                np.save(buf, poster[namn], allow_pickle=False)
                info = zipfile.ZipInfo(filename=namn, date_time=_DETERMINISTISK_ZIP_TID)
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, buf.getvalue())
        os.replace(tmp, mal)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return mal


def las_horisont_profil(
    sokvag: str | Path,
) -> tuple[NDArray[np.float32], NDArray[np.float32] | None]:
    """Läser tillbaka en förberäknad horisontprofil (`.npz`) till `(h_rad, h0_rad)` (`float32`)."""
    fil = Path(sokvag)
    if not fil.is_file():
        raise HorisontFel(f"Förberäknad horisontprofil saknas: {fil.name}.")
    try:
        with np.load(fil, allow_pickle=False) as arkiv:
            if "h_rad" in arkiv:
                h_rad = np.ascontiguousarray(arkiv["h_rad"], dtype=np.float32)
            elif "h_centideg" in arkiv:
                h_rad = avkvantisera_horisont_uint16(arkiv["h_centideg"])
            else:
                raise HorisontFel(f"Horisontprofilen {fil.name} saknar 'h_rad' och 'h_centideg'.")

            h0_rad: NDArray[np.float32] | None = None
            if "h0_rad" in arkiv:
                h0_rad = np.ascontiguousarray(arkiv["h0_rad"], dtype=np.float32)
            elif "h0_centideg" in arkiv:
                h0_rad = avkvantisera_horisont_uint16(arkiv["h0_centideg"])
    except HorisontFel:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HorisontFel(f"Kunde inte läsa horisontprofilen {fil.name}: {exc}") from exc

    if h_rad.ndim != 3 or h_rad.size == 0 or not np.isfinite(h_rad).all():
        raise HorisontFel(f"Ogiltig horisontkub i {fil.name}: form {h_rad.shape}.")
    if h0_rad is not None and (h0_rad.shape != h_rad.shape or not np.isfinite(h0_rad).all()):
        raise HorisontFel(f"Ogiltig h0-kub i {fil.name}: form {h0_rad.shape}.")
    return h_rad, h0_rad
