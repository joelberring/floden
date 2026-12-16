# SPDX-License-Identifier: MIT
"""GPU-kärna för 3D-LBM (D3Q19) via WebGPU/WGSL: sammanslagen kärna, ett pass per tidssteg.

Kör `steg` i `webb/src/gpu/shaders/luft_lbm_d3q19.wgsl` i float32. Arbetet är delat i tre led
så att samma kod räknar oavsett var grafikkortet sitter:

1. `forbered_lbm_jobb` (CPU): allt som beror på geometri, inflöde och parametrar räknas ut i
   gitterenheter och samlas i ett `LbmJobb` (tabell över fasta grannar, koefficienter, profil,
   antal steg).
2. GPU-loopen: `kor_lbm_jobb_wgpu` här (lokalt grafikkort via `wgpu`) eller webbläsaren
   (`webb/src/gpu/luftLayout.ts`, samma shader och samma jobb, se `luft.klientfalt`).
3. `vindfalt_ur_ackumulatorer` (CPU): medelvärdena från GPU:n görs om till ett `Vindfalt` i
   fysikaliska enheter.

Jämfört med tre-pass-kärnan (`luft.wgpu_lbm_referens`) läses och skrivs varje population en
gång per tidssteg i stället för två, fasta grannar slås upp i en tabell i stället för 18
läsningar av `fast`, och hastighetsfältet skrivs bara de steg som kontrolleras.
"""

from __future__ import annotations

import hashlib
import math
import struct
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from numpy.typing import NDArray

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
PARAMS_BYTES = 80

FLAGGA_FORSTA = 1
FLAGGA_SKRIV_U = 2
FLAGGA_KOEF = 4
TAB_FAST = 0x80000000
TAB_STUDS = 0x40000000
TAB_INGEN = 0x3FFFFFFF  # sex riktningar à fem bitar, alla 31 = dra från grannen

INFLODESRAND_ID = {"jamvikt": 0, "extrapolation": 1}
UTFLODESRAND_ID = {"noll_gradient": 0, "tryck": 1}

METOD_TEXT = "D3Q19 reguljariserad BGK + Smagorinsky (LES), Guo-kraft (WGSL, ett pass per steg)"
NU_T_ANSATS = "medel(nu_t_SGS) + C_mu^(1/4)*min(kappa*z, 0.1*H)*sqrt(k_res)"


def ladda_lbm_shader() -> str:
    """WGSL-koden för LBM-kärnan (samma fil som webbklienten bygger in)."""
    if not _SHADER_SOKVAG.is_file():
        raise LuftFel(f"Saknar WGSL-shader för LBM: {_SHADER_SOKVAG}")
    return _SHADER_SOKVAG.read_text(encoding="utf-8")


def shader_sha256() -> str:
    """Kontrollsumma för shadern. Ingår i klientjobbens nyckel: ny shader ger nya nycklar."""
    return hashlib.sha256(ladda_lbm_shader().encode("utf-8")).hexdigest()


def packa_params(
    *,
    nx: int,
    ny: int,
    nz: int,
    tau0: float,
    cs_smag2: float,
    cd_dx: float,
    samla: int,
    prov_nr: int,
    inflodesrand: int,
    utflodesrand: int,
    bruk_vagg_koef: int,
    u_in_offset: int,
    flaggor: int,
    x_periodisk: int = 0,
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
        0,  # bruk_refl_tab: bara tre-pass-kärnan
        bruk_vagg_koef,
        u_in_offset,
        0.0,
        0.0,
        0.0,
        flaggor,
        0,
        0,
    )


