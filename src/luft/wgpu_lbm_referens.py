# SPDX-License-Identifier: MIT
"""Referenskärnan för 3D-LBM (D3Q19) via `wgpu`: tre pass per tidssteg.

Det här är den ursprungliga körningen av `luft_lbm_d3q19.wgsl` (`kollidera`, `stromma`,
`rand_x`). Den används inte längre i körningar: `luft.wgpu_lbm` kör den sammanslagna kärnan
(`steg`, ett pass per tidssteg). Filen finns kvar som facit för likhetstestet i
`tests/luft/test_wgpu_lbm.py`, som kräver att de två kärnorna ger samma fält.
"""

from __future__ import annotations

import math
import struct
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from gemensamt.gpu import GpuFel, hamta_wgpu_enhet, wgpu_berakningsplats
from luft.typer import KONTRAKT_KL1, Inflode, LuftFel, Vindfalt, Voxelgrid

if TYPE_CHECKING:
    from luft.lbm import LbmParametrar

_SHADER_SOKVAG = (
    Path(__file__).resolve().parents[2]
    / "webb"
    / "src"
    / "gpu"
    / "shaders"
    / "luft_lbm_d3q19.wgsl"
)
_UNIFORM_STRIDE_BYTES = 256  # WebGPU min_uniform_buffer_offset_alignment


def _ladda_lbm_shader() -> str:
    if not _SHADER_SOKVAG.is_file():
        raise LuftFel(f"Saknar WGSL-shader för LBM: {_SHADER_SOKVAG}")
    return _SHADER_SOKVAG.read_text(encoding="utf-8")


