"""GPU-kärna för buller (`BaslinjeKarna`, skissläge) via `wgpu` (Metal/Vulkan) och `cupy` (CUDA).

Beräknar `Profilbatch` i CSR-format parallellt över alla banor:
- Lokalt på Apple Silicon / laptop via `wgpu` + `webb/src/gpu/shaders/buller_baslinje.wgsl` (`f32`).
- På CUDA-server / Google Colab via `cupy.RawKernel` (`f64`, full dubbelprecision).

`Nord2000Karna` körs inte här; om explicit GPU begärs för `karna="nord2000"` ska anroparen
avvisa detta tydligt utan tyst fallback till CPU.
"""

from __future__ import annotations

import importlib
import struct
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from buller.akustik.band import delfrekvenser_hz, exakta_mittfrekvenser_hz
from buller.akustik.baslinje import MAX_MARKFAKTOR, MIN_MARKFAKTOR
from buller.akustik.faddeeva import _KOEFFICIENTER as _WEIDEMAN_KOEF
from buller.akustik.faddeeva import _L as _WEIDEMAN_L
from buller.akustik.luftabsorption import ljudhastighet_m_s, luftabsorption_db_per_m
from buller.typer import ANTAL_BAND, BullerFel, Flyttal, Terrangprofil, Vader
from gemensamt.gpu import (
    GpuFel,
    cuda_tillganglig,
    hamta_wgpu_enhet,
    wgpu_berakningsplats,
    wgpu_tillganglig,
)

if TYPE_CHECKING:
    from buller.banor.banfinnare import Banuppsattning, Parberaknare
    from buller.scen.profil import Profilbatch

_SHADER_SOKVAG = (
    Path(__file__).resolve().parents[2]
    / "webb"
    / "src"
    / "gpu"
    / "shaders"
    / "buller_baslinje.wgsl"
)

_GILTIGA_ENHETER = frozenset({"cpu", "auto", "cuda", "wgpu"})