@dataclass(frozen=True)
class LbmJobb:
    """Allt GPU-kärnan behöver för en vindriktning, i gitterenheter (inga fysikaliska enheter)."""

    nx: int
    ny: int
    nz: int
    tau0: float
    cs_smag2: float
    cd_dx: float
    n_ramp: int
    n_medel: int
    medel_intervall_steg: int
    kontroll_intervall_steg: int
    inflodesrand: int
    utflodesrand: int
    bruk_vagg_koef: bool
    start_profil: bool
    mach_max: float
    u_lattice: float
    dt_s: float
    z0_vagg_m: float
    n_luft: int
    tab: NDArray[np.uint32]  # (n_celler, 4)
    cell_koef: NDArray[np.float32] | None  # (n_celler, 4) eller None (ingen vegetation/vägg)
    u_in_z: NDArray[np.float64]  # (nz,) inflödesprofil i gitterenheter

    @property
    def n_celler(self) -> int:
        return self.nx * self.ny * self.nz

    @property
    def n_steg(self) -> int:
        return self.n_ramp + self.n_medel

    @property
    def n_prov(self) -> int:
        """Antal prov till medelvärdet: vart `medel_intervall_steg`:e steg i medelperioden."""
        return (self.n_medel + self.medel_intervall_steg - 1) // self.medel_intervall_steg

    def u_in_vec4(self) -> NDArray[np.float32]:
        """Den fasta inflödesprofilen som (ny, nz, 4) float32 (bara x är skild från 0)."""
        ut = np.zeros((self.ny, self.nz, 4), dtype=np.float32)
        ut[:, :, 0] = self.u_in_z[None, :]
        return ut


@dataclass(frozen=True)
class Ackumulatorer:
    """Det GPU-loopen lämnar tillbaka: medelvärden över medelperioden i gitterenheter."""

    medel: NDArray[np.float32]  # (n_celler, 4): medel av ux, uy, uz och nu_t (SGS)
    var_summa: NDArray[np.float32]  # (n_celler,): Welford-summa för u'u' + v'v' + w'w'
    uh_var_summa: NDArray[np.float32]  # (n_celler,): Welford-summa för variansen av |u_h|
    n_prov: int
    max_mach: float
    tau_min: float
    tid_s: float