def _packa_params(
    *,
    nx: int,
    ny: int,
    nz: int,
    x_periodisk: int,
    tau0: float,
    cs_smag2: float,
    cd_dx: float,
    samla: int,
    prov_nr: int,
    inflodesrand: int,
    utflodesrand: int,
    bruk_refl_tab: int,
    bruk_vagg_koef: int,
    u_in_offset: int,
    g: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> bytes:
    """Packar `LbmParams` (80 byte, matchar WGSL-struct exakt)."""
    return struct.pack(
        "<IIIIfffIIIIIIIfffIII",
        nx,
        ny,
        nz,
        x_periodisk,
        float(tau0),
        float(cs_smag2),
        float(cd_dx),
        samla,
        prov_nr,
        inflodesrand,
        utflodesrand,
        bruk_refl_tab,
        bruk_vagg_koef,
        u_in_offset,
        float(g[0]),
        float(g[1]),
        float(g[2]),
        0,
        0,
        0,
    )


def _skapa_bind_group_layout(wgpu: Any, device: Any, entries: list[tuple[int, str, bool]]) -> Any:
    layout_entries = []
    for binding, typ, dyn in entries:
        buf_typ = (
            wgpu.BufferBindingType.uniform
            if typ == "uniform"
            else (
                wgpu.BufferBindingType.read_only_storage
                if typ == "read"
                else wgpu.BufferBindingType.storage
            )
        )
        layout_entries.append(
            {
                "binding": binding,
                "visibility": wgpu.ShaderStage.COMPUTE,
                "buffer": {"type": buf_typ, "has_dynamic_offset": dyn},
            }
        )
    return device.create_bind_group_layout(entries=layout_entries)


def kor_les_wgpu_tre_pass(
    grid: Voxelgrid,
    inflode: Inflode,
    param: LbmParametrar,
    logg: Callable[[str], None] | None = None,
) -> Vindfalt:
    """Kör D3Q19 LBM-LES med tre pass per tidssteg (referens, se modulens docstring)."""
    import importlib

    from luft.lbm import (
        C_MU,
        KAPPA,
        Lbm3d,
        SyntetiskaVirvlar,
        _Storning,
        _vaggreflektioner,
        valj_u_lattice,
    )

    try:
        wgpu = importlib.import_module("wgpu")
        device, adapter_meta = hamta_wgpu_enhet(tillat_mjukvara=False)
    except (ImportError, GpuFel) as exc:
        raise LuftFel(f"Kunde inte starta lokal wgpu-GPU för luft: {exc}") from exc

    if param.vaggmodell == "loglag" and param.vagg_provhojd_celler > 0:
        raise LuftFel(
            "wgpu-backend stöder för närvarande endast vagg_provhojd_celler=0 "
            "(standard i LbmParametrar)."
        )

    nx, ny, nz = grid.form
    if nx < 3 or ny < 1 or nz < 2:
        raise LuftFel("Rutnätet är för litet (minst 3 × 1 × 2).")
    n_celler = nx * ny * nz
    dx = grid.dx_m
    if isinstance(param.u_lattice, str):
        ul = valj_u_lattice(grid, inflode, param.mach_mal, param.mach_faktor)
    else:
        ul = float(param.u_lattice)
    dt_s = dx * ul / inflode.u_ref_m_s
    nu0_lat = param.nu_molekylar_m2_s * dt_s / dx**2
    tau0 = 3.0 * nu0_lat + 0.5
    if tau0 <= 0.5:
        raise LuftFel(f"tau0={tau0} måste vara > 0,5.")

    z = grid.cellcentrum_z_m()
    u_in_z = ul * inflode.profil_m_s(z) / inflode.u_ref_m_s  # (nz,)
    mach_in = float(np.max(u_in_z)) * math.sqrt(3.0)
    if mach_in > param.mach_max:
        raise LuftFel(
            f"Inflödesprofilen når Mach {mach_in:.3f} > {param.mach_max} i domänens topp. "
            "Sänk u_lattice."
        )

    steg_per_genomstromning = nx / ul
    n_ramp = int(math.ceil(param.upprampning_genomstromningar * steg_per_genomstromning))
    n_medel = int(math.ceil(param.medel_genomstromningar * steg_per_genomstromning))
    n_steg_tot = n_ramp + n_medel
    if n_steg_tot > param.max_steg:
        raise LuftFel(f"Körningen kräver {n_steg_tot} steg > max_steg={param.max_steg}.")

    z0_vagg_m = inflode.z0_m if param.z0_vagg_m is None else param.z0_vagg_m
    fast_np = grid.fast.astype(np.bool_)
    luft_mask = ~fast_np
    n_luft = int(np.count_nonzero(luft_mask))

    # Förbered initialtillstånd `f_bar` på CPU så att initieringen blir bit-identisk med Lbm3d.
    starta_med_profil = param.start == "profil"
    if starta_med_profil:
        cpu_ref = Lbm3d(
            fast_np,
            tau0=tau0,
            smagorinsky_cs=0.0,
            xp=np,
            vaggmodell="ingen",
            inflodesrand=param.inflodesrand,
            utflodesrand=param.utflodesrand,
        )
        u0 = np.zeros((3, nx, ny, nz), dtype=np.float32)
        u0[0] = u_in_z[None, None, :]
        cpu_ref.initiera(u0)
        f_init = np.ascontiguousarray(cpu_ref.f.reshape(-1), dtype=np.float32)
    else:
        f_init = np.zeros(19 * n_celler, dtype=np.float32)

    # Väggmodell (valfri)
    bruk_refl_tab = 0
    bruk_vagg_koef = 0
    if param.vaggmodell == "loglag":
        z0_vagg_celler = z0_vagg_m / dx
        if z0_vagg_celler <= 0.0:
            raise LuftFel("vaggmodell='loglag' kräver z0_vagg_celler > 0.")
        refl, vagg, _n_bb = _vaggreflektioner(fast_np, False)
        r_karta = np.full((19, n_celler), 31, dtype=np.uint32)
        for i_q, r_q, idx_arr in refl:
            r_karta[i_q, idx_arr] = np.uint32(r_q)
        refl_packed = np.zeros((n_celler, 4), dtype=np.uint32)
        for q in range(1, 19):
            word = q // 6
            shift = (q % 6) * 5
            refl_packed[:, word] |= r_karta[q] << np.uint32(shift)
        refl_tab_np = np.ascontiguousarray(refl_packed.reshape(-1), dtype=np.uint32)
        bruk_refl_tab = 1

        vagg_koef_np = np.zeros((n_celler, 4), dtype=np.float32)
        koef_val = float((KAPPA / math.log((0.5 + z0_vagg_celler) / z0_vagg_celler)) ** 2)
        for axel, idx_arr, antal, _bort in vagg:
            vagg_koef_np[idx_arr, axel] = antal * koef_val
        bruk_vagg_koef = 1
    else:
        refl_tab_np = np.zeros(4, dtype=np.uint32)
        vagg_koef_np = np.zeros(4, dtype=np.float32)

    profil = np.zeros((3, ny, nz), dtype=np.float64)
    profil[0] = u_in_z[None, :]
    storning: _Storning | SyntetiskaVirvlar | None = None
    if inflode.turbulensintensitet > 0:
        if param.inflodesturbulens == "virvlar":
            if param.inflode_langdskala_m is None:
                raise LuftFel("inflodesturbulens='virvlar' kräver inflode_langdskala_m.")
            storning = SyntetiskaVirvlar(
                ny,
                nz,
                np.maximum(u_in_z, 1e-3 * ul),
                param.inflode_langdskala_m / dx,
                seed=param.storning_seed,
            )
        else:
            storning = _Storning(ny, nz, korrelation_steg=4.0 / ul, seed=param.storning_seed)
    n_ramp_inflode = max(1, n_ramp // 2)

    shader_kod = _ladda_lbm_shader()
    modul = device.create_shader_module(code=shader_kod)

    bgl_kollidera = _skapa_bind_group_layout(
        wgpu,
        device,
        [
            (0, "uniform", True),
            (1, "read", False),
            (2, "read", False),
            (3, "read", False),
            (4, "read_write", False),
            (5, "read_write", False),
            (6, "read_write", False),
            (7, "read_write", False),
            (8, "read_write", False),
            (9, "read", False),
        ],
    )
    bgl_stromma = _skapa_bind_group_layout(
        wgpu,
        device,
        [
            (0, "uniform", True),
            (1, "read", False),
            (3, "read", False),
            (4, "read_write", False),
            (10, "read", False),
        ],
    )
    bgl_rand_x = _skapa_bind_group_layout(
        wgpu,
        device,
        [
            (0, "uniform", True),
            (1, "read", False),
            (4, "read_write", False),
            (11, "read", False),
        ],
    )

    pipe_kollidera = device.create_compute_pipeline(
        layout=device.create_pipeline_layout(bind_group_layouts=[bgl_kollidera]),
        compute={"module": modul, "entry_point": "kollidera"},
    )
    pipe_stromma = device.create_compute_pipeline(
        layout=device.create_pipeline_layout(bind_group_layouts=[bgl_stromma]),
        compute={"module": modul, "entry_point": "stromma"},
    )
    pipe_rand_x = device.create_compute_pipeline(
        layout=device.create_pipeline_layout(bind_group_layouts=[bgl_rand_x]),
        compute={"module": modul, "entry_point": "rand_x"},
    )

    batch_steg = max(1, int(param.kontroll_intervall_steg))
    u_usage = wgpu.BufferUsage
    buf_params = device.create_buffer(
        size=batch_steg * _UNIFORM_STRIDE_BYTES,
        usage=u_usage.UNIFORM | u_usage.COPY_DST,
    )
    fast_u32 = np.ascontiguousarray(fast_np.reshape(-1).astype(np.uint32))
    lad_f32 = np.ascontiguousarray(grid.lad_m2_m3.reshape(-1).astype(np.float32))
    buf_fast = device.create_buffer_with_data(data=fast_u32, usage=u_usage.STORAGE)
    buf_lad = device.create_buffer_with_data(data=lad_f32, usage=u_usage.STORAGE)
    buf_fa = device.create_buffer_with_data(
        data=f_init, usage=u_usage.STORAGE | u_usage.COPY_DST | u_usage.COPY_SRC
    )
    buf_fb = device.create_buffer(
        size=19 * n_celler * 4, usage=u_usage.STORAGE | u_usage.COPY_DST | u_usage.COPY_SRC
    )
    buf_u_ut = device.create_buffer(size=n_celler * 16, usage=u_usage.STORAGE | u_usage.COPY_SRC)
    buf_acc_u = device.create_buffer(size=n_celler * 16, usage=u_usage.STORAGE | u_usage.COPY_SRC)
    buf_acc_uu0 = device.create_buffer(size=n_celler * 16, usage=u_usage.STORAGE | u_usage.COPY_SRC)
    buf_acc_uu1 = device.create_buffer(size=n_celler * 16, usage=u_usage.STORAGE | u_usage.COPY_SRC)
    buf_vagg = device.create_buffer_with_data(data=vagg_koef_np, usage=u_usage.STORAGE)
    buf_refl = device.create_buffer_with_data(data=refl_tab_np, usage=u_usage.STORAGE)
    buf_u_in = device.create_buffer(
        size=batch_steg * ny * nz * 16,
        usage=u_usage.STORAGE | u_usage.COPY_DST,
    )

    bg_kollidera = device.create_bind_group(
        layout=bgl_kollidera,
        entries=[
            {"binding": 0, "resource": {"buffer": buf_params, "offset": 0, "size": 80}},
            {"binding": 1, "resource": {"buffer": buf_fast}},
            {"binding": 2, "resource": {"buffer": buf_lad}},
            {"binding": 3, "resource": {"buffer": buf_fa}},
            {"binding": 4, "resource": {"buffer": buf_fb}},
            {"binding": 5, "resource": {"buffer": buf_u_ut}},
            {"binding": 6, "resource": {"buffer": buf_acc_u}},
            {"binding": 7, "resource": {"buffer": buf_acc_uu0}},
            {"binding": 8, "resource": {"buffer": buf_acc_uu1}},
            {"binding": 9, "resource": {"buffer": buf_vagg}},
        ],
    )
    bg_stromma = device.create_bind_group(
        layout=bgl_stromma,
        entries=[
            {"binding": 0, "resource": {"buffer": buf_params, "offset": 0, "size": 80}},
            {"binding": 1, "resource": {"buffer": buf_fast}},
            {"binding": 3, "resource": {"buffer": buf_fb}},
            {"binding": 4, "resource": {"buffer": buf_fa}},
            {"binding": 10, "resource": {"buffer": buf_refl}},
        ],
    )
    bg_rand_x = device.create_bind_group(
        layout=bgl_rand_x,
        entries=[
            {"binding": 0, "resource": {"buffer": buf_params, "offset": 0, "size": 80}},
            {"binding": 1, "resource": {"buffer": buf_fast}},
            {"binding": 4, "resource": {"buffer": buf_fa}},
            {"binding": 11, "resource": {"buffer": buf_u_in}},
        ],
    )

    wg_x = (nx + 3) // 4
    wg_y = (ny + 3) // 4
    wg_z = (nz + 3) // 4
    wg_ry = (ny + 7) // 8
    wg_rz = (nz + 7) // 8

    inflodesrand_id = 1 if param.inflodesrand == "extrapolation" else 0
    utflodesrand_id = 1 if param.utflodesrand == "tryck" else 0
    cs_smag2 = float(param.smagorinsky_cs) ** 2
    cd_dx = float(param.cd_vegetation) * float(dx)

    def _logg(s: str) -> None:
        if logg is not None:
            logg(s)

    plats = wgpu_berakningsplats(adapter_meta, np.float32)
    _logg(
        f"LBM-LES wgpu ({adapter_meta['device']}, {plats}) {nx}×{ny}×{nz} ({n_luft} luftceller), "
        f"dx={dx} m, dt={dt_s:.4g} s, u_lattice={ul:.4g}, tau0={tau0:.6f}, "
        f"steg: {n_ramp} upprampning + {n_medel} medel"
    )

    n_prov = 0
    max_mach = 0.0
    tau_min = float("inf")
    t0 = time.perf_counter()
    nasta_logg = 0.1
    luft_flat = luft_mask.reshape(-1)
    params_staging = bytearray(batch_steg * _UNIFORM_STRIDE_BYTES)

    try:
        steg = 0
        while steg < n_steg_tot:
            k_steg = min(batch_steg, n_steg_tot - steg)
            u_in_batch = np.zeros((k_steg, ny, nz, 4), dtype=np.float32)
            for b_i in range(k_steg):
                n = steg + b_i
                r = (
                    math.sin(0.5 * math.pi * (n + 1) / n_ramp_inflode) ** 2
                    if n < n_ramp_inflode
                    else 1.0
                )
                u_in = profil if starta_med_profil else profil * r
                if storning is not None:
                    u_in = (
                        u_in
                        + inflode.turbulensintensitet * r * u_in_z[None, None, :] * storning.nasta()
                    )
                u_in_batch[b_i, :, :, 0] = u_in[0]
                u_in_batch[b_i, :, :, 1] = u_in[1]
                u_in_batch[b_i, :, :, 2] = u_in[2]

                samla = 1 if (n >= n_ramp and (n - n_ramp) % param.medel_intervall_steg == 0) else 0
                if samla:
                    n_prov += 1
                p_bytes = _packa_params(
                    nx=nx,
                    ny=ny,
                    nz=nz,
                    x_periodisk=0,
                    tau0=tau0,
                    cs_smag2=cs_smag2,
                    cd_dx=cd_dx,
                    samla=samla,
                    prov_nr=n_prov,
                    inflodesrand=inflodesrand_id,
                    utflodesrand=utflodesrand_id,
                    bruk_refl_tab=bruk_refl_tab,
                    bruk_vagg_koef=bruk_vagg_koef,
                    u_in_offset=b_i * ny * nz,
                )
                off = b_i * _UNIFORM_STRIDE_BYTES
                params_staging[off : off + len(p_bytes)] = p_bytes

            device.queue.write_buffer(
                buf_params, 0, bytes(params_staging[: k_steg * _UNIFORM_STRIDE_BYTES])
            )
            device.queue.write_buffer(buf_u_in, 0, np.ascontiguousarray(u_in_batch))

            enc = device.create_command_encoder()
            cpass = enc.begin_compute_pass()
            for b_i in range(k_steg):
                dyn_off = [b_i * _UNIFORM_STRIDE_BYTES]
                cpass.set_pipeline(pipe_kollidera)
                cpass.set_bind_group(0, bg_kollidera, dyn_off)
                cpass.dispatch_workgroups(wg_x, wg_y, wg_z)

                cpass.set_pipeline(pipe_stromma)
                cpass.set_bind_group(0, bg_stromma, dyn_off)
                cpass.dispatch_workgroups(wg_x, wg_y, wg_z)

                cpass.set_pipeline(pipe_rand_x)
                cpass.set_bind_group(0, bg_rand_x, dyn_off)
                cpass.dispatch_workgroups(1, wg_ry, wg_rz)
            cpass.end()
            device.queue.submit([enc.finish()])

            # Kontroll-avläsning av `u_ut` per batch (`kontroll_intervall_steg`)
            u_ut_ra = np.frombuffer(
                device.queue.read_buffer(buf_u_ut), dtype=np.float32
            ).reshape(n_celler, 4)
            if not bool(np.all(np.isfinite(u_ut_ra))):
                raise LuftFel(
                    f"LBM-fältet (wgpu) innehåller NaN/Inf efter steg {steg + k_steg} – divergens."
                )
            u_xyz = u_ut_ra[:, :3]
            usq = np.sum(u_xyz * u_xyz, axis=1) * luft_flat
            mach = float(np.sqrt(np.max(usq)) * math.sqrt(3.0))
            if not math.isfinite(mach):
                raise LuftFel(
                    f"Icke ändligt Machtal (wgpu) efter steg {steg + k_steg} – divergens."
                )
            max_mach = max(max_mach, mach)
            tau_min = min(tau_min, tau0 + 3.0 * float(np.min(u_ut_ra[:, 3])))
            if mach > param.mach_max:
                raise LuftFel(
                    f"Machtal {mach:.3f} > {param.mach_max} efter steg {steg + k_steg}. "
                    "Sänk u_lattice eller förfina rutnätet."
                )
            steg += k_steg
            if steg / n_steg_tot >= nasta_logg:
                tid_nu = time.perf_counter() - t0
                _logg(
                    f"steg {steg}/{n_steg_tot} ({100 * steg / n_steg_tot:.0f} %), "
                    f"{steg / max(tid_nu, 1e-9):.1f} steg/s, max Mach {mach:.3f}"
                )
                nasta_logg += 0.1

        if n_prov == 0:
            raise LuftFel("Inga prov i medelperioden.")

        acc_u = np.frombuffer(device.queue.read_buffer(buf_acc_u), dtype=np.float32).reshape(
            nx, ny, nz, 4
        )
        acc_uu0 = np.frombuffer(device.queue.read_buffer(buf_acc_uu0), dtype=np.float32).reshape(
            nx, ny, nz, 4
        )
        acc_uu1 = np.frombuffer(device.queue.read_buffer(buf_acc_uu1), dtype=np.float32).reshape(
            nx, ny, nz, 4
        )
    finally:
        for buf in (
            buf_params,
            buf_fast,
            buf_lad,
            buf_fa,
            buf_fb,
            buf_u_ut,
            buf_acc_u,
            buf_acc_uu0,
            buf_acc_uu1,
            buf_vagg,
            buf_refl,
            buf_u_in,
        ):
            buf.destroy()

    tid = time.perf_counter() - t0
    hast_skala = inflode.u_ref_m_s / ul
    visk_skala = dx * dx / dt_s
    medel_u = np.moveaxis(acc_u[:, :, :, :3], 3, 0).astype(np.float64)
    medel_nut = acc_u[:, :, :, 3].astype(np.float64)
    var_sum = (
        np.maximum(
            acc_uu0[:, :, :, 0].astype(np.float64)
            + acc_uu0[:, :, :, 1].astype(np.float64)
            + acc_uu0[:, :, :, 2].astype(np.float64),
            0.0,
        )
        / float(n_prov)
    )
    u_std = (
        np.sqrt(np.maximum(acc_uu1[:, :, :, 3].astype(np.float64), 0.0) / float(n_prov))
        * hast_skala
        * luft_mask
    )
    k_res = 0.5 * var_sum * hast_skala**2
    hojd_m = nz * dx
    l_m = np.minimum(KAPPA * z, param.blandningslangd_max_andel * hojd_m)[None, None, :]
    nu_res = C_MU**0.25 * l_m * np.sqrt(k_res)
    nu_t = (medel_nut * visk_skala + nu_res) * luft_mask
    u_m_s = medel_u * hast_skala * luft_mask[None]

    mlups = n_celler * n_steg_tot / max(tid, 1e-9) / 1e6
    _logg(
        f"klar (wgpu): {n_steg_tot} steg på {tid:.2f} s ({n_steg_tot / max(tid, 1e-9):.1f} steg/s, "
        f"{mlups:.2f} MLUPS)"
    )
    meta: dict[str, Any] = {
        "kontrakt": KONTRAKT_KL1,
        "metod": "D3Q19 reguljariserad BGK + Smagorinsky (LES), Guo-kraft (wgpu WGSL)",
        "backend": "wgpu",
        "karna": "tre_pass",
        "berakningsplats": plats,
        "gpu_adapter": adapter_meta["device"],
        "gpu_backend_type": adapter_meta["backend_type"],
        "lbm_parametrar": asdict(param),
        "u_lattice": ul,
        "vaggmodell": param.vaggmodell,
        "z0_vagg_m": z0_vagg_m if param.vaggmodell != "ingen" else None,
        "inflodesturbulens": param.inflodesturbulens if storning is not None else None,
        "steg_upprampning": n_ramp,
        "steg_medel": n_medel,
        "steg_totalt": n_steg_tot,
        "medelprov": n_prov,
        "dt_s": dt_s,
        "tau0": tau0,
        "tau_min": tau_min,
        "max_mach": max_mach,
        "divergerat": False,
        "tid_s": tid,
        "mlups": mlups,
        "nu_t_ansats": "medel(nu_t_SGS) + C_mu^(1/4)*min(kappa*z, 0.1*H)*sqrt(k_res)",
    }
    return Vindfalt(
        grid=grid,
        inflode=inflode,
        u_m_s=u_m_s,
        nu_t_m2_s=nu_t,
        medelperiod_s=n_medel * dt_s,
        metadata=meta,
        u_std_m_s=u_std,
    )
