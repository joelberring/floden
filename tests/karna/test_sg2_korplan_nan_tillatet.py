# ruff: noqa: E501
"""P0-7: A9-förhandsgranskning och FragaTjanst tillåter partiell NaN (< 50 %) med varning
och hårdblockerar först vid >= 50 % NaN eller 100 % NaN (Joels krav #3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from dagsljus.exempelkvarter import bygg_ruta, rektangel
from karna.korplan import MAX_TILLATEN_KARNA_NAN_ANDEL, forhandsgranska, planera
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from testsvit.k1_io import las_geotiff, skriv_geotiff
from webb.fragor import FragaTjanst

REPO = Path(__file__).resolve().parents[2]

ALLA_FEM_ANALYSER: tuple[dict[str, Any], ...] = (
    {
        "id": "sol",
        "losare": "dagsljus.soltimmar_mark",
        "parametrar": {
            "cellstorlek_m": 1.0,
            "azimutriktningar": 8,
            "datum": ["2026-06-21"],
            "steg_min": 60,
        },
    },
    {
        "id": "svf",
        "losare": "dagsljus.svf_mark",
        "parametrar": {"cellstorlek_m": 1.0, "azimutriktningar": 8},
    },
    {
        "id": "vsc",
        "losare": "dagsljus.vsc_fasad",
        "parametrar": {"cellstorlek_m": 1.0, "azimutriktningar": 8},
    },
    {
        "id": "skyfall_stat",
        "losare": "vatten.statisk_fyllning",
        "parametrar": {"regn_mm": 40.0, "takvatten": False},
    },
    {
        "id": "skyfall_2d",
        "losare": "vatten.2d",
        "parametrar": {"regn_mm": 40.0, "varaktighet_min": 10.0, "takvatten": False},
    },
)


def _bygg_ruta_med_nan_andel(
    bas: Path,
    nan_andel: float,
    *,
    over_troskel: bool = False,
) -> Path:
    """Skapar en 20×20 m (400 celler) K1 v2-ruta med exakt angiven andel NaN i terräng och mark."""
    hus = [rektangel(150008.0, 150012.0, 6576008.0, 6576012.0, 6.0, "h1")]
    rm = bygg_ruta(bas, 150000.0, 6576000.0, 20.0, hus)
    for filnamn in ("terrang.tif", "mark.tif"):
        arr, geo = las_geotiff(rm / filnamn)
        arr = np.asarray(arr, dtype=np.float32).copy()
        n_tot = arr.size
        n_nan = int(round(n_tot * nan_andel))
        if n_nan > 0:
            platt = arr.reshape(-1)
            platt[:n_nan] = np.nan
            arr = platt.reshape(arr.shape)
        skriv_geotiff(
            rm / filnamn,
            arr,
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
        )
    if over_troskel:
        recept_fil = rm / "recept.json"
        recept = json.loads(recept_fil.read_text(encoding="utf-8")) if recept_fil.is_file() else {}
        recept["luckor"] = {
            "over_troskel": True,
            "andel": nan_andel,
            "antal": int(round(400 * nan_andel)),
        }
        recept_fil.write_text(json.dumps(recept), encoding="utf-8")
    return bas


@pytest.mark.parametrize("nan_andel", [0.025, 0.10])
def test_a9_tillater_partiell_nan_med_varning_for_alla_fem_losare(
    tmp_path: Path, nan_andel: float
) -> None:
    """2,5 % och 10 % NaN ska ge godkand=True + tydlig osaker_data-varning för alla 5 lösare."""
    assert MAX_TILLATEN_KARNA_NAN_ANDEL == 0.50
    bas = _bygg_ruta_med_nan_andel(tmp_path / f"bas_{int(nan_andel * 1000)}", nan_andel)
    cache = ResultatCache(tmp_path / "cache")

    for analys in ALLA_FEM_ANALYSER:
        fraga = fraga_fran_dict(
            {
                "kontrakt": "K20/v1",
                "fraga_id": f"sg2-ok-{analys['id']}",
                "scenarier": {"s": {"bas": str(bas)}},
                "analyser": [analys],
            },
            REPO,
        )
        res = forhandsgranska(planera(fraga, cache))
        assert res.godkand is True, f"{analys['losare']} stoppades felaktigt: {res.hinder}"
        assert res.hinder == ()
        assert res.varningar, f"{analys['losare']} saknar varning om osaker_data"
        assert any("osaker_data" in v or "höjddata" in v for v in res.varningar)
        assert res.jobb[0].nan_celler == int(round(400 * nan_andel))
        assert res.jobb[0].varningar
        d = res.till_dict()
        assert d["godkand"] is True
        assert d["varningar"]


@pytest.mark.parametrize("nan_andel", [0.55, 1.0])
def test_a9_blockerar_katastrofal_nan_for_alla_fem_losare(
    tmp_path: Path, nan_andel: float
) -> None:
    """55 % och 100 % NaN ska fortsatt hårdblockeras (godkand=False) för alla 5 lösare."""
    bas = _bygg_ruta_med_nan_andel(tmp_path / f"bas_{int(nan_andel * 1000)}", nan_andel)
    cache = ResultatCache(tmp_path / "cache")

    for analys in ALLA_FEM_ANALYSER:
        fraga = fraga_fran_dict(
            {
                "kontrakt": "K20/v1",
                "fraga_id": f"sg2-stopp-{analys['id']}",
                "scenarier": {"s": {"bas": str(bas)}},
                "analyser": [analys],
            },
            REPO,
        )
        res = forhandsgranska(planera(fraga, cache))
        assert res.godkand is False, f"{analys['losare']} borde blockeras vid {nan_andel:.0%} NaN"
        assert res.hinder
        assert any("NaN" in h for h in res.hinder)


def test_over_troskel_25_pct_tillats_med_varning_men_55_pct_blockeras(tmp_path: Path) -> None:
    """mappa.py sätter over_troskel vid 20 %, men A9 hårdblockerar först vid >= 50 % NaN."""
    cache = ResultatCache(tmp_path / "cache")

    bas_25 = _bygg_ruta_med_nan_andel(tmp_path / "bas_25", 0.25, over_troskel=True)
    f_25 = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "over-25",
            "scenarier": {"s": {"bas": str(bas_25)}},
            "analyser": [ALLA_FEM_ANALYSER[3]],
        },
        REPO,
    )
    res_25 = forhandsgranska(planera(f_25, cache))
    assert res_25.godkand is True
    assert res_25.hinder == ()
    assert res_25.varningar

    bas_55 = _bygg_ruta_med_nan_andel(tmp_path / "bas_55", 0.55, over_troskel=True)
    f_55 = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "over-55",
            "scenarier": {"s": {"bas": str(bas_55)}},
            "analyser": [ALLA_FEM_ANALYSER[3]],
        },
        REPO,
    )
    res_55 = forhandsgranska(planera(f_55, cache))
    assert res_55.godkand is False
    assert res_55.hinder


def test_fragatjanst_forhandsgranska_standard_och_steg2_med_partiell_och_katastrofal_nan(
    tmp_path: Path,
) -> None:
    """Standardläge (POST /api/fragor/<ref>/kor & MCP) och Steg 2 delar samma A9-policy."""
    bas_10 = _bygg_ruta_med_nan_andel(tmp_path / "bas_10", 0.10)
    bas_55 = _bygg_ruta_med_nan_andel(tmp_path / "bas_55", 0.55)
    fm = tmp_path / "fragor"
    fm.mkdir()

    (fm / "ok_alla5.json").write_text(
        json.dumps(
            {
                "kontrakt": "K20/v1",
                "fraga_id": "ok-alla5",
                "scenarier": {"s": {"bas": str(bas_10)}},
                "analyser": list(ALLA_FEM_ANALYSER),
            }
        ),
        encoding="utf-8",
    )
    (fm / "stopp_55.json").write_text(
        json.dumps(
            {
                "kontrakt": "K20/v1",
                "fraga_id": "stopp-55",
                "scenarier": {"s": {"bas": str(bas_55)}},
                "analyser": [ALLA_FEM_ANALYSER[1], ALLA_FEM_ANALYSER[4]],
            }
        ),
        encoding="utf-8",
    )

    tj = FragaTjanst(
        rot=tmp_path,
        fragemappar=[fm],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        exekutor="trad",
    )
    try:
        for tillat_2d in (False, True):
            svar_ok = tj.forhandsgranska_fraga(
                "ok_alla5", tillat_isolerad_2d_nan=tillat_2d
            )
            assert svar_ok.godkand is True, svar_ok
            assert svar_ok.hinder == ()
            assert svar_ok.varningar

            svar_stopp = tj.forhandsgranska_fraga(
                "stopp_55", tillat_isolerad_2d_nan=tillat_2d
            )
            assert svar_stopp.godkand is False
            assert svar_stopp.hinder
    finally:
        tj.stang()
