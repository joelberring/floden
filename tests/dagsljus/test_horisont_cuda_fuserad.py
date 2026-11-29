"""Tester för `horisont_alla_riktningar_pa_enhet` (fuserad CUDA RawKernel-väg + CPU-fallback)."""

from __future__ import annotations

from typing import Any

import numpy as np

from dagsljus.horisont import (
    Hojdfalt,
    horisont_alla_riktningar_pa_enhet,
    horisont_riktning_ruta,
    riktningar_rad,
)


def test_horisont_alla_riktningar_fallback_matchar_cpu_exakt() -> None:
    """Utan RawKernel (NumPy-fallback) ska `horisont_alla_riktningar_pa_enhet` matcha CPU exakt."""
    ny, nx = 40, 44
    z = np.full((ny, nx), 10.0, dtype=np.float64)
    z[12:22, 16:26] = 28.0
    z[28:35, 6:14] = 19.5
    falt = Hojdfalt(z_m=z, cell_m=1.0, x_min_m=0.0, y_max_m=float(ny))
    fonster = (8, 32, 10, 34)
    phi_alla = riktningar_rad(16)

    h_alla = horisont_alla_riktningar_pa_enhet(
        falt,
        z.astype(np.float32),
        phi_alla,
        30.0,
        fonster=fonster,
        xp=np,
    )
    assert h_alla.shape == (16, 24, 24)
    assert h_alla.dtype == np.float32

    for k, phi in enumerate(phi_alla):
        h_ref, _ = horisont_riktning_ruta(falt, float(phi), 30.0, fonster=fonster)
        np.testing.assert_allclose(h_alla[k], h_ref, atol=1e-6, rtol=0.0)


def test_horisont_alla_riktningar_anropar_rawkernel_med_ratt_geometri() -> None:
    """Verifierar att en backend med `RawKernel` packar offsets/di/dj/w exakt i 1 anrop."""
    ny, nx = 24, 24
    z = np.full((ny, nx), 5.0, dtype=np.float64)
    z[6:10, 12:18] = 20.0
    falt = Hojdfalt(z_m=z, cell_m=1.0, x_min_m=0.0, y_max_m=float(ny))
    fonster = (4, 20, 4, 20)
    phi_alla = riktningar_rad(8)
    anrop: list[tuple[Any, Any, int]] = []

    class _FakeRawKernel:
        def __init__(self, code: str, name: str) -> None:
            assert "floden_horisont_alla_f32" in code
            assert name == "floden_horisont_alla_f32"

        def __call__(self, grid: Any, block: Any, args: tuple[Any, ...]) -> None:
            z_c, ny_i, nx_i, r_a, c_a, fh, fw, antal_k, offsets, di, dj, w, ut = args
            anrop.append((grid, block, int(antal_k)))
            for k in range(int(antal_k)):
                s0, s1 = int(offsets[k]), int(offsets[k + 1])
                for r_loc in range(int(fh)):
                    for c_loc in range(int(fw)):
                        r, c = int(r_a) + r_loc, int(c_a) + c_loc
                        zb = float(z_c[r, c])
                        best = 0.0
                        for s in range(s0, s1):
                            rr, cc = r + int(di[s]), c + int(dj[s])
                            if 0 <= rr < int(ny_i) and 0 <= cc < int(nx_i):
                                v = (float(z_c[rr, cc]) - zb) * float(w[s])
                                if v > best:
                                    best = v
                        ut[k, r_loc, c_loc] = np.float32(np.arctan(best))

    class _FakeCuPy:
        float32 = np.float32
        int32 = np.int32
        RawKernel = _FakeRawKernel

        @staticmethod
        def ascontiguousarray(arr: Any, dtype: Any = None) -> np.ndarray[Any, Any]:
            return np.ascontiguousarray(arr, dtype=dtype)

        @staticmethod
        def asarray(arr: Any, dtype: Any = None) -> np.ndarray[Any, Any]:
            return np.asarray(arr, dtype=dtype)

        @staticmethod
        def empty(shape: Any, dtype: Any = None) -> np.ndarray[Any, Any]:
            return np.empty(shape, dtype=dtype)

    h_gpu = horisont_alla_riktningar_pa_enhet(
        falt,
        z.astype(np.float32),
        phi_alla,
        20.0,
        fonster=fonster,
        xp=_FakeCuPy(),
    )
    assert len(anrop) == 1
    assert anrop[0] == ((1, 1, 8), (16, 16, 1), 8)
    for k, phi in enumerate(phi_alla):
        h_ref, _ = horisont_riktning_ruta(falt, float(phi), 20.0, fonster=fonster)
        np.testing.assert_allclose(h_gpu[k], h_ref, atol=1e-6, rtol=0.0)
