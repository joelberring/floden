# SPDX-License-Identifier: MIT
"""Val av beräkningsbackend: NumPy (CPU, standard), CuPy (CUDA-GPU) eller wgpu (lokal GPU).

Lösarna skrivs mot ett array-API `xp` som är `numpy` eller `cupy`, eller via
`wgpu` + WGSL-beräkningsshader på lokal hårdvaru-GPU (t.ex. Apple Silicon Metal 4).
"""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any

import numpy as np

from gemensamt.gpu import cuda_tillganglig, wgpu_tillganglig
from luft.typer import LuftFel

BACKENDS = ("numpy", "cupy", "wgpu")
VALBARA_BACKENDS = ("numpy", "cupy", "wgpu", "auto")


def valj_backend(namn: str = "auto") -> str:
    """Löser `'auto'` till konkret backend (`'cupy'`, `'wgpu'` eller `'numpy'`)."""
    if namn not in VALBARA_BACKENDS:
        raise LuftFel(f"Okänd backend '{namn}'. Välj en av {VALBARA_BACKENDS}.")
    if namn != "auto":
        return namn
    if cuda_tillganglig():
        return "cupy"
    if wgpu_tillganglig(tillat_mjukvara=False):
        return "wgpu"
    return "numpy"


def hamta_backend(namn: str = "numpy") -> ModuleType:
    """Returnerar array-modulen för backend `namn` (`'numpy'` eller `'cupy'`).

    För `'wgpu'` används den dedikerade WGSL-motorn i `luft.wgpu_lbm`.
    """
    if namn not in BACKENDS:
        raise LuftFel(f"Okänd backend '{namn}'. Välj en av {BACKENDS}.")
    if namn == "numpy":
        return np
    if namn == "wgpu":
        raise LuftFel("Backend 'wgpu' exekveras via luft.wgpu_lbm.kor_les_wgpu, inte som xp-modul.")
    try:
        return importlib.import_module("cupy")
    except ImportError as exc:  # pragma: no cover - beror på servern
        raise LuftFel(
            "Backend 'cupy' kräver paketet cupy och en CUDA-GPU (pip install cupy-cuda12x)."
        ) from exc


def till_numpy(a: Any) -> np.ndarray[Any, Any]:
    """Flyttar en array (NumPy eller CuPy) till värdminnet som NumPy-array."""
    if isinstance(a, np.ndarray):
        return a
    get = getattr(a, "get", None)
    if callable(get):
        return np.asarray(get())
    return np.asarray(a)