_CUDA_KERNEL_SRC = r"""
extern "C" __global__
void berakna_baslinje_f64(
    const int n_banor,
    const int n_delfrek,
    const double c_m_s,
    const long long* __restrict__ start,
    const double* __restrict__ x_m,
    const double* __restrict__ z_m,
    const double* __restrict__ sigma_arr,
    const double* __restrict__ kalla_h,
    const double* __restrict__ mott_h,
    const double* __restrict__ mitt_hz,
    const double* __restrict__ alfa_db_m,
    const double* __restrict__ del_hz,
    const double* __restrict__ weideman_a,
    const double weideman_l,
    double* __restrict__ h_out
) {
    int b = blockDim.x * blockIdx.x + threadIdx.x;
    if (b >= n_banor) return;

    const double PI = 3.14159265358979323846;
    const double SQRT_PI = 1.77245385090551602730;
    const double INV_SQRT_PI = 0.56418958354775628695;

    long long p0 = start[b];
    long long p1 = start[b + 1];
    long long s0 = p0 - (long long)b;
    long long n_seg = p1 - p0 - 1;

    double z_s = z_m[p0] + kalla_h[b];
    double x_r = x_m[p1 - 1];
    double z_r = z_m[p1 - 1] + mott_h[b];
    double r1_m = hypot(x_r, z_r - z_s);
    double spridning_db = -10.0 * log10(4.0 * PI * r1_m * r1_m);

    bool skarmad = false;
    double delta_m = 0.0;
    if (p1 - p0 >= 3) {
        for (long long i = p0 + 1; i < p1 - 1; ++i) {
            double xi = x_m[i];
            double zi = z_m[i];
            double sikt = z_s + (z_r - z_s) * (xi / x_r);
            if (zi > sikt) {
                skarmad = true;
                double d_cand = hypot(xi, zi - z_s) + hypot(x_r - xi, z_r - zi) - r1_m;
                if (d_cand > delta_m) delta_m = d_cand;
            }
        }
    }

    if (skarmad) {
        for (int band = 0; band < 27; ++band) {
            double n_fres = 2.0 * delta_m * mitt_hz[band] / c_m_s;
            double x_ka = sqrt(2.0 * PI * n_fres);
            double kvot = 1.0;
            if (x_ka >= 1e-8) {
                kvot = (x_ka > 25.0) ? x_ka : (x_ka / tanh(x_ka));
            }
            double skarm_db = 5.0 + 20.0 * log10(kvot);
            if (skarm_db > 24.0) skarm_db = 24.0;
            double luft_db = alfa_db_m[band] * (r1_m + delta_m);
            h_out[(long long)b * 27 + band] = spridning_db - skarm_db - luft_db;
        }
        return;
    }

    double x0 = x_m[p0];
    double langd = x_r - x0;
    double m_z = 0.0;
    double m_xz = 0.0;
    for (long long i = p0; i < p1 - 1; ++i) {
        double xa = x_m[i];
        double xb = x_m[i + 1];
        double dx = xb - xa;
        double za = z_m[i];
        double zb = z_m[i + 1];
        m_z += dx * 0.5 * (za + zb);
        m_xz += dx * (xa * (2.0 * za + zb) + xb * (za + 2.0 * zb)) / 6.0;
    }
    double x_medel = x0 + 0.5 * langd;
    double z_medel = m_z / langd;
    double varians_x = (langd * langd) / 12.0;
    double kovarians = m_xz / langd - x_medel * z_medel;
    double b_lut = kovarians / varians_x;
    double a_lin = z_medel - b_lut * x_medel;

    double cos_fi = 1.0 / sqrt(1.0 + b_lut * b_lut);
    double h_s = (z_s - a_lin) * cos_fi;
    double h_r = (z_r - (a_lin + b_lut * x_r)) * cos_fi;
    if (h_s < 0.0) h_s = 0.0;
    if (h_r < 0.0) h_r = 0.0;
    double t_s = b_lut * (z_s - a_lin) * cos_fi;
    double t_r = (x_r + b_lut * (z_r - a_lin)) * cos_fi;
    double d_m = t_r - t_s;
    double r1_eq = hypot(d_m, h_s - h_r);
    double r2_eq = hypot(d_m, h_s + h_r);
    double cos_theta = (h_s + h_r) / r2_eq;
    double andel = ((h_s + h_r) > 0.0) ? (h_s / (h_s + h_r)) : 0.5;
    double x_spegel = (t_s + andel * d_m) * cos_fi;

    long long seg = 0;
    for (long long i = 1; i < n_seg; ++i) {
        if (x_m[p0 + i] <= x_spegel) {
            seg = i;
        } else {
            break;
        }
    }
    double sigma = sigma_arr[s0 + seg];

    for (int band = 0; band < 27; ++band) {
        double sum_faktor = 0.0;
        for (int df = 0; df < n_delfrek; ++df) {
            double f_hz = del_hz[band * n_delfrek + df];
            double k = 2.0 * PI * f_hz / c_m_s;
            double br = 0.0, bi = 0.0;
            if (!isinf(sigma)) {
                double kvot = f_hz / sigma;
                double zr = 1.0 + 9.08 * pow(kvot, -0.75);
                double zi = 11.9 * pow(kvot, -0.73);
                double denom = zr * zr + zi * zi;
                br = zr / denom;
                bi = -zi / denom;
            }
            double cbr = cos_theta + br;
            double cbi = bi;
            double rpr = 1.0, rpi = 0.0;
            double cbd = cbr * cbr + cbi * cbi;
            if (cbd > 0.0) {
                double nr = cos_theta - br;
                double ni = -bi;
                rpr = (nr * cbr + ni * cbi) / cbd;
                rpi = (ni * cbr - nr * cbi) / cbd;
            }
            double s_kr = sqrt(k * r2_eq);
            // w = (0.5 + 0.5i) * s_kr * (cos_theta + beta)
            double wr = 0.5 * s_kr * (cbr - cbi);
            double wi = 0.5 * s_kr * (cbr + cbi);

            // Faddeeva(wr, wi)
            double zr_use = (wi < 0.0) ? -wr : wr;
            double zi_use = (wi < 0.0) ? -wi : wi;
            // nam = L - i*z = (L + zi) - i*zr
            double nam_r = weideman_l + zi_use;
            double nam_i = -zr_use;
            double nam_d = nam_r * nam_r + nam_i * nam_i;
            double num_r = weideman_l - zi_use;
            double num_i = zr_use;
            double kv_r = (num_r * nam_r + num_i * nam_i) / nam_d;
            double kv_i = (num_i * nam_r - num_r * nam_i) / nam_d;

            double pr = weideman_a[0];
            double pi_v = 0.0;
            for (int n = 1; n < 40; ++n) {
                double tr = pr * kv_r - pi_v * kv_i + weideman_a[n];
                double ti = pr * kv_i + pi_v * kv_r;
                pr = tr;
                pi_v = ti;
            }
            double n2_r = nam_r * nam_r - nam_i * nam_i;
            double n2_i = 2.0 * nam_r * nam_i;
            double n2_d = n2_r * n2_r + n2_i * n2_i;
            double wfr = 2.0 * (pr * n2_r + pi_v * n2_i) / n2_d + INV_SQRT_PI * nam_r / nam_d;
            double wfi = 2.0 * (pi_v * n2_r - pr * n2_i) / n2_d - INV_SQRT_PI * nam_i / nam_d;

            if (wi < 0.0) {
                double e_re = -(wr * wr - wi * wi);
                if (e_re > 600.0) e_re = 600.0;
                if (e_re < -600.0) e_re = -600.0;
                double e_im = -2.0 * wr * wi;
                double mag = 2.0 * exp(e_re);
                wfr = mag * cos(e_im) - wfr;
                wfi = mag * sin(e_im) - wfi;
            }

            // F(w) = 1 + i * sqrt(pi) * w * w_F(w)
            double iwr = -wi;
            double iwi = wr;
            double fwr = 1.0 + SQRT_PI * (iwr * wfr - iwi * wfi);
            double fwi = SQRT_PI * (iwr * wfi + iwi * wfr);

            // Q = R_p + (1 - R_p) * F(w)
            double omr = 1.0 - rpr;
            double omi = -rpi;
            double qr = rpr + (omr * fwr - omi * fwi);
            double qi = rpi + (omr * fwi + omi * fwr);

            double ph = k * (r2_eq - r1_eq);
            double cph = cos(ph);
            double sph = sin(ph);
            double qer = qr * cph - qi * sph;
            double qei = qr * sph + qi * cph;
            double rr = r1_eq / r2_eq;
            double fr = 1.0 + rr * qer;
            double fi = rr * qei;
            double faktor = fr * fr + fi * fi;
            if (faktor > 4.0) faktor = 4.0;
            sum_faktor += faktor;
        }
        double medel = sum_faktor / (double)n_delfrek;
        if (medel < 1e-12) medel = 1e-12;
        double mark_db = 10.0 * log10(medel);
        double luft_db = alfa_db_m[band] * r1_m;
        h_out[(long long)b * 27 + band] = spridning_db + mark_db - luft_db;
    }
}
"""


