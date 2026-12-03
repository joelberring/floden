"""Tester för `buller.gpu_karna` (`wgpu` Metal / `cupy` CUDA) och `BullerNord2000` `enhet`-val."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from buller.akustik.baslinje import BaslinjeKarna
from buller.gpu_karna import berakna_baslinje_batch_gpu, valj_buller_enhet
from buller.losare_k21 import BullerK21Fel, BullerNord2000
from buller.scen.profil import Profilbatch
from buller.typer import BullerFel, Terrangprofil, Vader
from dagsljus.exempelkvarter import bygg_rutnat, rektangel
from gemensamt.gpu import wgpu_tillganglig
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict


def _exempel_batch() -> tuple[list[Terrangprofil], Profilbatch]:
    profs = [
        Terrangprofil(
            np.linspace(0.0, 100.0, 11),
            np.zeros(11),
            np.full(10, 200.0),
            np.zeros(10),
            0.5,
            2.0,
        ),
        Terrangprofil(
            np.linspace(0.0, 400.0, 21),
            np.zeros(21),
            np.full(20, 20000.0),
            np.zeros(20),
            0.05,
            1.5,
        ),
        Terrangprofil(
            np.linspace(0.0, 150.0, 16),
            120.0 + 0.04 * np.linspace(0.0, 150.0, 16),
            np.array([20000.0] * 5 + [200.0] * 10),
            np.zeros(15),
            0.5,
            4.0,
        ),
        Terrangprofil(
            np.array([0.0, 20.0, 20.5, 21.0, 80.0]),
            np.array([10.0, 10.0, 15.0, 10.0, 10.0]),
            np.full(4, 200.0),
            np.zeros(4),
            0.5,
            2.0,
        ),
    ]
    start = np.zeros(len(profs) + 1, dtype=np.int64)
    start[1:] = np.cumsum([p.x_m.shape[0] for p in profs])
    batch = Profilbatch(
        x_m=np.concatenate([p.x_m for p in profs]),
        z_m=np.concatenate([p.z_m for p in profs]),
        flodesresistivitet_kNsm4=np.concatenate([p.flodesresistivitet_kNsm4 for p in profs]),
        rahet_m=np.concatenate([p.rahet_m for p in profs]),
        start=start,
        kalla_hojd_m=np.array([p.kalla_hojd_m for p in profs]),
        mottagare_hojd_m=np.array([p.mottagare_hojd_m for p in profs]),
        okant_markslag=np.zeros(len(profs), dtype=np.bool_),
    )
    return profs, batch


def test_valj_buller_enhet_faller_aldrig_tyst_tillbaka(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("buller.gpu_karna.cuda_tillganglig", lambda: False)
    monkeypatch.setattr("buller.gpu_karna.wgpu_tillganglig", lambda *, tillat_mjukvara=False: False)
    assert valj_buller_enhet("auto") == "cpu"
    assert valj_buller_enhet("cpu") == "cpu"
    with pytest.raises(BullerFel, match="CUDA-GPU"):
        valj_buller_enhet("cuda")
    with pytest.raises(BullerFel, match="wgpu-GPU"):
        valj_buller_enhet("wgpu")


def test_baslinje_gpu_cpu_paritet_och_wgpu_metal() -> None:
    profs, batch = _exempel_batch()
    vader = Vader()
    karna = BaslinjeKarna()
    cpu_ref = np.vstack([karna.overforing_db(p, vader) for p in profs])

    cpu_batch, plats_cpu, _ = berakna_baslinje_batch_gpu(batch, vader, enhet="cpu")
    assert plats_cpu == "cpu_f64"
    np.testing.assert_allclose(cpu_batch, cpu_ref, atol=1e-12)

    if not wgpu_tillganglig():
        pytest.skip("wgpu-hårdvara saknas")
    gpu_batch, plats_gpu, dt_gpu = berakna_baslinje_batch_gpu(batch, vader, enhet="wgpu")
    assert plats_gpu.startswith("wgpu_")
    assert dt_gpu > 0.0
    max_diff = float(np.max(np.abs(cpu_ref - gpu_batch)))
    assert max_diff < 0.05


def test_buller_k21_avvisar_gpu_for_nord2000_men_stoder_baslinje_wgpu(tmp_path: Path) -> None:
    losare = BullerNord2000()
    vag = [
        {
            "id": "v1",
            "koordinater": [[150005.0, 6576040.0], [150075.0, 6576040.0]],
            "adt_fordon_dygn": 5000.0,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    with pytest.raises(BullerK21Fel, match="baslinje"):
        losare.validera_parametrar({"vagsegment": vag, "karna": "nord2000", "enhet": "wgpu"})
    with pytest.raises(BullerK21Fel, match="baslinje"):
        losare.validera_parametrar({"vagsegment": vag, "karna": "nord2000", "enhet": "cuda"})

    if not wgpu_tillganglig():
        pytest.skip("wgpu-hårdvara saknas")

    kand = [rektangel(150020.0, 150040.0, 6576015.0, 6576030.0, 10.0, "a")]
    bas = bygg_rutnat(
        tmp_path / "bas", kand, e_min_m=150000.0, n_min_m=6576000.0, antal=1, rutstorlek_m=80.0
    )

    par_bas = {
        "vagsegment": vag,
        "karna": "baslinje",
        "raster_cell_m": 20.0,
        "reflexordning": 0,
    }
    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "buller-gpu-test",
            "scenarier": {"fore": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "b_cpu",
                    "losare": "buller.nord2000",
                    "parametrar": {**par_bas, "enhet": "cpu"},
                },
                {
                    "id": "b_gpu",
                    "losare": "buller.nord2000",
                    "parametrar": {**par_bas, "enhet": "wgpu"},
                },
            ],
        },
        Path(__file__).resolve().parents[2],
    )
    import json

    kor_utredning(fraga, ResultatCache(tmp_path / "cache"), tmp_path / "ut")
    sam = json.loads((tmp_path / "ut" / "sammanstallning.json").read_text(encoding="utf-8"))
    jobb = {j["analys"]: j for j in sam["jobb"]}
    matv_cpu = jobb["b_cpu"]["matvarden"]
    matv_gpu = jobb["b_gpu"]["matvarden"]
    assert matv_cpu["berakningsplats"] == "cpu_f64"
    assert str(matv_gpu["berakningsplats"]).startswith("wgpu_")
    assert matv_gpu["nord2000_konform"] is False
    assert abs(float(matv_cpu["laeq_max_dba"]) - float(matv_gpu["laeq_max_dba"])) < 0.05


def test_baslinje_gpu_avvisar_icke_andlig_och_ogiltig_batch_som_cpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gap 3: `wgpu` och `cuda` avvisar icke-ändliga/ogiltiga batcher med `BullerFel` som CPU."""
    vader = Vader()

    def _batch(
        *,
        x_m: list[float] | None = None,
        z_m: list[float] | None = None,
        sigma: list[float] | None = None,
        kh: float = 0.5,
        mh: float = 2.0,
    ) -> Profilbatch:
        xv = np.array(x_m if x_m is not None else [0.0, 50.0], dtype=np.float64)
        zv = np.array(z_m if z_m is not None else [0.0, 0.0], dtype=np.float64)
        sv = np.array(sigma if sigma is not None else [200.0] * (len(xv) - 1), dtype=np.float64)
        rv = np.zeros(len(xv) - 1, dtype=np.float64)
        return Profilbatch(
            x_m=xv,
            z_m=zv,
            flodesresistivitet_kNsm4=sv,
            rahet_m=rv,
            start=np.array([0, len(xv)], dtype=np.int64),
            kalla_hojd_m=np.array([kh], dtype=np.float64),
            mottagare_hojd_m=np.array([mh], dtype=np.float64),
            okant_markslag=np.array([False], dtype=np.bool_),
        )

    ogiltiga = [
        _batch(z_m=[0.0, float("nan")]),
        _batch(z_m=[0.0, float("inf")]),
        _batch(x_m=[0.0, float("nan")]),
        _batch(x_m=[1.0, 50.0]),
        _batch(x_m=[0.0, 20.0, 10.0]),
        _batch(kh=float("nan")),
        _batch(mh=-0.5),
        _batch(sigma=[float("nan")]),
        _batch(sigma=[0.0]),
    ]

    for bad in ogiltiga:
        with pytest.raises(BullerFel):
            berakna_baslinje_batch_gpu(bad, vader, enhet="cpu")
        if wgpu_tillganglig():
            with pytest.raises(BullerFel):
                berakna_baslinje_batch_gpu(bad, vader, enhet="wgpu")

    # Kontrollera även att CUDA-valet kör _validera_batch innan kernelanrop (även utan NVIDIA-GPU).
    monkeypatch.setattr("buller.gpu_karna.cuda_tillganglig", lambda: True)
    monkeypatch.setattr(
        "buller.gpu_karna._berakna_cuda",
        lambda *_args, **_kwargs: (
            pytest.fail("_berakna_cuda ska inte nås för ogiltig batch")  # type: ignore[return-value]
        ),
    )
    for bad in ogiltiga:
        with pytest.raises(BullerFel):
            berakna_baslinje_batch_gpu(bad, vader, enhet="cuda")

    # Akustiskt hård mark (+inf) är giltig på både CPU och wgpu.
    hard_batch = _batch(sigma=[np.inf])
    ut_cpu, _, _ = berakna_baslinje_batch_gpu(hard_batch, vader, enhet="cpu")
    assert np.all(np.isfinite(ut_cpu))
    if wgpu_tillganglig():
        ut_gpu, _, _ = berakna_baslinje_batch_gpu(hard_batch, vader, enhet="wgpu")
        assert np.all(np.isfinite(ut_gpu))