def bygg_tabell(
    fast: NDArray[np.bool_], vaggmodell: str, z0_vagg_celler: float | None
) -> tuple[NDArray[np.uint32], NDArray[np.float32] | None]:
    """Tabellen över fasta grannar (`tab`) och väggmodellens koefficienter per cell.

    Utan väggmodell: en inkommande population vars källa är mark (under k = 0) eller en fast
    cell ersätts av den motsatta egna populationen (halvvägs bounce-back), precis som i
    tre-pass-kärnan. Taket står inte i tabellen (shadern speglar där). Med `loglag`: tabellen
    från `luft.lbm._vaggreflektioner` (spegling vid plana väggar, bounce-back annars).
    """
    from luft.lbm import C_D3Q19, KAPPA, MOTSATT, _skifta_mask, _vaggreflektioner

    nx, ny, nz = fast.shape
    n = fast.size
    r_karta = np.full((19, n), 31, dtype=np.uint8)
    vagg_koef: NDArray[np.float32] | None = None
    if vaggmodell == "loglag":
        if z0_vagg_celler is None or z0_vagg_celler <= 0.0:
            raise LuftFel("vaggmodell='loglag' kräver z0_vagg_celler > 0.")
        refl, vagg, _n_bb = _vaggreflektioner(fast, False)
        for i_q, r_q, idx_arr in refl:
            r_karta[i_q, idx_arr] = np.uint8(r_q)
        vagg_koef = np.zeros((n, 3), dtype=np.float32)
        koef_val = float((KAPPA / math.log((0.5 + z0_vagg_celler) / z0_vagg_celler)) ** 2)
        for axel, idx_arr, antal, _bort in vagg:
            vagg_koef[idx_arr, axel] = antal * koef_val
    else:
        luft = ~fast
        for q in range(1, 19):
            kalla = _skifta_mask(fast, C_D3Q19[q], False) & luft
            if int(C_D3Q19[q, 2]) == -1:
                kalla[:, :, nz - 1] = False  # källan ligger ovanför taket: shadern speglar
            r_karta[q, kalla.reshape(-1)] = np.uint8(MOTSATT[q])
    tab = np.zeros((n, 4), dtype=np.uint32)
    for q in range(19):
        tab[:, q // 6] |= r_karta[q].astype(np.uint32) << np.uint32((q % 6) * 5)
    fast_platt = fast.reshape(-1)
    har_studs = np.any(r_karta[1:] < 19, axis=0) & ~fast_platt
    tab[har_studs, 3] |= np.uint32(TAB_STUDS)
    tab[fast_platt, 3] |= np.uint32(TAB_FAST)
    return tab, vagg_koef


def forbered_lbm_jobb(grid: Voxelgrid, inflode: Inflode, param: LbmParametrar) -> LbmJobb:
    """Räknar ut GPU-jobbet för en vindriktning. Kastar `LuftFel` om körningen inte går att göra."""
    from luft.lbm import valj_u_lattice

    if param.vaggmodell == "loglag" and param.vagg_provhojd_celler > 0:
        raise LuftFel(
            "wgpu-backend stöder för närvarande endast vagg_provhojd_celler=0 "
            "(standard i LbmParametrar)."
        )
    nx, ny, nz = grid.form
    if nx < 3 or ny < 1 or nz < 2:
        raise LuftFel("Rutnätet är för litet (minst 3 × 1 × 2).")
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
    if n_ramp + n_medel > param.max_steg:
        raise LuftFel(f"Körningen kräver {n_ramp + n_medel} steg > max_steg={param.max_steg}.")

    z0_vagg_m = inflode.z0_m if param.z0_vagg_m is None else param.z0_vagg_m
    fast_np = grid.fast.astype(np.bool_)
    tab, vagg_koef = bygg_tabell(fast_np, param.vaggmodell, z0_vagg_m / dx)
    lad = grid.lad_m2_m3.reshape(-1).astype(np.float32)
    cell_koef: NDArray[np.float32] | None = None
    if vagg_koef is not None or bool(np.any(lad > 0.0)):
        cell_koef = np.zeros((fast_np.size, 4), dtype=np.float32)
        if vagg_koef is not None:
            cell_koef[:, :3] = vagg_koef
        cell_koef[:, 3] = lad
    return LbmJobb(
        nx=nx,
        ny=ny,
        nz=nz,
        tau0=float(tau0),
        cs_smag2=float(param.smagorinsky_cs) ** 2,
        cd_dx=float(param.cd_vegetation) * float(dx),
        n_ramp=n_ramp,
        n_medel=n_medel,
        medel_intervall_steg=int(param.medel_intervall_steg),
        kontroll_intervall_steg=int(param.kontroll_intervall_steg),
        inflodesrand=INFLODESRAND_ID[param.inflodesrand],
        utflodesrand=UTFLODESRAND_ID[param.utflodesrand],
        bruk_vagg_koef=vagg_koef is not None,
        start_profil=param.start == "profil",
        mach_max=float(param.mach_max),
        u_lattice=float(ul),
        dt_s=float(dt_s),
        z0_vagg_m=float(z0_vagg_m),
        n_luft=int(np.count_nonzero(~fast_np)),
        tab=np.ascontiguousarray(tab),
        cell_koef=cell_koef,
        u_in_z=np.asarray(u_in_z, dtype=np.float64),
    )


def _layout(wgpu: Any, device: Any, entries: list[tuple[int, str, bool]]) -> Any:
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


def kor_lbm_jobb_wgpu(
    jobb: LbmJobb,
    *,
    f_init: NDArray[np.float32] | None = None,
    u_in_for_steg: Callable[[int], NDArray[np.float64]] | None = None,
    logg: Callable[[str], None] | None = None,
) -> tuple[Ackumulatorer, dict[str, Any]]:
    """Kör GPU-loopen för ett jobb på lokalt grafikkort. Returnerar medelvärdena och adaptern.

    `f_init`: starttillstånd (19 · n_celler) float32. Utan det sätter GPU:n jämvikt med
    inflödesprofilen (`jobb.start_profil`) eller vila. `u_in_for_steg(n)` ger inflödet
    (3, ny, nz) som tre-pass-kärnan satte efter steg `n`; utan den används den fasta profilen.
    """
    import importlib

    try:
        wgpu = importlib.import_module("wgpu")
        device, adapter_meta = hamta_wgpu_enhet(tillat_mjukvara=False)
    except (ImportError, GpuFel) as exc:
        raise LuftFel(f"Kunde inte starta lokal wgpu-GPU för luft: {exc}") from exc

    nx, ny, nz = jobb.nx, jobb.ny, jobb.nz
    n_celler = jobb.n_celler
    n_steg_tot = jobb.n_steg
    modul = device.create_shader_module(code=ladda_lbm_shader())
    bgl_steg = _layout(
        wgpu,
        device,
        [
            (0, "uniform", True),
            (3, "read", False),
            (4, "read_write", False),
            (5, "read_write", False),
            (6, "read_write", False),
            (11, "read", False),
            (12, "read", False),
            (13, "read", False),
            (14, "read_write", False),
        ],
    )
    bgl_init = _layout(
        wgpu,
        device,
        [(0, "uniform", True), (4, "read_write", False), (11, "read", False), (12, "read", False)],
    )
    pipe_steg = device.create_compute_pipeline(
        layout=device.create_pipeline_layout(bind_group_layouts=[bgl_steg]),
        compute={"module": modul, "entry_point": "steg"},
    )

    batch_steg = max(1, jobb.kontroll_intervall_steg)
    u_usage = wgpu.BufferUsage
    statiskt_inflode = u_in_for_steg is None
    buffrar: list[Any] = []

    def ny_buffert(**kw: Any) -> Any:
        b = (
            device.create_buffer_with_data(**kw) if "data" in kw else device.create_buffer(**kw)
        )
        buffrar.append(b)
        return b

    try:
        buf_params = ny_buffert(
            size=batch_steg * _UNIFORM_STRIDE_BYTES, usage=u_usage.UNIFORM | u_usage.COPY_DST
        )
        buf_tab = ny_buffert(data=jobb.tab, usage=u_usage.STORAGE)
        koef = jobb.cell_koef if jobb.cell_koef is not None else np.zeros((1, 4), np.float32)
        buf_koef = ny_buffert(data=np.ascontiguousarray(koef), usage=u_usage.STORAGE)
        f_usage = u_usage.STORAGE | u_usage.COPY_DST
        if f_init is not None:
            f0 = np.ascontiguousarray(f_init.reshape(-1), dtype=np.float32)
            if f0.size != 19 * n_celler:
                raise LuftFel("f_init har fel storlek.")
            buf_f = [ny_buffert(data=f0, usage=f_usage)]
        else:
            buf_f = [ny_buffert(size=19 * n_celler * 4, usage=f_usage)]
        buf_f.append(ny_buffert(size=19 * n_celler * 4, usage=f_usage))
        buf_u_ut = ny_buffert(size=n_celler * 16, usage=u_usage.STORAGE | u_usage.COPY_SRC)
        buf_acc_u = ny_buffert(size=n_celler * 16, usage=u_usage.STORAGE | u_usage.COPY_SRC)
        buf_acc_b = ny_buffert(size=n_celler * 16, usage=u_usage.STORAGE | u_usage.COPY_SRC)
        u_in_platser = 1 if statiskt_inflode else batch_steg
        buf_u_in = ny_buffert(
            size=u_in_platser * ny * nz * 16, usage=u_usage.STORAGE | u_usage.COPY_DST
        )
        if statiskt_inflode:
            device.queue.write_buffer(buf_u_in, 0, np.ascontiguousarray(jobb.u_in_vec4()))

        def bind_steg(kalla: Any, mal: Any) -> Any:
            return device.create_bind_group(
                layout=bgl_steg,
                entries=[
                    {
                        "binding": 0,
                        "resource": {"buffer": buf_params, "offset": 0, "size": PARAMS_BYTES},
                    },
                    {"binding": 3, "resource": {"buffer": kalla}},
                    {"binding": 4, "resource": {"buffer": mal}},
                    {"binding": 5, "resource": {"buffer": buf_u_ut}},
                    {"binding": 6, "resource": {"buffer": buf_acc_u}},
                    {"binding": 11, "resource": {"buffer": buf_u_in}},
                    {"binding": 12, "resource": {"buffer": buf_tab}},
                    {"binding": 13, "resource": {"buffer": buf_koef}},
                    {"binding": 14, "resource": {"buffer": buf_acc_b}},
                ],
            )

        bg_steg = [bind_steg(buf_f[0], buf_f[1]), bind_steg(buf_f[1], buf_f[0])]
        wg = ((nx + 3) // 4, (ny + 3) // 4, (nz + 3) // 4)
        flagga_koef = FLAGGA_KOEF if jobb.cell_koef is not None else 0

        def params(samla: int, prov_nr: int, u_in_offset: int, flaggor: int) -> bytes:
            return packa_params(
                nx=nx,
                ny=ny,
                nz=nz,
                tau0=jobb.tau0,
                cs_smag2=jobb.cs_smag2,
                cd_dx=jobb.cd_dx,
                samla=samla,
                prov_nr=prov_nr,
                inflodesrand=jobb.inflodesrand,
                utflodesrand=jobb.utflodesrand,
                bruk_vagg_koef=1 if jobb.bruk_vagg_koef else 0,
                u_in_offset=u_in_offset,
                flaggor=flaggor | flagga_koef,
            )

        if f_init is None and jobb.start_profil:
            # Starttillståndet räknas på GPU:n (jämvikt med inflödesprofilen).
            if not statiskt_inflode:
                device.queue.write_buffer(buf_u_in, 0, np.ascontiguousarray(jobb.u_in_vec4()))
            pipe_init = device.create_compute_pipeline(
                layout=device.create_pipeline_layout(bind_group_layouts=[bgl_init]),
                compute={"module": modul, "entry_point": "initiera"},
            )
            bg_init = device.create_bind_group(
                layout=bgl_init,
                entries=[
                    {
                        "binding": 0,
                        "resource": {"buffer": buf_params, "offset": 0, "size": PARAMS_BYTES},
                    },
                    {"binding": 4, "resource": {"buffer": buf_f[0]}},
                    {"binding": 11, "resource": {"buffer": buf_u_in}},
                    {"binding": 12, "resource": {"buffer": buf_tab}},
                ],
            )
            device.queue.write_buffer(buf_params, 0, params(0, 0, 0, 0))
            enc = device.create_command_encoder()
            cpass = enc.begin_compute_pass()
            cpass.set_pipeline(pipe_init)
            cpass.set_bind_group(0, bg_init, [0])
            cpass.dispatch_workgroups(*wg)
            cpass.end()
            device.queue.submit([enc.finish()])

        def _logg(s: str) -> None:
            if logg is not None:
                logg(s)

        n_prov = 0
        max_mach = 0.0
        tau_min = float("inf")
        t0 = time.perf_counter()
        nasta_logg = 0.1
        luft_platt = (jobb.tab[:, 3] & np.uint32(TAB_FAST)) == 0
        params_staging = bytearray(batch_steg * _UNIFORM_STRIDE_BYTES)
        u_in_forra: NDArray[np.float64] | None = None

        steg = 0
        while steg < n_steg_tot:
            k_steg = min(batch_steg, n_steg_tot - steg)
            u_in_batch = (
                None if statiskt_inflode else np.zeros((k_steg, ny, nz, 4), dtype=np.float32)
            )
            for b_i in range(k_steg):
                n = steg + b_i
                if u_in_batch is not None and u_in_for_steg is not None:
                    # Randen i steg n sätts med inflödet från steg n − 1 (tre-pass-kärnan satte
                    # det sist i steg n − 1). Steg 0 har ingen rand (FLAGGA_FORSTA).
                    u_in_nu = u_in_for_steg(n)
                    kalla_u = u_in_nu if u_in_forra is None else u_in_forra
                    u_in_batch[b_i, :, :, 0] = kalla_u[0]
                    u_in_batch[b_i, :, :, 1] = kalla_u[1]
                    u_in_batch[b_i, :, :, 2] = kalla_u[2]
                    u_in_forra = u_in_nu
                samla = (
                    1
                    if (n >= jobb.n_ramp and (n - jobb.n_ramp) % jobb.medel_intervall_steg == 0)
                    else 0
                )
                if samla:
                    n_prov += 1
                flaggor = (FLAGGA_FORSTA if n == 0 else 0) | (
                    FLAGGA_SKRIV_U if b_i == k_steg - 1 else 0
                )
                p_bytes = params(
                    samla, n_prov, 0 if statiskt_inflode else b_i * ny * nz, flaggor
                )
                off = b_i * _UNIFORM_STRIDE_BYTES
                params_staging[off : off + len(p_bytes)] = p_bytes

            device.queue.write_buffer(
                buf_params, 0, bytes(params_staging[: k_steg * _UNIFORM_STRIDE_BYTES])
            )
            if u_in_batch is not None:
                device.queue.write_buffer(buf_u_in, 0, np.ascontiguousarray(u_in_batch))

            enc = device.create_command_encoder()
            cpass = enc.begin_compute_pass()
            cpass.set_pipeline(pipe_steg)
            for b_i in range(k_steg):
                cpass.set_bind_group(0, bg_steg[(steg + b_i) % 2], [b_i * _UNIFORM_STRIDE_BYTES])
                cpass.dispatch_workgroups(*wg)
            cpass.end()
            device.queue.submit([enc.finish()])

            # Kontroll av `u_ut` efter varje batch (`kontroll_intervall_steg` steg)
            u_ut_ra = np.frombuffer(device.queue.read_buffer(buf_u_ut), dtype=np.float32).reshape(
                n_celler, 4
            )
            if not bool(np.all(np.isfinite(u_ut_ra))):
                raise LuftFel(
                    f"LBM-fältet (wgpu) innehåller NaN/Inf efter steg {steg + k_steg} – divergens."
                )
            u_xyz = u_ut_ra[:, :3]
            usq = np.sum(u_xyz * u_xyz, axis=1) * luft_platt
            mach = float(np.sqrt(np.max(usq)) * math.sqrt(3.0))
            if not math.isfinite(mach):
                raise LuftFel(
                    f"Icke ändligt Machtal (wgpu) efter steg {steg + k_steg} – divergens."
                )
            max_mach = max(max_mach, mach)
            tau_min = min(tau_min, jobb.tau0 + 3.0 * float(np.min(u_ut_ra[:, 3])))
            if mach > jobb.mach_max:
                raise LuftFel(
                    f"Machtal {mach:.3f} > {jobb.mach_max} efter steg {steg + k_steg}. "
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
            n_celler, 4
        )
        acc_b = np.frombuffer(device.queue.read_buffer(buf_acc_b), dtype=np.float32).reshape(
            n_celler, 4
        )
        tid = time.perf_counter() - t0
        acc = Ackumulatorer(
            medel=np.array(acc_u, dtype=np.float32),
            var_summa=np.array(acc_b[:, 0], dtype=np.float32),
            uh_var_summa=np.array(acc_b[:, 2], dtype=np.float32),
            n_prov=n_prov,
            max_mach=max_mach,
            tau_min=tau_min,
            tid_s=tid,
        )
    finally:
        for buf in buffrar:
            buf.destroy()
    return acc, adapter_meta


def vindfalt_ur_ackumulatorer(
    grid: Voxelgrid,
    inflode: Inflode,
    param: LbmParametrar,
    jobb: LbmJobb,
    acc: Ackumulatorer,
    meta_extra: dict[str, Any],
) -> Vindfalt:
    """Medelvärdena från GPU-loopen i gitterenheter → `Vindfalt` i fysikaliska enheter (KL1)."""
    from luft.lbm import C_MU, KAPPA

    nx, ny, nz = jobb.nx, jobb.ny, jobb.nz
    n = jobb.n_celler
    if grid.form != (nx, ny, nz):
        raise LuftFel("Jobbet hör inte till det här rutnätet.")
    if acc.medel.shape != (n, 4) or acc.var_summa.shape != (n,) or acc.uh_var_summa.shape != (n,):
        raise LuftFel("Ackumulatorerna har fel form för rutnätet.")
    if acc.n_prov <= 0:
        raise LuftFel("Inga prov i medelperioden.")
    dx = grid.dx_m
    luft_mask = ~grid.fast.astype(np.bool_)
    hast_skala = inflode.u_ref_m_s / jobb.u_lattice
    visk_skala = dx * dx / jobb.dt_s
    medel = acc.medel.reshape(nx, ny, nz, 4)
    medel_u = np.moveaxis(medel[:, :, :, :3], 3, 0).astype(np.float64)
    medel_nut = medel[:, :, :, 3].astype(np.float64)
    var_sum = np.maximum(acc.var_summa.reshape(nx, ny, nz).astype(np.float64), 0.0) / float(
        acc.n_prov
    )
    u_std = (
        np.sqrt(
            np.maximum(acc.uh_var_summa.reshape(nx, ny, nz).astype(np.float64), 0.0)
            / float(acc.n_prov)
        )
        * hast_skala
        * luft_mask
    )
    k_res = 0.5 * var_sum * hast_skala**2
    z = grid.cellcentrum_z_m()
    hojd_m = nz * dx
    l_m = np.minimum(KAPPA * z, param.blandningslangd_max_andel * hojd_m)[None, None, :]
    nu_res = C_MU**0.25 * l_m * np.sqrt(k_res)
    nu_t = (medel_nut * visk_skala + nu_res) * luft_mask
    u_m_s = medel_u * hast_skala * luft_mask[None]

    n_steg_tot = jobb.n_steg
    mlups = n * n_steg_tot / max(acc.tid_s, 1e-9) / 1e6
    meta: dict[str, Any] = {
        "kontrakt": KONTRAKT_KL1,
        "metod": METOD_TEXT,
        "karna": "sammanslagen",
        "lbm_parametrar": asdict(param),
        "u_lattice": jobb.u_lattice,
        "vaggmodell": param.vaggmodell,
        "z0_vagg_m": jobb.z0_vagg_m if param.vaggmodell != "ingen" else None,
        "steg_upprampning": jobb.n_ramp,
        "steg_medel": jobb.n_medel,
        "steg_totalt": n_steg_tot,
        "medelprov": acc.n_prov,
        "dt_s": jobb.dt_s,
        "tau0": jobb.tau0,
        "tau_min": acc.tau_min,
        "max_mach": acc.max_mach,
        "divergerat": False,
        "tid_s": acc.tid_s,
        "mlups": mlups,
        "nu_t_ansats": NU_T_ANSATS,
        **meta_extra,
    }
    return Vindfalt(
        grid=grid,
        inflode=inflode,
        u_m_s=u_m_s,
        nu_t_m2_s=nu_t,
        medelperiod_s=jobb.n_medel * jobb.dt_s,
        metadata=meta,
        u_std_m_s=u_std,
    )


def kor_les_wgpu(
    grid: Voxelgrid,
    inflode: Inflode,
    param: LbmParametrar,
    logg: Callable[[str], None] | None = None,
) -> Vindfalt:
    """Kör D3Q19 LBM-LES på lokal GPU via `wgpu` + WGSL (`luft_lbm_d3q19.wgsl`, kärnan `steg`)."""
    from luft.lbm import Lbm3d, SyntetiskaVirvlar, _Storning

    jobb = forbered_lbm_jobb(grid, inflode, param)
    nx, ny, nz = jobb.nx, jobb.ny, jobb.nz
    ul = jobb.u_lattice
    u_in_z = jobb.u_in_z

    # Starttillståndet räknas på CPU så att det blir bit-identiskt med Lbm3d.
    f_init: NDArray[np.float32] | None = None
    if jobb.start_profil:
        cpu_ref = Lbm3d(
            grid.fast.astype(np.bool_),
            tau0=jobb.tau0,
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
                param.inflode_langdskala_m / grid.dx_m,
                seed=param.storning_seed,
            )
        else:
            storning = _Storning(ny, nz, korrelation_steg=4.0 / ul, seed=param.storning_seed)
    n_ramp_inflode = max(1, jobb.n_ramp // 2)

    def u_in_for_steg(n: int) -> NDArray[np.float64]:
        r = math.sin(0.5 * math.pi * (n + 1) / n_ramp_inflode) ** 2 if n < n_ramp_inflode else 1.0
        u_in = profil if jobb.start_profil else profil * r
        if storning is not None:
            u_in = u_in + inflode.turbulensintensitet * r * u_in_z[None, None, :] * storning.nasta()
        return u_in

    statiskt = storning is None and jobb.start_profil

    def _logg(s: str) -> None:
        if logg is not None:
            logg(s)

    _logg(
        f"LBM-LES wgpu {nx}×{ny}×{nz} ({jobb.n_luft} luftceller), dx={grid.dx_m} m, "
        f"dt={jobb.dt_s:.4g} s, u_lattice={ul:.4g}, tau0={jobb.tau0:.6f}, "
        f"steg: {jobb.n_ramp} upprampning + {jobb.n_medel} medel"
    )
    acc, adapter_meta = kor_lbm_jobb_wgpu(
        jobb, f_init=f_init, u_in_for_steg=None if statiskt else u_in_for_steg, logg=logg
    )
    plats = wgpu_berakningsplats(adapter_meta, np.float32)
    falt = vindfalt_ur_ackumulatorer(
        grid,
        inflode,
        param,
        jobb,
        acc,
        {
            "backend": "wgpu",
            "berakningsplats": plats,
            "gpu_adapter": adapter_meta["device"],
            "gpu_backend_type": adapter_meta["backend_type"],
            "inflodesturbulens": param.inflodesturbulens if storning is not None else None,
        },
    )
    _logg(
        f"klar (wgpu, {adapter_meta['device']}, {plats}): {jobb.n_steg} steg på {acc.tid_s:.2f} s "
        f"({falt.metadata['mlups']:.2f} MLUPS)"
    )
    return falt