def gpu_buller_tillganglig() -> dict[str, bool]:
    """Returnerar tillgänglighet för buller GPU-backends (`cuda` och `wgpu`)."""
    return {
        "cuda": cuda_tillganglig(),
        "wgpu": wgpu_tillganglig(tillat_mjukvara=False),
    }


def valj_buller_enhet(enhet: str = "auto") -> str:
    """Löser `'auto'|'cpu'|'cuda'|'wgpu'` till konkret beräkningsenhet."""
    if enhet not in _GILTIGA_ENHETER:
        raise BullerFel(
            f"Ogiltig enhet '{enhet}'. Förväntade en av {sorted(_GILTIGA_ENHETER)}."
        )
    if enhet == "cpu":
        return "cpu"
    if enhet == "cuda":
        if not cuda_tillganglig():
            raise BullerFel(
                "CUDA-GPU begärdes (enhet='cuda') för buller, men CuPy eller CUDA-enhet saknas."
            )
        return "cuda"
    if enhet == "wgpu":
        if not wgpu_tillganglig(tillat_mjukvara=False):
            raise BullerFel(
                "Lokal wgpu-GPU begärdes (enhet='wgpu') för buller, men hårdvaruadapter saknas."
            )
        return "wgpu"
    if cuda_tillganglig():
        return "cuda"
    if wgpu_tillganglig(tillat_mjukvara=False):
        return "wgpu"
    return "cpu"


