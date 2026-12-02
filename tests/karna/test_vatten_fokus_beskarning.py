"""Regressionstester för fokusbeskärning av flerrutors vattenberäkningar samt auto subgrid_faktor=2.

Verifierar:
1. `vatten.dynamik` över flera K1-rutor beskär mosaiken till `fokus` med bibehållen massbalans
   och georeferens, vilket kraftigt minskar RAM- och tidsåtgång vid projekt nära rutgränser.
2. `vatten.2d` beskär till `fokus` (1 eller flera rutor) med bibehållen massbalans.
3. Skilda `fokus`-rutor över samma K1-rutor ger skilda cachenycklar i `korplan.planera`.
4. `forhandsgranska` redovisar beskuret cellantal för `vatten.2d`, `vatten.dynamik` och
   flerrutors `vatten.statisk_fyllning`.
5. `kartverktyg._berakna_2d_celler` och auto-`subgrid_faktor=2` (över 120 000 råa 2D-celler).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from karna import inbyggda as inb
from karna.korplan import forhandsgranska, kor_utredning, planera
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from testsvit.k1_io import las_geotiff, skriv_geotiff
from webb.kartverktyg import (
    _AUTO_2D_SUBGRID3_TROSKEL_CELLER,
    _AUTO_2D_SUBGRID_TROSKEL_CELLER,
    KartverktygTjanst,
    Mall,
    _auto_2d_subgrid_faktor,
    _berakna_2d_celler,
)


def _skapa_2x2_rutor(rot: Path, *, ruta_n: int = 20, dx: float = 1.0) -> Path:
    """Bygger ett 2×2-rutnät (4 K1-rutor à 20×20 m) med en skål över mittgränsen."""
    bas = rot / "bas_2x2"
    bas.mkdir(parents=True, exist_ok=True)
    sida_m = ruta_n * dx
    x_orig, y_orig = 100_000.0, 6_400_000.0
    cx, cy = x_orig + sida_m, y_orig + sida_m

    for ix in range(2):
        for iy in range(2):
            x0 = x_orig + ix * sida_m
            y0 = y_orig + iy * sida_m
            y_max = y0 + sida_m
            rid = f"mm_{int(x0)}_{int(y0)}"
            rm = bas / rid
            rm.mkdir(parents=True)
            xs = x0 + (np.arange(ruta_n, dtype=np.float32) + 0.5) * dx
            ys = y_max - (np.arange(ruta_n, dtype=np.float32) + 0.5) * dx
            xx, yy = np.meshgrid(xs, ys)
            z = (10.0 + 0.05 * np.hypot(xx - cx, yy - cy)).astype(np.float32)
            skriv_geotiff(rm / "mark.tif", z, x_min=x0, y_max=y_max, pixelstorlek=dx)
            skriv_geotiff(
                rm / "osakerhet.tif",
                np.full((ruta_n, ruta_n), 0.02, dtype=np.float32),
                x_min=x0,
                y_max=y_max,
                pixelstorlek=dx,
            )
            skriv_geotiff(
                rm / "markslag.tif",
                np.full((ruta_n, ruta_n), 1, dtype=np.uint8),
                x_min=x0,
                y_max=y_max,
                pixelstorlek=dx,
            )
            (rm / "recept.json").write_text(
                json.dumps({"ruta_id": rid, "overlapp_m": 0.0}) + "\n", encoding="utf-8"
            )
    return bas


def test_flerrutors_dynamik_och_2d_beskars_till_fokus(tmp_path: Path) -> None:
    """Både `vatten.dynamik` och `vatten.2d` över 4 rutor beskärs exakt till `fokus`."""
    inb.rensa_sankgraf_cache()
    bas = _skapa_2x2_rutor(tmp_path, ruta_n=20, dx=1.0)  # 40×40 m = 1 600 celler totalt
    cache = ResultatCache(tmp_path / "cache")

    # Fokus 16×14 m tvärs över mitten av alla 4 rutor -> 224 celler i stället för 1 600 (7× mindre!)
    fokus = [100_012.0, 6_400_013.0, 100_028.0, 6_400_027.0]

    fraga_dyn = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "dyn-fokus",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "skyfall_dyn",
                    "losare": "vatten.dynamik",
                    "fokus": fokus,
                    "parametrar": {
                        "regn_tid_s": [0.0, 600.0],
                        "regn_mm_h": [50.0, 50.0],
                        "takvatten": False,
                    },
                }
            ],
        },
        tmp_path,
    )
    plan_dyn = planera(fraga_dyn, cache)
    assert len(plan_dyn.jobb[0].rutor) == 4
    gransk_dyn = forhandsgranska(plan_dyn)
    assert gransk_dyn.jobb[0].uppskattat_celler == 14 * 16

    res_dyn = kor_utredning(fraga_dyn, cache, tmp_path / "ut_dyn")
    djup_dyn, geo_dyn = las_geotiff(tmp_path / "ut_dyn" / "skyfall_dyn" / "bas" / "max_djup.tif")
    assert (geo_dyn.hojd, geo_dyn.bredd) == (14, 16)
    assert djup_dyn.shape == (14, 16)
    assert geo_dyn.x_min == 100_012.0
    assert geo_dyn.y_max == 6_400_027.0
    assert res_dyn.sammanstallning["jobb"][0]["matvarden"]["volymfel_rel"] < 1e-6

    fraga_2d = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "tvad-fokus",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "skyfall_2d",
                    "losare": "vatten.2d",
                    "fokus": fokus,
                    "parametrar": {
                        "regn_mm": 30.0,
                        "varaktighet_min": 10.0,
                        "slut_tid_s": 600.0,
                        "takvatten": False,
                        "subgrid_faktor": 2,
                        "anvand_rust": False,
                    },
                }
            ],
        },
        tmp_path,
    )
    plan_2d = planera(fraga_2d, cache)
    gransk_2d = forhandsgranska(plan_2d)
    assert gransk_2d.jobb[0].uppskattat_celler == (14 * 16) // 4

    res_2d = kor_utredning(fraga_2d, cache, tmp_path / "ut_2d")
    djup_2d, geo_2d = las_geotiff(tmp_path / "ut_2d" / "skyfall_2d" / "bas" / "max_djup.tif")
    assert (geo_2d.hojd, geo_2d.bredd) == (14, 16)
    assert djup_2d.shape == (14, 16)
    assert geo_2d.x_min == 100_012.0
    assert geo_2d.y_max == 6_400_027.0
    assert res_2d.sammanstallning["jobb"][0]["matvarden"]["volymfel_rel"] < 1e-3


def test_olika_fokus_over_samma_rutor_ger_skilda_cachenycklar(tmp_path: Path) -> None:
    """Två olika `fokus`-rutor över samma 4 K1-rutor måste aldrig dela cachenyckel."""
    bas = _skapa_2x2_rutor(tmp_path, ruta_n=20, dx=1.0)
    cache = ResultatCache(tmp_path / "cache")

    fokus_a = [100_012.0, 6_400_013.0, 100_028.0, 6_400_027.0]
    fokus_b = [100_010.0, 6_400_010.0, 100_030.0, 6_400_030.0]

    for losare, param in (
        ("vatten.statisk_fyllning", {"regn_mm": 40.0, "takvatten": False}),
        (
            "vatten.dynamik",
            {"regn_tid_s": [0.0, 300.0], "regn_mm_h": [40.0, 40.0], "takvatten": False},
        ),
        ("vatten.2d", {"regn_mm": 40.0, "varaktighet_min": 20.0, "takvatten": False}),
    ):
        plan_a = planera(
            fraga_fran_dict(
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": "fa",
                    "scenarier": {"bas": {"bas": str(bas)}},
                    "analyser": [
                        {"id": "s", "losare": losare, "fokus": fokus_a, "parametrar": param}
                    ],
                },
                tmp_path,
            ),
            cache,
        )
        plan_b = planera(
            fraga_fran_dict(
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": "fb",
                    "scenarier": {"bas": {"bas": str(bas)}},
                    "analyser": [
                        {"id": "s", "losare": losare, "fokus": fokus_b, "parametrar": param}
                    ],
                },
                tmp_path,
            ),
            cache,
        )
        assert plan_a.jobb[0].nyckel != plan_b.jobb[0].nyckel
        assert plan_a.jobb[0].nyckel_objekt["fokus"] == fokus_a
        assert plan_b.jobb[0].nyckel_objekt["fokus"] == fokus_b


def test_kartverktyg_2d_fokus_och_auto_subgrid(tmp_path: Path) -> None:
    """`_berakna_2d_celler` och `_k20` sätter auto `subgrid_faktor=2` över 120 000 celler."""
    # En 500×500 m K1-ruta (250 000 råa celler @ 1 m) – bara rasterhuvudet läses
    bas = tmp_path / "bas_500"
    rm = bas / "mm_0_0"
    rm.mkdir(parents=True)
    z = np.zeros((500, 500), dtype=np.float32)
    skriv_geotiff(rm / "mark.tif", z, x_min=0.0, y_max=500.0, pixelstorlek=1.0)
    skriv_geotiff(rm / "osakerhet.tif", z, x_min=0.0, y_max=500.0, pixelstorlek=1.0)
    skriv_geotiff(
        rm / "markslag.tif",
        np.ones((500, 500), dtype=np.uint8),
        x_min=0.0,
        y_max=500.0,
        pixelstorlek=1.0,
    )
    (rm / "recept.json").write_text(
        json.dumps({"ruta_id": "mm_0_0", "overlapp_m": 0.0}) + "\n", encoding="utf-8"
    )

    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "skyfall-mall",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "skyfall",
                    "losare": "vatten.statisk_fyllning",
                    "parametrar": {"regn_mm": 60.0, "takvatten": False},
                }
            ],
        },
        tmp_path,
    )
    rutor = planera(fraga, ResultatCache(tmp_path / "cache_500")).jobb[0].rutor
    mall = Mall("skyfall-mall", "skyfall", fraga, bas, rutor, "bas")

    # Hela rutan = 250 000 råa celler; med subgrid_faktor=2 -> 62 500 celler
    assert _berakna_2d_celler(mall) == 250_000
    assert _berakna_2d_celler(mall, subgrid_faktor=2) == 62_500
    # Med litet fokus (200×200 m = 40 000 <= 120 000) -> 40 000 celler
    litet_fokus = [100.0, 100.0, 300.0, 300.0]
    assert _berakna_2d_celler(mall, fokus=litet_fokus) == 40_000
    # Med stort fokus (400×400 m = 160 000 > 120 000) -> 40 000 celler vid subgrid_faktor=2
    stort_fokus = [50.0, 50.0, 450.0, 450.0]
    assert _berakna_2d_celler(mall, fokus=stort_fokus, subgrid_faktor=1) == 160_000
    assert _berakna_2d_celler(mall, fokus=stort_fokus, subgrid_faktor=2) == 40_000
    assert _AUTO_2D_SUBGRID_TROSKEL_CELLER == 120_000
    assert _AUTO_2D_SUBGRID3_TROSKEL_CELLER == 250_000
    assert _auto_2d_subgrid_faktor(120_000) is None
    assert _auto_2d_subgrid_faktor(160_000) == 2
    assert _auto_2d_subgrid_faktor(360_000) == 3

    tjanst = KartverktygTjanst.__new__(KartverktygTjanst)
    tjanst.max_2d_celler = 100_000  # < 160 000 (rått), men >= 40 000 (med auto subgrid_faktor=2)!
    tjanst._rel = lambda _a, b: str(b)  # type: ignore[method-assign]

    k9 = tmp_path / "k9.json"
    k20_stor: dict[str, Any] = tjanst._k20(
        mall,
        tmp_path / "k20.json",
        k9,
        "f-stor",
        "Test",
        ["skyfall"],
        skyfall_metod="2d",
        vatten_fokus=stort_fokus,
    )
    par_stor = k20_stor["analyser"][0]["parametrar"]
    assert par_stor["subgrid_faktor"] == 2
    assert k20_stor["analyser"][0]["fokus"] == stort_fokus

    k20_liten: dict[str, Any] = tjanst._k20(
        mall,
        tmp_path / "k20_liten.json",
        k9,
        "f-liten",
        "Test",
        ["skyfall"],
        skyfall_metod="2d",
        vatten_fokus=litet_fokus,
    )
    assert "subgrid_faktor" not in k20_liten["analyser"][0]["parametrar"]
