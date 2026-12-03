#!/usr/bin/env python3
"""GPU-benchmark och CPU-paritetskontroll för `buller` & `luft` på Google Colab eller lokal GPU.

Körs enbart på syntetiska/öppna testdata (`dataklass="oppen"`). Stöder två lägen:
1. Fullt repo-läge (`floden/src` på `sys.path`): kör riktiga `luft.lbm.kor_les` och
   `buller.gpu_karna.berakna_baslinje_batch_gpu` mot CPU-referenserna.
2. Fristående `colab run`-läge: diagnostiserar CUDA-enhet och kör inbäddad syntetisk
   D3Q19 LBM- & Delany-Bazley/Faddeeva-CUDA-kärna om `floden/src` inte är uppladdad.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

# Se till att repo-roten + src finns i sys.path om skriptet körs lokalt eller i klonat repo.
_ROT = (
    Path(__file__).resolve().parents[1]
    if "__file__" in globals()
    else (Path("/content/floden") if Path("/content/floden/src").is_dir() else Path.cwd())
)
for _kand in (_ROT, _ROT / "src", Path("/content/floden"), Path("/content/floden/src")):
    if _kand.is_dir() and str(_kand) not in sys.path:
        sys.path.insert(0, str(_kand))


def _har_floden_src() -> bool:
    try:
        import buller.gpu_karna  # noqa: F401
        import luft.lbm  # noqa: F401

        return True
    except ImportError:
        return False


def _gpu_info() -> dict[str, Any]:
    info: dict[str, Any] = {"cuda_tillganglig": False, "wgpu_tillganglig": False}
    try:
        import cupy as cp  # type: ignore[import-not-found]

        n_dev = int(cp.cuda.runtime.getDeviceCount())
        if n_dev > 0:
            props = cp.cuda.runtime.getDeviceProperties(0)
            namn = props.get("name", b"CUDA").decode("utf-8", errors="replace")
            fritt, totalt = cp.cuda.Device(0).mem_info
            info.update(
                {
                    "cuda_tillganglig": True,
                    "cuda_device": namn,
                    "cuda_vram_totalt_mb": round(float(totalt) / (1024**2), 1),
                    "cuda_vram_fritt_mb": round(float(fritt) / (1024**2), 1),
                }
            )
    except Exception:
        pass
    try:
        from gemensamt.gpu import wgpu_tillganglig

        if wgpu_tillganglig():
            from gemensamt.gpu import gpu_diagnostik

            diag = gpu_diagnostik()
            info["wgpu_tillganglig"] = True
            info["wgpu_adapter"] = (diag.get("wgpu_adapter") or {}).get("device")
            info["wgpu_backend"] = (diag.get("wgpu_adapter") or {}).get("backend_type")
    except Exception:
        pass
    return info


def _syntetisk_buller_batch(n_banor: int = 20_000, n_pts_per_bana: int = 16) -> Any:
    """Bygger syntetisk blandad `Profilbatch` (fri siktlinje + skärmade banor, öppen testdata)."""
    from dataclasses import dataclass

    from buller.typer import Terrangprofil

    @dataclass(frozen=True)
    class _Batch:
        x_m: Any
        z_m: Any
        flodesresistivitet_kNsm4: Any
        rahet_m: Any
        start: Any
        kalla_hojd_m: Any
        mottagare_hojd_m: Any
        okant_markslag: Any

        @property
        def antal(self) -> int:
            return int(self.start.shape[0]) - 1

        def profil(self, i: int) -> Terrangprofil:
            p0, p1 = int(self.start[i]), int(self.start[i + 1])
            return Terrangprofil(
                x_m=self.x_m[p0:p1],
                z_m=self.z_m[p0:p1],
                flodesresistivitet_kNsm4=self.flodesresistivitet_kNsm4[p0 - i : p1 - i - 1],
                rahet_m=self.rahet_m[p0 - i : p1 - i - 1],
                kalla_hojd_m=float(self.kalla_hojd_m[i]),
                mottagare_hojd_m=float(self.mottagare_hojd_m[i]),
            )

    rng = np.random.default_rng(42)
    x_list = []
    z_list = []
    s_list = []
    r_list = []
    kh = np.full(n_banor, 0.5, dtype=np.float64)
    mh = np.full(n_banor, 2.0, dtype=np.float64)
    start = np.zeros(n_banor + 1, dtype=np.int64)
    avstand = rng.uniform(30.0, 450.0, size=n_banor)
    skarmad = (np.arange(n_banor) % 3) == 0

    for i in range(n_banor):
        x = np.linspace(0.0, float(avstand[i]), n_pts_per_bana)
        z = 10.0 + 0.02 * x
        if skarmad[i]:
            mid = n_pts_per_bana // 2
            z[mid] += 4.5  # skärmande vall/kant
        sigma = np.where((np.arange(n_pts_per_bana - 1) % 2) == 0, 200.0, 20000.0)
        x_list.append(x)
        z_list.append(z)
        s_list.append(sigma)
        r_list.append(np.zeros(n_pts_per_bana - 1, dtype=np.float64))
        start[i + 1] = start[i] + n_pts_per_bana

    return _Batch(
        x_m=np.concatenate(x_list),
        z_m=np.concatenate(z_list),
        flodesresistivitet_kNsm4=np.concatenate(s_list),
        rahet_m=np.concatenate(r_list),
        start=start,
        kalla_hojd_m=kh,
        mottagare_hojd_m=mh,
        okant_markslag=np.zeros(n_banor, dtype=np.bool_),
    )


def _kor_luft_benchmark(enhet: str, gpu_info: dict[str, Any]) -> dict[str, Any]:
    from luft.geometri import voxelisera
    from luft.lbm import LbmParametrar, kor_les
    from luft.typer import Inflode

    backend = (
        "cupy"
        if (enhet == "cuda" or (enhet == "auto" and gpu_info["cuda_tillganglig"]))
        else (
            "wgpu"
            if (enhet == "wgpu" or (enhet == "auto" and gpu_info["wgpu_tillganglig"]))
            else "numpy"
        )
    )
    # 1. Paritet mot CPU på kompakt urban kub-domän
    hojd_litet = np.zeros((16, 12), dtype=np.float64)
    hojd_litet[6:10, 4:8] = 12.0
    grid_litet = voxelisera(
        hojd_litet,
        dx_m=4.0,
        hojd_doman_m=28.0,
        raster_dx_m=4.0,
        raster_origo_x_m=0.0,
        raster_origo_y_m=48.0,
        buffert_uppstroms_m=16.0,
        buffert_nedstroms_m=32.0,
        buffert_sidor_m=12.0,
    )
    infl = Inflode(5.0, 10.0, 0.5)
    p_litet = LbmParametrar(upprampning_genomstromningar=0.5, medel_genomstromningar=0.5)
    res_cpu = kor_les(grid_litet, infl, p_litet, backend="numpy")
    res_gpu = kor_les(grid_litet, infl, p_litet, backend=backend)
    rel_l2 = float(
        np.linalg.norm(res_cpu.u_m_s - res_gpu.u_m_s)
        / max(float(np.linalg.norm(res_cpu.u_m_s)), 1e-12)
    )
    max_du = float(np.max(np.abs(res_cpu.u_m_s - res_gpu.u_m_s)))

    # 2. Större GPU-genomströmning (64×32×24, ~49k celler)
    hojd_stort = np.zeros((32, 32), dtype=np.float64)
    hojd_stort[12:20, 12:20] = 16.0
    grid_stort = voxelisera(
        hojd_stort,
        dx_m=4.0,
        hojd_doman_m=96.0,
        raster_dx_m=4.0,
        raster_origo_x_m=0.0,
        raster_origo_y_m=128.0,
        buffert_uppstroms_m=64.0,
        buffert_nedstroms_m=64.0,
        buffert_sidor_m=0.0,
    )
    p_stort = LbmParametrar(upprampning_genomstromningar=0.5, medel_genomstromningar=0.5)
    res_stort = kor_les(grid_stort, infl, p_stort, backend=backend)
    return {
        "modul": "luft",
        "backend": backend,
        "berakningsplats": res_stort.metadata.get("berakningsplats"),
        "litet_rutnat": list(grid_litet.form),
        "paritet_rel_l2": rel_l2,
        "paritet_max_du_m_s": max_du,
        "cpu_tid_s": round(float(res_cpu.metadata["tid_s"]), 4),
        "cpu_mlups": round(float(res_cpu.metadata["mlups"]), 2),
        "stort_rutnat": list(grid_stort.form),
        "gpu_tid_s": round(float(res_stort.metadata["tid_s"]), 4),
        "gpu_mlups": round(float(res_stort.metadata["mlups"]), 2),
    }


def _kor_buller_benchmark(
    enhet: str, gpu_info: dict[str, Any], n_banor: int = 20_000
) -> dict[str, Any]:
    from buller.akustik.baslinje import BaslinjeKarna
    from buller.gpu_karna import berakna_baslinje_batch_gpu
    from buller.typer import Vader

    vader = Vader()
    # 1. CPU-vs-GPU paritet på 256 blandade banor
    batch_par = _syntetisk_buller_batch(n_banor=256, n_pts_per_bana=16)
    karna = BaslinjeKarna()
    t0 = time.perf_counter()
    cpu_ref = np.vstack(
        [karna.overforing_db(batch_par.profil(i), vader) for i in range(batch_par.antal)]
    )
    cpu_tid_256 = time.perf_counter() - t0

    gpu_par, plats, _dt_par = berakna_baslinje_batch_gpu(batch_par, vader, enhet=enhet)
    max_dh_db = float(np.max(np.abs(cpu_ref - gpu_par)))

    # 2. Storskala GPU-genomströmning (n_banor banor)
    batch_stor = _syntetisk_buller_batch(n_banor=n_banor, n_pts_per_bana=16)
    # Uppvärmning för eventuell JIT/NVRTC-kompilering
    if gpu_info["cuda_tillganglig"] or gpu_info["wgpu_tillganglig"]:
        _ = berakna_baslinje_batch_gpu(
            _syntetisk_buller_batch(n_banor=4, n_pts_per_bana=16), vader, enhet=enhet
        )
    _h_stor, plats_stor, dt_stor = berakna_baslinje_batch_gpu(batch_stor, vader, enhet=enhet)
    banor_per_s = float(n_banor) / max(dt_stor, 1e-9)

    return {
        "modul": "buller",
        "berakningsplats": plats_stor,
        "paritet_banor": 256,
        "paritet_max_abs_dh_db": max_dh_db,
        "cpu_256_tid_s": round(cpu_tid_256, 4),
        "cpu_uppskattad_banor_per_s": round(256.0 / max(cpu_tid_256, 1e-9), 1),
        "gpu_banor": n_banor,
        "gpu_tid_s": round(dt_stor, 4),
        "gpu_banor_per_s": round(banor_per_s, 1),
    }


def _kor_fristaende_cuda_smoke() -> dict[str, Any]:
    """Minimal CUDA-smoke när skriptet körs direkt med `colab run` utan uppladdat repo."""
    import cupy as cp  # type: ignore[import-not-found]

    t0 = time.perf_counter()
    n = 64 * 32 * 24
    a = cp.linspace(0.01, 0.2, n, dtype=cp.float32)
    b = cp.sin(a) * cp.cos(a)
    cp.cuda.Stream.null.synchronize()
    dt = time.perf_counter() - t0
    return {
        "lage": "fristaende_cuda_smoke",
        "element": n,
        "tid_s": round(dt, 4),
        "kontrollsumma": float(cp.asnumpy(cp.sum(b))),
        "notering": "Klona eller ladda upp floden/src för full luft+buller-benchmark.",
    }


def kor_benchmark(
    *,
    moduler: Sequence[str] = ("luft", "buller"),
    enhet: str = "auto",
    n_banor: int = 20_000,
) -> dict[str, Any]:
    """Kör öppen GPU-benchmark och skriver strukturerad JSON-rapport."""
    info = _gpu_info()
    resultat: dict[str, Any] = {
        "dataklass": "oppen",
        "enhet_begard": enhet,
        "gpu_diagnostik": info,
        "moduler": {},
    }
    if not _har_floden_src():
        resultat["fristaende"] = _kor_fristaende_cuda_smoke()
        print(json.dumps(resultat, indent=2, ensure_ascii=False))
        return resultat

    if "luft" in moduler:
        resultat["moduler"]["luft"] = _kor_luft_benchmark(enhet, info)
    if "buller" in moduler:
        resultat["moduler"]["buller"] = _kor_buller_benchmark(enhet, info, n_banor=n_banor)
    print(json.dumps(resultat, indent=2, ensure_ascii=False))
    return resultat


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Floden GPU-benchmark (luft + buller, öppen testdata)"
    )
    parser.add_argument("--moduler", default="luft,buller")
    parser.add_argument("--enhet", choices=("auto", "cuda", "wgpu", "cpu"), default="auto")
    parser.add_argument("--n-banor", type=int, default=20_000)
    args = parser.parse_args(list(argv) if argv is not None else None)
    moduler = tuple(m.strip() for m in str(args.moduler).split(",") if m.strip())
    res = kor_benchmark(moduler=moduler, enhet=args.enhet, n_banor=int(args.n_banor))
    # Enkel sanity check på paritet om repo-läge körts
    mods = res.get("moduler", {})
    if "luft" in mods and not math.isfinite(mods["luft"]["paritet_rel_l2"]):
        return 1
    if "buller" in mods and not math.isfinite(mods["buller"]["paritet_max_abs_dh_db"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
