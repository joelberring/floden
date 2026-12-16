"""Gemensam array-backend (NumPy på CPU / valfri CuPy på CUDA-GPU).

`cupy` är aldrig ett hårt krav: när CUDA eller CuPy saknas faller `enhet="auto"` rent
tillbaka till `numpy`. När användaren uttryckligen kräver `enhet="cuda"` utan tillgänglig
GPU kastas alltid `GpuFel` (inga tysta fallbacks).
"""

from __future__ import annotations

import importlib
import os
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

Enhet = Literal["auto", "cpu", "cuda"]
BackendNamn = Literal["cpu", "cuda"]
_GILTIGA_ENHETER = frozenset({"auto", "cpu", "cuda"})


class GpuFel(Exception):
    """Fel vid val eller initiering av GPU-backend."""


def _hamta_cupy() -> Any | None:
    """Returnerar `cupy`-modulen om den finns och minst en CUDA-enhet är tillgänglig."""
    try:
        cp = importlib.import_module("cupy")
    except Exception:
        return None
    try:
        antal = int(cp.cuda.runtime.getDeviceCount())
    except Exception:
        return None
    return cp if antal > 0 else None


def cuda_tillganglig() -> bool:
    """Returnerar True om CuPy och minst en CUDA-GPU är tillgängliga."""
    return _hamta_cupy() is not None


def hamta_backend(enhet: str = "auto") -> tuple[Any, BackendNamn]:
    """Returnerar `(xp, namn)` där `xp` är `cupy` eller `numpy` och `namn` är `'cuda'`/`'cpu'`.

    Args:
        enhet: `'auto'` (CUDA om tillgänglig, annars CPU), `'cpu'` (alltid NumPy),
            eller `'cuda'` (kräver CUDA, annars `GpuFel`).
    """
    if enhet not in _GILTIGA_ENHETER:
        raise GpuFel(f"Ogiltig enhet '{enhet}'. Förväntade 'auto', 'cpu' eller 'cuda'.")
    if enhet == "cpu":
        return np, "cpu"
    cp = _hamta_cupy()
    if cp is not None:
        return cp, "cuda"
    if enhet == "cuda":
        raise GpuFel(
            "CUDA-GPU begärdes (enhet='cuda'), men CuPy eller fungerande CUDA-enhet saknas. "
            "Använd enhet='cpu' eller enhet='auto' för CPU-körning."
        )
    return np, "cpu"


def ar_gpu_backend(xp: Any) -> bool:
    """Returnerar True om `xp` inte är `numpy` (t.ex. `cupy` eller mockad GPU-backend)."""
    return xp is not np


def berakningsplats(enhet_namn: str, dtyp: Any = np.float64) -> str:
    """Returnerar K0-etikett för beräkningsplats (`cpu_f64`, `cuda_f64`, `wgpu_metal_f32`, ...)."""
    dt = np.dtype(dtyp)
    prec = "f32" if dt == np.float32 else "f64" if dt == np.float64 else str(dt)
    return f"{enhet_namn}_{prec}"


def _hamta_wgpu() -> Any | None:
    """Returnerar `wgpu`-modulen om den är installerad, annars `None`."""
    try:
        return importlib.import_module("wgpu")
    except Exception:
        return None


def _wgpu_adapter_metadata(adapter: Any) -> dict[str, Any]:
    """Extraherar deterministisk adapter-metadata från en wgpu-adapter."""
    info = dict(getattr(adapter, "info", {}) or {})
    limits_raw = dict(getattr(adapter, "limits", {}) or {})
    limits = {
        str(k): int(v)
        for k, v in limits_raw.items()
        if isinstance(v, int) and not isinstance(v, bool)
    }
    return {
        "vendor": str(info.get("vendor", "")),
        "architecture": str(info.get("architecture", "")),
        "device": str(info.get("device", "")),
        "description": str(info.get("description", "")),
        "adapter_type": str(info.get("adapter_type", "")),
        "backend_type": str(info.get("backend_type", "")),
        "limits": limits,
    }


FLODEN_WGPU_TILLAT_MJUKVARA_ENV = "FLODEN_WGPU_TILLAT_MJUKVARA"


def _mjukvara_tillaten(tillat_mjukvara: bool) -> bool:
    """Sant om en mjukvaruadapter (t.ex. llvmpipe) får användas.

    `FLODEN_WGPU_TILLAT_MJUKVARA=1` är till för tester och CI utan grafikkort: shadern körs då
    på processorn, långsamt men med samma WGSL-kod. Förvalet är av, så att en server utan
    grafikkort aldrig råkar räkna en riktig körning på en mjukvaruadapter.
    """
    if tillat_mjukvara:
        return True
    return os.environ.get(FLODEN_WGPU_TILLAT_MJUKVARA_ENV, "").strip() in ("1", "true", "ja")


