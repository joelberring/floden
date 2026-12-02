"""Tester för `recipient_mask` och `recipient_vattenniva_rh2000_m` i 2D-lösaren (`vatten.2d`)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from gemensamt.hash import sha256_fil
from karna import Berakningsgraf, Cache, Planscenario, tolka_fraga
from karna.korning import kor_fraga
from markmodell.hinder_oppningar import HARDGJORT, VATTEN
from markmodell.pipeline import bygg_markmodell_ruta
from markmodell.rutnat import Ruta
from testsvit.k1_io import GeoTransformInfo
from tvad.lokal_troghet import kor_2d_lokal_troghet
from vatten import k1_filer, las_k1, registrera_bas


def _geo(hojd: int, bredd: int, pixel_m: float = 2.0) -> GeoTransformInfo:
    return GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=150000.0,
        y_max=6400000.0 + hojd * pixel_m,
        pixelstorlek_x=pixel_m,
        pixelstorlek_y=pixel_m,
        epsg=3011,
        dtype="float32",
    )


def test_isolerad_damm_fylls_och_svammar_over_nar_recipient_mask_exkluderar_den() -> None:
    """Med `recipient_mask=False` fylls en isolerad damm (`markslag == 8`) och svämmar över."""
    hojd, bredd = 8, 10
    geo = _geo(hojd, bredd, pixel_m=2.0)
    z = np.full((hojd, bredd), 2.5, dtype=np.float32)
    slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    slag[0, :] = 9
    slag[-1, :] = 9
    slag[:, 0] = 9
    slag[:, -1] = 9

    # Damm med z = 2.0 m i mitten (2..6, 2..5) och överfall 2.15 m mot lägre plan i öster
    z[2:6, 2:5] = 2.0
    slag[2:6, 2:5] = VATTEN
    z[3, 5] = 2.15
    z[2:6, 6:9] = 1.5

    # Utan recipient_mask (gammal v5-fallback): dammen sväljer allt som öppet vatten (djup = 0)
    res_gammal = kor_2d_lokal_troghet(
        z,
        slag,
        geo,
        [0.0, 600.0],
        [1500.0, 1500.0],
        oppna_rander=False,
        anvand_rust=False,
    )
    assert float(np.max(res_gammal.max_djup_m[2:6, 2:5])) == pytest.approx(0.0, abs=1e-9)

    # Med explicit recipient_mask=False för dammen fylls den upp till tröskeln och rinner över!
    rec_mask = np.zeros((hojd, bredd), dtype=bool)
    res_ny = kor_2d_lokal_troghet(
        z,
        slag,
        geo,
        [0.0, 600.0],
        [1500.0, 1500.0],
        oppna_rander=False,
        recipient_mask=rec_mask,
        anvand_rust=False,
    )
    assert float(np.max(res_ny.max_djup_m[2:6, 2:5])) > 0.10
    assert float(np.max(res_ny.max_djup_m[2:6, 6:9])) > 0.01
    assert res_ny.volymfel_rel < 1e-6


def test_recipient_vattenniva_rh2000_m_i_losare_2d(tmp_path: Path) -> None:
    """`recipient_vattenniva_rh2000_m=None` dränerar vid ytan; `+1.8 m` svämmar över låg kaj."""
    ruta = Ruta(150000.0, 6400000.0, 20.0, 0.0, 2.0)  # 10x10 celler
    z = np.full(ruta.form_rc, 1.0, dtype=np.float32)  # låg kaj +1.0 m RH 2000
    slag = np.full(ruta.form_rc, HARDGJORT, dtype=np.uint8)
    # Kanal på västra sidan vid +0.2 m RH 2000
    z[:, :3] = 0.2
    slag[:, :3] = VATTEN
    rec_mask = np.zeros(ruta.form_rc, dtype=bool)
    rec_mask[:, :3] = True

    res_k1 = bygg_markmodell_ruta(
        ruta,
        tmp_path / "k1",
        grund_z=z,
        markslag_grund=slag,
        recipient_mask=rec_mask,
    )
    assert "recipient" in res_k1.filer and res_k1.filer["recipient"].is_file()
    k1_mapp = res_k1.katalog
    recept_sha = sha256_fil(k1_mapp / "recept.json")
    registrera_bas(recept_sha, k1_mapp)
    scen = Planscenario("bas", (recept_sha,))

    # 1) Default (utan recipient_vattenniva_rh2000_m): kanalen håller lokal yta (+0.2 m).
    f_norm = tolka_fraga(
        {
            "fraga": "norm",
            "scenario": "bas",
            "analys": [
                {
                    "typ": "maxdjup_2d",
                    "regn_tid_s": [0.0, 120.0],
                    "regn_mm_h": [10.0, 10.0],
                    "oppna_rander": False,
                }
            ],
        }
    )
    # 2) Höjt vattenstånd (+1.8 m RH 2000): vattnet väller in över +1.0 m-kajen (> 0.5 m djupt).
    f_hog = tolka_fraga(
        {
            "fraga": "hog",
            "scenario": "bas",
            "analys": [
                {
                    "typ": "maxdjup_2d",
                    "regn_tid_s": [0.0, 120.0],
                    "regn_mm_h": [10.0, 10.0],
                    "oppna_rander": False,
                    "recipient_vattenniva_rh2000_m": 1.8,
                }
            ],
        }
    )
    cache = Cache(tmp_path / "cache")
    s_norm = kor_fraga(f_norm, {"bas": scen}, Berakningsgraf(cache)).steg[0].resultat
    s_hog = kor_fraga(f_hog, {"bas": scen}, Berakningsgraf(cache)).steg[0].resultat
    assert s_norm.matvarden["max_djup_m"] < 0.05
    assert s_hog.matvarden["max_djup_m"] > 0.50
    assert s_hog.matvarden["volymfel_rel"] < 1e-6
    assert "recipient" in k1_filer(k1_mapp)
    assert las_k1(k1_filer(k1_mapp)).recipient_mask is not None