def _validera_batch(batch: Profilbatch) -> None:
    n_banor = batch.antal
    if batch.start.ndim != 1 or n_banor < 0:
        raise BullerFel("Profilbatch.start måste vara en 1D-array med minst ett element.")
    if int(batch.start[0]) != 0 or int(batch.start[-1]) != batch.x_m.shape[0]:
        raise BullerFel("Profilbatch.start stämmer inte med x_m:s längd.")
    if batch.z_m.shape != batch.x_m.shape:
        raise BullerFel("Terrangprofil kräver minst två punkter och lika långa x_m och z_m.")
    if batch.kalla_hojd_m.shape != (n_banor,) or batch.mottagare_hojd_m.shape != (n_banor,):
        raise BullerFel("kalla_hojd_m och mottagare_hojd_m ska ha en post per profil.")
    if n_banor > 0 and bool(np.any(np.diff(batch.start) < 2)):
        raise BullerFel("Terrangprofil kräver minst två punkter per profil.")
    n_seg_forvantad = batch.x_m.shape[0] - n_banor
    if (
        batch.flodesresistivitet_kNsm4.shape != (n_seg_forvantad,)
        or batch.rahet_m.shape != (n_seg_forvantad,)
    ):
        raise BullerFel("Markegenskaper ska anges per segment (n - 1 värden).")
    if not bool(np.all(np.isfinite(batch.x_m))):
        raise BullerFel("Terrangprofilen innehåller icke-ändliga x-koordinater.")
    if not bool(np.all(np.isfinite(batch.z_m))):
        raise BullerFel("Terrangprofilen innehåller icke-ändliga höjder.")
    if (
        not bool(np.all(np.isfinite(batch.kalla_hojd_m)))
        or not bool(np.all(np.isfinite(batch.mottagare_hojd_m)))
        or bool(np.any(batch.kalla_hojd_m < 0.0))
        or bool(np.any(batch.mottagare_hojd_m < 0.0))
    ):
        raise BullerFel("Höjd över mark får inte vara negativ eller icke-ändlig.")
    if n_banor > 0:
        if not bool(np.all(batch.x_m[batch.start[:-1]] == 0.0)):
            raise BullerFel("x_m ska börja på 0 och vara strikt växande.")
        dx = np.diff(batch.x_m)
        if n_banor > 1:
            intern = np.ones(dx.shape[0], dtype=bool)
            intern[batch.start[1:-1] - 1] = False
            dx = dx[intern]
        if not bool(np.all(dx > 0.0)):
            raise BullerFel("x_m ska börja på 0 och vara strikt växande.")
    sigma = batch.flodesresistivitet_kNsm4
    if sigma.size > 0 and (bool(np.any(np.isnan(sigma))) or not bool(np.all(sigma > 0.0))):
        raise BullerFel("Flödesresistiviteten ska vara större än 0 i alla segment.")