def hamta_wgpu_enhet(*, tillat_mjukvara: bool = False) -> tuple[Any, dict[str, Any]]:
    """Initierar wgpu-enhet för lokal GPU-beräkning (Metal/Vulkan/DX12).

    Returnerar `(device, metadata)`. Kastar `GpuFel` om `wgpu` saknas eller ingen
    hårdvaruadapter finns (om inte `tillat_mjukvara=True` eller
    `FLODEN_WGPU_TILLAT_MJUKVARA=1`).
    """
    tillat_mjukvara = _mjukvara_tillaten(tillat_mjukvara)
    wgpu_mod = _hamta_wgpu()
    if wgpu_mod is None:
        raise GpuFel(
            "Lokal WebGPU/wgpu begärdes, men paketet 'wgpu' är inte installerat. "
            "Installera lokalt med `uv pip install wgpu` eller `pip install wgpu`."
        )
    try:
        adapter = wgpu_mod.gpu.request_adapter_sync(power_preference="high-performance")
    except Exception as exc:
        raise GpuFel(f"Kunde inte begära wgpu-adapter: {exc}") from exc
    if adapter is None:
        raise GpuFel("Ingen wgpu-adapter hittades på värddatorn.")
    meta = _wgpu_adapter_metadata(adapter)
    if not tillat_mjukvara and meta.get("adapter_type", "").lower() == "cpu":
        raise GpuFel(
            f"Endast mjukvaruadapter '{meta.get('device', '')}' hittades; hårdvaru-GPU krävs."
        )
    try:
        device = adapter.request_device_sync()
    except Exception as exc:
        raise GpuFel(f"Kunde inte öppna wgpu-enhet ({meta.get('device', '')}): {exc}") from exc
    return device, meta


def wgpu_tillganglig(*, tillat_mjukvara: bool = False) -> bool:
    """Returnerar True om `wgpu` kan öppna en hårdvaruadapter (t.ex. Apple M4 Metal)."""
    wgpu_mod = _hamta_wgpu()
    if wgpu_mod is None:
        return False
    try:
        adapter = wgpu_mod.gpu.request_adapter_sync(power_preference="high-performance")
    except Exception:
        return False
    if adapter is None:
        return False
    meta = _wgpu_adapter_metadata(adapter)
    tillat_mjukvara = _mjukvara_tillaten(tillat_mjukvara)
    return not (not tillat_mjukvara and meta.get("adapter_type", "").lower() == "cpu")


def wgpu_berakningsplats(meta: dict[str, Any], dtyp: Any = np.float32) -> str:
    """Returnerar specifik K0-etikett för wgpu, t.ex. `wgpu_metal_f32`."""
    backend_typ = str(meta.get("backend_type", "")).strip().lower()
    if backend_typ:
        return berakningsplats(f"wgpu_{backend_typ}", dtyp)
    return berakningsplats("wgpu", dtyp)


def gpu_diagnostik() -> dict[str, Any]:
    """Deterministisk hårdvarudiagnostik för tillgängliga GPU-backends (CUDA & wgpu/Metal)."""
    cuda_ok = cuda_tillganglig()
    cuda_vram = tillgangligt_vram_mb() if cuda_ok else None
    wgpu_meta: dict[str, Any] | None = None
    wgpu_ok = False
    wgpu_fel: str | None = None
    try:
        _dev, wgpu_meta = hamta_wgpu_enhet(tillat_mjukvara=False)
        wgpu_ok = True
    except GpuFel as exc:
        wgpu_fel = str(exc)

    if cuda_ok:
        rekommenderad = "cuda_f64"
    elif wgpu_ok and wgpu_meta is not None:
        rekommenderad = wgpu_berakningsplats(wgpu_meta, np.float32)
    else:
        rekommenderad = "cpu_f64"

    return {
        "cuda_tillganglig": cuda_ok,
        "cuda_vram_mb": cuda_vram,
        "wgpu_tillganglig": wgpu_ok,
        "wgpu_adapter": wgpu_meta,
        "wgpu_fel": wgpu_fel,
        "rekommenderad_berakningsplats": rekommenderad,
    }


def till_enhet(arr: Any, xp: Any, *, dtype: Any = None) -> Any:
    """Flyttar array till angiven backend `xp` (och valfri `dtype`)."""
    if dtype is not None:
        return xp.asarray(arr, dtype=dtype)
    return xp.asarray(arr)


def till_numpy(arr: Any) -> NDArray[Any]:
    """Konverterar en array från CuPy/mock-backend eller NumPy till `numpy.ndarray`."""
    get_fn = getattr(arr, "get", None)
    if callable(get_fn):
        return np.asarray(get_fn())
    return np.asarray(arr)


def synkronisera(xp: Any) -> None:
    """Synkroniserar GPU-strömmen för korrekt tidtagning (no-op för NumPy)."""
    cuda = getattr(xp, "cuda", None)
    if cuda is None:
        return
    stream_cls = getattr(cuda, "Stream", None)
    if stream_cls is None:
        return
    null_stream = getattr(stream_cls, "null", None)
    if null_stream is None:
        return
    sync = getattr(null_stream, "synchronize", None)
    if callable(sync):
        sync()


def tillgangligt_vram_mb() -> float | None:
    """Returnerar fritt GPU-minne (MB) om CUDA finns tillgängligt, annars `None`."""
    cp = _hamta_cupy()
    if cp is None:
        return None
    try:
        fritt_bytes, _totalt_bytes = cp.cuda.Device().mem_info
        return float(fritt_bytes) / (1024.0 * 1024.0)
    except Exception:
        return None
