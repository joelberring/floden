# ruff: noqa: E501
"""P1-5 + 4.2: Verifierar att svf-intervall, varmestress och sektion aldrig gissar höjder på NaN-celler."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from dagsljus.intervall import kor_monoton_svf_intervall
from demovarld.varld import DemoVarld, bygg_ruta_vatten
from testsvit.k1_io import las_geotiff, skriv_geotiff
from webb.api import FlodenApiApp
from webb.gyf_utci import _berakna_verklig_svf_och_skugga
from webb.sektion import RasterLager, berakna_sektion

REPO = Path(__file__).resolve().parents[2]


def _bygg_demo_app_med_nan(
    rot: Path,
    *,
    nan_skiva: tuple[slice, slice] = (slice(10, 15), slice(10, 15)),
) -> tuple[FlodenApiApp, Path]:
    """Lokal FlodenApiApp med Demovärldens K1 v2-ruta och en explicit NaN-lucka i mark & terräng."""
    varld = DemoVarld()
    bas = bygg_ruta_vatten(varld, rot / "varld" / "vatten" / "bas")
    (ruta,) = sorted(bas.glob("mm_*"))
    for filnamn in ("terrang.tif", "mark.tif"):
        arr, geo = las_geotiff(ruta / filnamn)
        arr = np.asarray(arr, dtype=np.float32).copy()
        arr[nan_skiva[0], nan_skiva[1]] = np.nan
        skriv_geotiff(
            ruta / filnamn,
            arr,
            x_min=geo.x_min,
            y_max=geo.y_max,
            pixelstorlek=geo.pixelstorlek_x,
        )
    konfig = rot / "config.toml"
    konfig.write_text(
        '[webb]\ndemomapp = "varld"\nfragemappar = ["fragor"]\ncachemapp = "cache"\n'
        'korningsmapp = "korningar"\nklientmapp = "klient"\n',
        encoding="utf-8",
    )
    tom_testsvit = rot / "tom-testsvit"
    tom_testsvit.mkdir(exist_ok=True)
    app = FlodenApiApp(testsvit_rot=tom_testsvit, konfig_fil=konfig)
    return app, ruta


def _post_json(app: FlodenApiApp, sokvag: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    status, _, kropp = app.hantera_forfragan("POST", sokvag, json.dumps(payload).encode("utf-8"))
    return status, json.loads(kropp.decode("utf-8"))


def test_inga_distance_transform_edt_kvar_i_svf_intervall_eller_varmestress() -> None:
    """P1-5: varken värmestress/DSM i gyf_utci.py eller K1 v2 i api_gemensamt.py extrapolerar höjder med EDT."""
    gyf_text = (REPO / "src/webb/gyf_utci.py").read_text(encoding="utf-8")
    varmestress_del = gyf_text.split("def _maskera_icke_andlig_dsm", 1)[1]
    assert "distance_transform_edt" not in varmestress_del

    # I api_gemensamt.py får K1 v2-vägen (terrang.tif) aldrig kalla distance_transform_edt på NaN-celler!
    gem_text = (REPO / "src/webb/api_gemensamt.py").read_text(encoding="utf-8")
    v2_del = gem_text.split("# K1 v1 (saknar `terrang.tif`", 1)[0]
    assert "distance_transform_edt" not in v2_del


def test_kor_monoton_svf_intervall_bevarar_nan_utan_falsk_skuggning() -> None:
    """NaN-luckor i terräng bevaras som strikt np.nan och ger noll falsk skugga på plan mark."""
    terrang = np.full((24, 24), 10.0, dtype=np.float64)
    terrang[4:8, 4:8] = np.nan  # 16 saknade höjdceller
    bygg_hojd = np.zeros((24, 24), dtype=np.float64)

    res = kor_monoton_svf_intervall(
        terrang,
        bygg_hojd,
        1.0,
        cell_m=1.0,
        antal_riktningar=8,
    )
    assert np.all(np.isnan(res.svf_min[4:8, 4:8]))
    assert np.all(np.isnan(res.svf_max[4:8, 4:8]))
    giltig = np.ones((24, 24), dtype=bool)
    giltig[4:8, 4:8] = False
    assert np.all(np.isfinite(res.svf_min[giltig]))
    assert np.all(np.isfinite(res.svf_max[giltig]))
    # Plan mark utan hus -> SVF = 1.0 överallt på giltig mark (NaN skymmer INTE!)
    assert np.allclose(res.svf_min[giltig], 1.0, atol=1e-6)
    assert np.allclose(res.svf_max[giltig], 1.0, atol=1e-6)
    assert math.isfinite(res.bredd_max)


def test_api_svf_intervall_bevarar_nan_returnerar_varning_och_bevarar_k41_pa_ren_data(
    tmp_path: Path,
) -> None:
    """POST /api/analys/svf-intervall rapporterar osaker_data + varningar vid NaN och är oförändrat på ren K41-data."""
    # 1. Projekt med 5×5 = 25 NaN-celler i terräng
    app, _ = _bygg_demo_app_med_nan(tmp_path / "nan_proj", nan_skiva=(slice(20, 25), slice(20, 25)))
    status, svar = _post_json(
        app,
        "/api/analys/svf-intervall",
        {"omrade_id": "demokvarteret", "antal_riktningar": 8, "delta_bygg_m": 1.0},
    )
    assert status == 200, svar
    assert math.isfinite(svar["svf_min_medel"])
    assert math.isfinite(svar["svf_max_medel"])
    assert 0.0 <= svar["svf_min_medel"] <= svar["svf_max_medel"] <= 1.0
    assert "osaker_data" in svar
    assert svar["osaker_data"]["saknar_hojd_celler"] >= 25
    assert svar["osaker_data"]["saknar_hojd_andel_pct"] > 0.0
    assert svar["varningar"]
    assert any("osaker_data" in v or "höjddata" in v for v in svar["varningar"])

    # 2. Ren testsvitsdata (A8_port_byggnad, 0 NaN) behåller exakt K41-nycklar utan extrafält
    app_ren = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        cachemapp=tmp_path / "c_ren",
        korningsmapp=tmp_path / "k_ren",
    )
    st_ren, sv_ren = _post_json(
        app_ren, "/api/analys/svf-intervall", {"omrade_id": "A8_port_byggnad"}
    )
    assert st_ren == 200, sv_ren
    assert "osaker_data" not in sv_ren
    assert "varningar" not in sv_ren


def test_varmestress_bevarar_nan_utan_hojdgissning_och_rapporterar_osaker_data(
    tmp_path: Path,
) -> None:
    """Värmestress (UTCI) maskerar NaN utan EDT, bevarar np.nan i SVF/skugga och returnerar osaker_data + varning."""
    from testsvit.k1_io import GeoTransformInfo

    geo_test = GeoTransformInfo(
        x_min=150000.0,
        y_max=6576024.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        bredd=24,
        hojd=24,
        epsg=3011,
        dtype="float32",
    )

    # 1. Direkt kontroll på _berakna_verklig_svf_och_skugga med NaN-lucka
    dsm = np.full((24, 24), 12.0, dtype=np.float32)
    dsm[6:10, 6:10] = np.nan
    svf, skugga = _berakna_verklig_svf_och_skugga(
        dsm,
        geo_test,
        (0, 24, 0, 24),
        antal_riktningar=8,
        max_avstand_m=20.0,
        solhojd_grad=45.0,
        solazimut_grad=180.0,
        cache_nyckel_geo="sg2-test-nan",
    )
    assert np.all(np.isnan(svf[6:10, 6:10]))
    assert np.all(np.isnan(skugga[6:10, 6:10]))
    giltig = np.ones((24, 24), dtype=bool)
    giltig[6:10, 6:10] = False
    assert np.all(np.isfinite(svf[giltig]))
    assert np.allclose(svf[giltig], 1.0, atol=1e-4)
    assert np.allclose(skugga[giltig], 1.0, atol=1e-4)

    # 2. Full API-anrop mot demokvarteret med NaN-lucka på öppen mark
    app, ruta = _bygg_demo_app_med_nan(
        tmp_path / "utci_nan", nan_skiva=(slice(20, 28), slice(20, 28))
    )
    # Kontrollera att vi inte träffade en byggnad (öppen mark i [20:28, 20:28])
    markslag, _ = las_geotiff(ruta / "markslag.tif")
    assert int(np.count_nonzero(markslag[20:28, 20:28] != 9)) > 0

    status, svar = _post_json(
        app,
        "/api/analys/varmestress",
        {
            "omrade_id": "demokvarteret",
            "forval": "varmebolja",
            "antal_riktningar": 8,
        },
    )
    assert status == 200, svar
    assert math.isfinite(svar["utci_medel_c"])
    assert math.isfinite(svar["utci_min_c"])
    assert math.isfinite(svar["utci_max_c"])
    assert "osaker_data" in svar
    assert svar["osaker_data"]["saknar_hojd_celler"] > 0
    assert svar["osaker_data"]["saknar_hojd_andel_pct"] > 0.0
    assert any("höjddata" in v or "osaker_data" in v for v in svar["varningar"])


def test_sektion_returnerar_none_pa_nan_celler_aldrig_noll() -> None:
    """4.2: sektion.py ska ge None (aldrig 0.0) för vattendjup och markhöjd där höjddata saknas."""
    terrang = np.full((10, 10), 10.0, dtype=np.float32)
    terrang[:, 4:6] = np.nan  # NaN-remsa mitt i sektionen
    djup = np.full((10, 10), 0.25, dtype=np.float32)
    djup[:, 4:6] = np.nan
    djup[:, 0:2] = 0.0  # äkta torr mark i kolumn 0..1

    geo_t = RasterLager(terrang, x_min=150000.0, y_max=6576010.0, pixelstorlek_x=1.0, pixelstorlek_y=1.0)
    geo_d = RasterLager(djup, x_min=150000.0, y_max=6576010.0, pixelstorlek_x=1.0, pixelstorlek_y=1.0)

    res = berakna_sektion(
        [[150000.5, 6576005.5], [150009.5, 6576005.5]],
        geo_t,
        djup_fore=geo_d,
        steg_m=1.0,
    )
    # Kolumn 0..1 (x=150000.5, 150001.5): giltig torr mark -> djup == 0.0
    assert res["mark_fore_m"][0] == pytest.approx(10.0)
    assert res["vatten_djup_fore_m"][0] == pytest.approx(0.0)
    # Kolumn 4..5 (x=150004.5, 150005.5): saknar höjddata -> både markhöjd och vattendjup ska vara None!
    for idx in (4, 5):
        assert res["mark_fore_m"][idx] is None
        assert res["vatten_djup_fore_m"][idx] is None
        assert res["vatten_yta_fore_m"][idx] is None
    # Kolumn 7..9: giltig blöt mark -> djup == 0.25, vattenyta == 10.25
    assert res["vatten_djup_fore_m"][7] == pytest.approx(0.25)
    assert res["vatten_yta_fore_m"][7] == pytest.approx(10.25)

    # Även om ett äldre djupraster råkar ha 0.0 på en cell där markhöjden är NaN -> djup MÅSTE ändå bli None!
    djup_gammalt = np.full((10, 10), 0.0, dtype=np.float32)
    geo_dg = RasterLager(
        djup_gammalt, x_min=150000.0, y_max=6576010.0, pixelstorlek_x=1.0, pixelstorlek_y=1.0
    )
    res_g = berakna_sektion(
        [[150000.5, 6576005.5], [150009.5, 6576005.5]],
        geo_t,
        djup_fore=geo_dg,
        steg_m=1.0,
    )
    assert res_g["vatten_djup_fore_m"][4] is None
