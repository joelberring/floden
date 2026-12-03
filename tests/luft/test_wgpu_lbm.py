"""Tester för lokal WebGPU/WGSL LBM-körning (`luft.wgpu_lbm`) och CPU-paritet."""

from __future__ import annotations

import numpy as np
import pytest

from gemensamt.gpu import wgpu_tillganglig
from luft.backend import valj_backend
from luft.geometri import voxelisera
from luft.lbm import LbmParametrar, kor_les
from luft.typer import Inflode, LuftFel


def test_valj_backend_avvisar_okand_och_wgpu_utan_hardvara(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(LuftFel, match="Okänd backend"):
        valj_backend("opencl")
    monkeypatch.setattr("luft.backend.cuda_tillganglig", lambda: False)
    monkeypatch.setattr("luft.backend.wgpu_tillganglig", lambda *, tillat_mjukvara=False: False)
    assert valj_backend("auto") == "numpy"


def test_wgpu_lbm_paritet_mot_cpu_numpy() -> None:
    if not wgpu_tillganglig():
        pytest.skip("wgpu-hårdvara saknas i denna miljö")

    hojd = np.zeros((12, 10), dtype=np.float64)
    hojd[4:7, 3:7] = 12.0
    veg = np.zeros((12, 10), dtype=np.float64)
    veg[1:3, 2:5] = 8.0
    grid = voxelisera(
        hojd,
        dx_m=4.0,
        hojd_doman_m=28.0,
        raster_dx_m=4.0,
        raster_origo_x_m=0.0,
        raster_origo_y_m=40.0,
        buffert_uppstroms_m=12.0,
        buffert_nedstroms_m=24.0,
        buffert_sidor_m=8.0,
        vegetation_hojd_m=veg,
        lad_m2_m3=0.8,
    )
    infl = Inflode(5.0, 10.0, 0.5, turbulensintensitet=0.08)
    param = LbmParametrar(
        upprampning_genomstromningar=0.5,
        medel_genomstromningar=0.5,
        vaggmodell="loglag",
        z0_vagg_m=0.5,
    )

    cpu = kor_les(grid, infl, param, backend="numpy")
    gpu = kor_les(grid, infl, param, backend="wgpu")

    assert gpu.metadata["backend"] == "wgpu"
    assert gpu.metadata["berakningsplats"].startswith("wgpu_")
    assert gpu.metadata["mlups"] > 0.0
    assert np.all(np.isfinite(gpu.u_m_s))
    assert np.all(np.isfinite(gpu.nu_t_m2_s))
    assert gpu.u_std_m_s is not None and cpu.u_std_m_s is not None

    rel_u = np.linalg.norm(cpu.u_m_s - gpu.u_m_s) / np.linalg.norm(cpu.u_m_s)
    rel_nut = np.linalg.norm(cpu.nu_t_m2_s - gpu.nu_t_m2_s) / max(
        float(np.linalg.norm(cpu.nu_t_m2_s)), 1e-12
    )
    rel_std = np.linalg.norm(cpu.u_std_m_s - gpu.u_std_m_s) / max(
        float(np.linalg.norm(cpu.u_std_m_s)), 1e-12
    )
    assert rel_u < 1e-3
    assert rel_nut < 5e-3
    assert rel_std < 5e-3


def test_kor_les_auto_fallback_vid_vagg_provhojd_och_explicit_wgpu_nekar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gap 6: `backend='auto'` faller tillbaka vid `vagg_provhojd_celler > 0`, `wgpu` nekar."""
    hojd = np.zeros((10, 8), dtype=np.float64)
    hojd[3:6, 2:5] = 8.0
    grid = voxelisera(
        hojd,
        dx_m=4.0,
        hojd_doman_m=20.0,
        raster_dx_m=4.0,
        raster_origo_x_m=0.0,
        raster_origo_y_m=32.0,
        buffert_uppstroms_m=8.0,
        buffert_nedstroms_m=16.0,
        buffert_sidor_m=4.0,
    )
    infl = Inflode(5.0, 10.0, 0.5, turbulensintensitet=0.05)
    param = LbmParametrar(
        upprampning_genomstromningar=0.25,
        medel_genomstromningar=0.25,
        vaggmodell="loglag",
        vagg_provhojd_celler=1,
        z0_vagg_m=0.5,
    )

    loggar: list[str] = []
    # Simulera att wgpu är primär auto-backend oavsett värdmaskin
    monkeypatch.setattr("luft.backend.cuda_tillganglig", lambda: False)
    monkeypatch.setattr("luft.backend.wgpu_tillganglig", lambda *, tillat_mjukvara=False: True)
    res_auto = kor_les(grid, infl, param, backend="auto", logg=loggar.append)
    assert res_auto.metadata["backend"] == "numpy"
    assert np.all(np.isfinite(res_auto.u_m_s))
    assert any("vagg_provhojd_celler > 0" in msg for msg in loggar)

    if wgpu_tillganglig():
        with pytest.raises(LuftFel, match="vagg_provhojd_celler=0"):
            kor_les(grid, infl, param, backend="wgpu")
