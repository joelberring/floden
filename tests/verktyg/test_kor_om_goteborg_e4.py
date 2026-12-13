# ruff: noqa: E501
"""Tester för `tools/kor_om_goteborg_e4.py` (kontrollen före omkörning och läsningen av K37-filerna)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from tools.kor_om_goteborg_e4 import KARNOR, PAKET, _nyckeltal, main, ringrutor


def _skriv_rutor(rot: Path, omrade: str, koder: list[int]) -> Path:
    mapp = rot / omrade
    for namn in KARNOR[omrade]:
        (mapp / namn).mkdir(parents=True)
        data = np.array(koder, dtype=np.uint8).reshape(1, -1).repeat(4, axis=0)
        with rasterio.open(
            mapp / namn / "markslag.tif",
            "w",
            driver="GTiff",
            height=data.shape[0],
            width=data.shape[1],
            count=1,
            dtype="uint8",
            crs="EPSG:3011",
            transform=from_origin(0.0, 4.0, 1.0, 1.0),
        ) as ds:
            ds.write(data, 1)
    for namn in ringrutor(KARNOR[omrade]):
        (mapp / namn).mkdir()
        for fil in ("mark.tif", "markslag.tif"):
            (mapp / namn / fil).touch()
    return mapp


def test_kontroll_godkanner_rutor_med_gronytor(tmp_path: Path) -> None:
    mapp = _skriv_rutor(tmp_path, "lindholmen", [1, 4, 5, 9])
    assert (
        main(["--omraden", "lindholmen", "--k1-mapp", f"lindholmen={mapp}", "--kontrollera"]) == 0
    )


def test_kontroll_stoppar_gamla_rutor_utan_gronytor(tmp_path: Path) -> None:
    mapp = _skriv_rutor(tmp_path, "lindholmen", [1, 8, 9, 1])
    assert (
        main(["--omraden", "lindholmen", "--k1-mapp", f"lindholmen={mapp}", "--kontrollera"]) == 2
    )


def test_ringen_ar_de_tolv_narmaste_grannarna() -> None:
    for karna in KARNOR.values():
        ring = ringrutor(karna)
        assert len(ring) == 12
        assert not set(ring) & set(karna)
    assert "mm_-209000_6411500" in ringrutor(KARNOR["guldheden"])


@pytest.mark.parametrize("fil", ["mark.tif", "markslag.tif"])
def test_kontroll_stoppar_ofullstandig_ring(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fil: str
) -> None:
    mapp = _skriv_rutor(tmp_path, "guldheden", [1, 4, 5, 9])
    (mapp / "mm_-209000_6411500" / fil).unlink()
    assert main(["--omraden", "guldheden", "--k1-mapp", f"guldheden={mapp}", "--kontrollera"]) == 2
    ut = capsys.readouterr()
    assert "SAKNAR RINGRUTOR (1 av 12): mm_-209000_6411500" in ut.out
    assert "saknar ringrutor" in ut.err


def test_saknad_ruta_ger_fel(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="saknas"):
        main(["--omraden", "haga", "--k1-mapp", f"haga={tmp_path}", "--kontrollera"])


def test_nyckeltal_las_ur_befintliga_k37_filer() -> None:
    for omrade in KARNOR:
        for profil in ("konservativ", "smhi_lik", "mike21_matchad"):
            nt = _nyckeltal(PAKET / f"e4_skyfall_{omrade}_{profil}.json")
            assert nt is not None
            assert nt["spikar"] == 0
            assert nt["infiltrerat_m3"] is not None
            assert nt["volymfel_rel"] is not None