def _berakna_wgpu(
    batch: Profilbatch,
    c_m_s: float,
    mitt_hz: Flyttal,
    alfa_db_m: Flyttal,
    del_hz: Flyttal,
    antal_delfrekvenser: int,
) -> tuple[Flyttal, str]:
    if not _SHADER_SOKVAG.is_file():
        raise BullerFel(f"Saknar WGSL-shader för buller: {_SHADER_SOKVAG}")
    try:
        wgpu = importlib.import_module("wgpu")
        device, meta = hamta_wgpu_enhet(tillat_mjukvara=False)
    except (ImportError, GpuFel) as exc:
        raise BullerFel(f"wgpu-initiering misslyckades för buller: {exc}") from exc

    n_banor = batch.antal
    if n_banor == 0:
        return np.zeros((0, ANTAL_BAND), dtype=np.float64), wgpu_berakningsplats(meta, np.float32)

    shader_kod = _SHADER_SOKVAG.read_text(encoding="utf-8")
    modul = device.create_shader_module(code=shader_kod)
    pipeline = device.create_compute_pipeline(
        layout="auto",
        compute={"module": modul, "entry_point": "berakna_baslinje"},
    )
    u_usage = wgpu.BufferUsage
    params_bytes = struct.pack("<IIfI", n_banor, antal_delfrekvenser, float(c_m_s), 0)
    buf_params = device.create_buffer_with_data(
        data=params_bytes, usage=u_usage.UNIFORM | u_usage.COPY_DST
    )
    sigma_f32 = np.where(
        np.isinf(batch.flodesresistivitet_kNsm4), 1e30, batch.flodesresistivitet_kNsm4
    )
    buf_start = device.create_buffer_with_data(
        data=np.ascontiguousarray(batch.start, dtype=np.uint32), usage=u_usage.STORAGE
    )
    buf_x = device.create_buffer_with_data(
        data=np.ascontiguousarray(batch.x_m, dtype=np.float32), usage=u_usage.STORAGE
    )
    buf_z = device.create_buffer_with_data(
        data=np.ascontiguousarray(batch.z_m, dtype=np.float32), usage=u_usage.STORAGE
    )
    buf_sigma = device.create_buffer_with_data(
        data=np.ascontiguousarray(sigma_f32, dtype=np.float32), usage=u_usage.STORAGE
    )
    buf_kh = device.create_buffer_with_data(
        data=np.ascontiguousarray(batch.kalla_hojd_m, dtype=np.float32), usage=u_usage.STORAGE
    )
    buf_mh = device.create_buffer_with_data(
        data=np.ascontiguousarray(batch.mottagare_hojd_m, dtype=np.float32), usage=u_usage.STORAGE
    )
    buf_mitt = device.create_buffer_with_data(
        data=np.ascontiguousarray(mitt_hz, dtype=np.float32), usage=u_usage.STORAGE
    )
    buf_alfa = device.create_buffer_with_data(
        data=np.ascontiguousarray(alfa_db_m, dtype=np.float32), usage=u_usage.STORAGE
    )
    buf_del = device.create_buffer_with_data(
        data=np.ascontiguousarray(del_hz.reshape(-1), dtype=np.float32), usage=u_usage.STORAGE
    )
    buf_out = device.create_buffer(
        size=n_banor * ANTAL_BAND * 4,
        usage=u_usage.STORAGE | u_usage.COPY_SRC,
    )
    try:
        bg = device.create_bind_group(
            layout=pipeline.get_bind_group_layout(0),
            entries=[
                {"binding": 0, "resource": {"buffer": buf_params}},
                {"binding": 1, "resource": {"buffer": buf_start}},
                {"binding": 2, "resource": {"buffer": buf_x}},
                {"binding": 3, "resource": {"buffer": buf_z}},
                {"binding": 4, "resource": {"buffer": buf_sigma}},
                {"binding": 5, "resource": {"buffer": buf_kh}},
                {"binding": 6, "resource": {"buffer": buf_mh}},
                {"binding": 7, "resource": {"buffer": buf_mitt}},
                {"binding": 8, "resource": {"buffer": buf_alfa}},
                {"binding": 9, "resource": {"buffer": buf_del}},
                {"binding": 10, "resource": {"buffer": buf_out}},
            ],
        )
        enc = device.create_command_encoder()
        cpass = enc.begin_compute_pass()
        cpass.set_pipeline(pipeline)
        cpass.set_bind_group(0, bg)
        cpass.dispatch_workgroups((n_banor + 63) // 64, 1, 1)
        cpass.end()
        device.queue.submit([enc.finish()])
        out_f32 = np.frombuffer(device.queue.read_buffer(buf_out), dtype=np.float32).reshape(
            n_banor, ANTAL_BAND
        )
        return out_f32.astype(np.float64), wgpu_berakningsplats(meta, np.float32)
    finally:
        for buf in (
            buf_params,
            buf_start,
            buf_x,
            buf_z,
            buf_sigma,
            buf_kh,
            buf_mh,
            buf_mitt,
            buf_alfa,
            buf_del,
            buf_out,
        ):
            buf.destroy()


def _berakna_cuda(
    batch: Profilbatch,
    c_m_s: float,
    mitt_hz: Flyttal,
    alfa_db_m: Flyttal,
    del_hz: Flyttal,
    antal_delfrekvenser: int,
) -> tuple[Flyttal, str]:
    cp = importlib.import_module("cupy")
    n_banor = batch.antal
    if n_banor == 0:
        return np.zeros((0, ANTAL_BAND), dtype=np.float64), "cuda_f64"

    kernel = cp.RawKernel(_CUDA_KERNEL_SRC, "berakna_baslinje_f64")
    d_start = cp.asarray(batch.start, dtype=cp.int64)
    d_x = cp.asarray(batch.x_m, dtype=cp.float64)
    d_z = cp.asarray(batch.z_m, dtype=cp.float64)
    d_sigma = cp.asarray(batch.flodesresistivitet_kNsm4, dtype=cp.float64)
    d_kh = cp.asarray(batch.kalla_hojd_m, dtype=cp.float64)
    d_mh = cp.asarray(batch.mottagare_hojd_m, dtype=cp.float64)
    d_mitt = cp.asarray(mitt_hz, dtype=cp.float64)
    d_alfa = cp.asarray(alfa_db_m, dtype=cp.float64)
    d_del = cp.asarray(np.ascontiguousarray(del_hz.reshape(-1)), dtype=cp.float64)
    d_wa = cp.asarray(_WEIDEMAN_KOEF, dtype=cp.float64)
    d_out = cp.empty((n_banor, ANTAL_BAND), dtype=cp.float64)

    threads = 128
    blocks = (n_banor + threads - 1) // threads
    kernel(
        (blocks,),
        (threads,),
        (
            np.int32(n_banor),
            np.int32(antal_delfrekvenser),
            np.float64(c_m_s),
            d_start,
            d_x,
            d_z,
            d_sigma,
            d_kh,
            d_mh,
            d_mitt,
            d_alfa,
            d_del,
            d_wa,
            np.float64(_WEIDEMAN_L),
            d_out,
        ),
    )
    cp.cuda.Stream.null.synchronize()
    return np.asarray(cp.asnumpy(d_out), dtype=np.float64), "cuda_f64"


def berakna_baslinje_batch_gpu(
    batch: Profilbatch,
    vader: Vader,
    *,
    enhet: str = "auto",
    antal_delfrekvenser: int = 7,
) -> tuple[Flyttal, str, float]:
    """Beräknar `BaslinjeKarna.overforing_db` för en hel `Profilbatch` på GPU eller CPU.

    Returnerar `(overforing_db (n_banor, 27), berakningsplats, tid_s)`.
    """
    if antal_delfrekvenser < 1:
        raise BullerFel("antal_delfrekvenser ska vara minst 1.")
    _validera_batch(batch)
    valt = valj_buller_enhet(enhet)

    mitt_hz = exakta_mittfrekvenser_hz()
    del_hz = delfrekvenser_hz(antal_delfrekvenser)
    try:
        c_m_s = ljudhastighet_m_s(vader.temperatur_c)
        alfa_db_m = luftabsorption_db_per_m(
            mitt_hz,
            vader.temperatur_c,
            vader.relativ_fuktighet_procent,
            vader.lufttryck_kpa,
        )
    except ValueError as fel:
        raise BullerFel(f"Ogiltigt väder: {fel}") from fel

    t0 = time.perf_counter()
    if valt == "cpu":
        from buller.akustik.baslinje import BaslinjeKarna

        karna = BaslinjeKarna(antal_delfrekvenser=antal_delfrekvenser)
        ut = np.empty((batch.antal, ANTAL_BAND), dtype=np.float64)
        for i in range(batch.antal):
            ut[i] = karna.overforing_db(batch.profil(i), vader)
        return ut, "cpu_f64", time.perf_counter() - t0
    if valt == "cuda":
        ut, plats = _berakna_cuda(batch, c_m_s, mitt_hz, alfa_db_m, del_hz, antal_delfrekvenser)
        return ut, plats, time.perf_counter() - t0
    ut, plats = _berakna_wgpu(batch, c_m_s, mitt_hz, alfa_db_m, del_hz, antal_delfrekvenser)
    return ut, plats, time.perf_counter() - t0


def _paketera_banor_som_batch(banor: Banuppsattning) -> Profilbatch:
    """Packar alla banor i `Banuppsattning` till en sammanhängande `Profilbatch`."""
    from buller.scen.profil import Profilbatch

    if not banor.banor:
        tom = np.zeros(0, dtype=np.float64)
        return Profilbatch(
            tom, tom, tom, tom, np.zeros(1, dtype=np.int64), tom, tom, np.zeros(0, dtype=np.bool_)
        )
    x_list = [b.profil.x_m for b in banor.banor]
    z_list = [b.profil.z_m for b in banor.banor]
    s_list = [b.profil.flodesresistivitet_kNsm4 for b in banor.banor]
    r_list = [b.profil.rahet_m for b in banor.banor]
    start = np.zeros(len(banor.banor) + 1, dtype=np.int64)
    start[1:] = np.cumsum([x.shape[0] for x in x_list])
    return Profilbatch(
        x_m=np.concatenate(x_list),
        z_m=np.concatenate(z_list),
        flodesresistivitet_kNsm4=np.concatenate(s_list),
        rahet_m=np.concatenate(r_list),
        start=start,
        kalla_hojd_m=np.array([b.profil.kalla_hojd_m for b in banor.banor], dtype=np.float64),
        mottagare_hojd_m=np.array(
            [b.profil.mottagare_hojd_m for b in banor.banor], dtype=np.float64
        ),
        okant_markslag=banor.okant_markslag,
    )


def bygg_baslinje_gpu_parberaknare(
    banor: Banuppsattning,
    vaderklasser: Sequence[Vader],
    *,
    enhet: str = "auto",
    antal_delfrekvenser: int = 7,
) -> tuple[Parberaknare, str, float]:
    """Förberäknar alla banor i `banor` på GPU och returnerar `(parberaknare, plats, tid_s)`."""
    vader = tuple(vaderklasser)
    if not vader:
        raise BullerFel("Minst en väderklass krävs.")
    valt = valj_buller_enhet(enhet)
    batch = _paketera_banor_som_batch(banor)

    # BaslinjeKarna ignorerar vind/dt_dz, så alla väderklasser med samma T/RH/tryck ger
    # samma överföring; för tydlighet beräknas unika (T, RH, p).
    unika_h: dict[tuple[float, float, float], Flyttal] = {}
    plats = "cpu_f64"
    tot_tid = 0.0
    h_per_vader: list[Flyttal] = []
    for vk in vader:
        nyckel = (vk.temperatur_c, vk.relativ_fuktighet_procent, vk.lufttryck_kpa)
        if nyckel not in unika_h:
            h_mat, plats, dt = berakna_baslinje_batch_gpu(
                batch, vk, enhet=valt, antal_delfrekvenser=antal_delfrekvenser
            )
            unika_h[nyckel] = h_mat
            tot_tid += dt
        h_per_vader.append(unika_h[nyckel])

    antal_m, antal_k = len(banor.mottagare), len(banor.kallor)
    per_par: dict[tuple[int, int], list[int]] = getattr(banor, "_per_par", {})

    def berakna(mottagarindex: int, kallindex: Sequence[int]) -> Flyttal:
        if not 0 <= mottagarindex < antal_m:
            raise BullerFel(f"Mottagarindex {mottagarindex} finns inte (antal {antal_m}).")
        energi = np.zeros((len(kallindex), len(vader), ANTAL_BAND), dtype=np.float64)
        for rad, k_idx in enumerate(kallindex):
            if not 0 <= k_idx < antal_k:
                raise BullerFel(f"Källindex {k_idx} finns inte (antal {antal_k}).")
            b_indices = per_par.get((mottagarindex, int(k_idx)), [])
            for b_i in b_indices:
                bana = banor.banor[b_i]
                for v_i, h_mat in enumerate(h_per_vader):
                    h_db = h_mat[b_i]
                    energi[rad, v_i] += 10.0 ** ((h_db - bana.reflexforlust_db) / 10.0)
        with np.errstate(divide="ignore"):
            ut: Flyttal = 10.0 * np.log10(energi)
        return ut

    return berakna, plats, tot_tid


def berakna_profil_gpu(
    profil: Terrangprofil, vader: Vader, *, enhet: str = "auto"
) -> tuple[Flyttal, str]:
    """Beräknar en enstaka `Terrangprofil` via GPU-batchen (för enhetstester/paritet)."""
    from buller.scen.profil import Profilbatch

    batch = Profilbatch(
        x_m=profil.x_m,
        z_m=profil.z_m,
        flodesresistivitet_kNsm4=profil.flodesresistivitet_kNsm4,
        rahet_m=profil.rahet_m,
        start=np.array([0, profil.x_m.shape[0]], dtype=np.int64),
        kalla_hojd_m=np.array([profil.kalla_hojd_m], dtype=np.float64),
        mottagare_hojd_m=np.array([profil.mottagare_hojd_m], dtype=np.float64),
        okant_markslag=np.array([False], dtype=np.bool_),
    )
    h_mat, plats, _ = berakna_baslinje_batch_gpu(batch, vader, enhet=enhet)
    return h_mat[0], plats


__all__ = [
    "MAX_MARKFAKTOR",
    "MIN_MARKFAKTOR",
    "berakna_baslinje_batch_gpu",
    "berakna_profil_gpu",
    "bygg_baslinje_gpu_parberaknare",
    "gpu_buller_tillganglig",
    "valj_buller_enhet",
]
