"""Tester för `tools/validera_utci_solweig.py` (Bröde UTCI, 6-riktnings T_mrt och SOLWEIG)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from numpy.typing import NDArray
from rasterio.transform import from_origin
from tools.validera_utci_solweig import (
    BRODE_UTCI_REFERENSPUNKTER,
    formatera_utci_solweig_rapport_md,
    jamfor_raster_par,
    kor_utci_solweig_validering,
    main,
    validera_brode_utci_punkter,
    validera_tmrt_solweig_referensfall,
)

from benchmark.format import FORMAT, kontrollera


def _skriv_tif(fil: Path, arr: NDArray[Any], *, nodata: float | None = -9999.0) -> Path:
    transform = from_origin(100_000.0, 6_500_000.0, 2.0, 2.0)
    with rasterio.open(
        fil,
        "w",
        driver="GTiff",
        height=arr.shape[0],
        width=arr.shape[1],
        count=1,
        dtype="float32",
        crs="EPSG:3011",
        transform=transform,
        nodata=nodata,
    ) as dst:
        dst.write(arr.astype(np.float32), 1)
    return fil


def test_brode_utci_referenspunkter_exakt_overensstammelse() -> None:
    res = validera_brode_utci_punkter()
    assert res["antal_punkter"] == len(BRODE_UTCI_REFERENSPUNKTER) == 15
    assert res["antal_klass_match"] == 15
    assert res["alla_inom_tolerans"] is True
    assert res["max_abs_fel_c"] < 1e-5
    # Fiala-identiteten dokumenteras separat på referenspunkten 20 °C
    ref_20 = res["punkter"][0]
    assert ref_20["punkt_id"] == "brode_ref_20c"
    assert ref_20["fiala_identitet_c"] == 20.0
    assert ref_20["residual_mot_fiala_c"] == pytest.approx(-0.1523505461, abs=1e-6)


def test_tmrt_solweig_referensfall_och_fysikinvarianter() -> None:
    res = validera_tmrt_solweig_referensfall()
    assert res["alla_inom_tolerans"] is True
    assert res["max_abs_fel_c"] < 1e-11
    assert len(res["fall"]) == 5
    inv = res["fysik_invarianter"]
    assert inv["natt_avkylning_tmrt_under_t_luft"] is True
    assert inv["gaturum_skugga_svalare_an_solbelyst_torg"] is True
    assert inv["lovtrad_svalare_an_solbelyst_torg"] is True
    assert inv["delta_tmrt_trad_mot_torg_c"] < -15.0
    assert res["syntetiskt_kvarter_2d"]["nan_bevarad_exakt"] is True
    assert res["syntetiskt_kvarter_2d"]["deterministisk_sha256"] is True


def test_k37_dokument_utan_externt_solweig_raster_markerar_false() -> None:
    dok = kor_utci_solweig_validering(omrade="test_utan_solweig")
    kontrollera(dok)
    assert dok["format"] == FORMAT
    assert dok["installning"]["jamford_mot_solweig"] is False
    assert dok["installning"]["metodstatus"] == "skiss"

    fall = dok["delar"]["mikroklimat"]["fall"]
    assert len(fall) == 3
    assert fall[2]["status"] == "hoppas_over"
    assert fall[2]["detaljer"]["jamford_mot_solweig"] is False

    md = formatera_utci_solweig_rapport_md(dok)
    assert "Författare:" in md
    assert "Granskare:" in md
    assert "Stickprov (människa):" in md
    assert "jamford_mot_solweig = false" in md
    assert "100 %" not in md


def test_extern_solweig_geotiff_jamforelse_direkt_och_via_svf(tmp_path: Path) -> None:
    # 1. Direkt jämförelse mellan två GeoTIFF-par med känd bias (+1.5 °C på T_mrt, -0.5 °C på UTCI)
    floden_tmrt = np.array([[50.0, 52.0], [30.0, -9999.0]], dtype=np.float32)
    ref_tmrt = np.array([[48.5, 50.5], [28.5, -9999.0]], dtype=np.float32)
    floden_utci = np.array([[34.0, 35.0], [27.0, -9999.0]], dtype=np.float32)
    ref_utci = np.array([[34.5, 35.5], [27.5, -9999.0]], dtype=np.float32)

    f_t = _skriv_tif(tmp_path / "floden_tmrt.tif", floden_tmrt)
    r_t = _skriv_tif(tmp_path / "ref_tmrt.tif", ref_tmrt)
    f_u = _skriv_tif(tmp_path / "floden_utci.tif", floden_utci)
    r_u = _skriv_tif(tmp_path / "ref_utci.tif", ref_utci)

    ut_json = tmp_path / "ut.json"
    ut_md = tmp_path / "ut.md"
    kod = main(
        [
            "--omrade",
            "haga_solweig",
            "--floden-tmrt-tif",
            str(f_t),
            "--ref-tmrt-tif",
            str(r_t),
            "--floden-utci-tif",
            str(f_u),
            "--ref-utci-tif",
            str(r_u),
            "--ut-json",
            str(ut_json),
            "--ut-md",
            str(ut_md),
        ]
    )
    assert kod == 0
    dok = json.loads(ut_json.read_text(encoding="utf-8"))
    kontrollera(dok)
    assert dok["installning"]["jamford_mot_solweig"] is True

    ext = dok["delar"]["mikroklimat"]["fall"][2]["detaljer"]["extern_solweig"]
    assert ext["jamford_mot_solweig"] is True
    assert ext["tmrt"]["antal_gemensamma_celler"] == 3
    assert ext["tmrt"]["bias_c"] == pytest.approx(1.5, abs=1e-5)
    assert ext["tmrt"]["mae_c"] == pytest.approx(1.5, abs=1e-5)
    assert ext["utci"]["bias_c"] == pytest.approx(-0.5, abs=1e-5)
    assert ext["utci"]["utci_klass_samma_antal"] == 3

    # 2. Körning med --svf-tif + --skuggmask-tif direkt mot --ref-tmrt-tif
    svf_fil = _skriv_tif(tmp_path / "svf.tif", np.array([[1.0, 0.4], [0.8, -9999.0]]))
    skugga_fil = _skriv_tif(tmp_path / "skugga.tif", np.array([[1.0, 0.0], [1.0, -9999.0]]))
    dok_svf = kor_utci_solweig_validering(
        omrade="via_svf",
        svf_tif=svf_fil,
        skuggmask_tif=skugga_fil,
        ref_tmrt_tif=r_t,
    )
    kontrollera(dok_svf)
    assert dok_svf["installning"]["jamford_mot_solweig"] is True
    assert (
        dok_svf["delar"]["mikroklimat"]["fall"][2]["detaljer"]["extern_solweig"]["floden_kalla"]
        == "beraknad_fran_svf_skuggmask"
    )


def test_extern_jamforelse_felhantering_inga_tysta_fel(tmp_path: Path) -> None:
    # --ref-tmrt-tif utan --floden-tmrt-tif och utan --svf-tif -> tydligt fel (returkod 2)
    r_t = _skriv_tif(tmp_path / "ref.tif", np.ones((2, 2), dtype=np.float32))
    assert main(["--ref-tmrt-tif", str(r_t)]) == 2

    # Olika rasterformer -> ValueError
    with pytest.raises(ValueError, match="matchar inte"):
        jamfor_raster_par(np.ones((2, 2)), np.ones((3, 3)), storhet="t_mrt_c")

    # Inga gemensamt ändliga pixlar -> ValueError
    with pytest.raises(ValueError, match="Inga gemensamt ändliga"):
        jamfor_raster_par(np.full((2, 2), np.nan), np.ones((2, 2)), storhet="t_mrt_c")
