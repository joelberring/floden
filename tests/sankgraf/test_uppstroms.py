"""`sankgraf.uppstroms` (P1c): överfallen ger fyllningens magasin; förberäkningen läses tillbaka."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from sankgraf.fyllning import statisk_fyllning
from sankgraf.hierarki import bygg_sankgraf
from sankgraf.uppstroms import Forberakning, UppstromsFel, forbered, overforingar
from testsvit.k1_io import GeoTransformInfo


def _graf(seed: int) -> object:
    rng = np.random.default_rng(seed)
    n = 40
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float64)
    z = (10.0 + 0.03 * (n - yy) + 0.4 * np.sin(xx / 3.1) * np.cos(yy / 2.7)
         + 0.05 * rng.random((n, n))).astype(np.float32)  # fmt: skip
    geo = GeoTransformInfo(bredd=n, hojd=n, x_min=0.0, y_max=float(n), pixelstorlek_x=1.0,
                           pixelstorlek_y=1.0, epsg=3011, dtype="float32")  # fmt: skip
    return bygg_sankgraf(z, np.zeros_like(z), np.ones(z.shape, dtype=np.uint8), geo,
                         anvand_rust=False)  # fmt: skip


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("regn_m", [0.005, 0.05, 0.5])
def test_overforingarna_ger_fyllningens_magasin(seed: int, regn_m: float) -> None:
    graf = _graf(seed)
    res = statisk_fyllning(graf, regn_m)  # type: ignore[arg-type]
    ct = np.asarray(graf.cell_till_nod).ravel()  # type: ignore[attr-defined]
    n = max(graf.noder) + 1  # type: ignore[attr-defined]
    lov_in = np.bincount(ct[ct >= 0], minlength=n).astype(np.float64) * regn_m
    _, kvar = overforingar(graf, lov_in)  # type: ignore[arg-type]
    assert kvar == pytest.approx(res.lagrat_m3, rel=1e-9, abs=1e-9)


def test_forberakning_sparas_och_lases(tmp_path: Path) -> None:
    graf = _graf(4)
    res = statisk_fyllning(graf, 0.05)  # type: ignore[arg-type]
    meta = forbered(
        graf, res.nod_niva_rh2000, 0.05, tmp_path / "f", lagrat_m3=res.lagrat_m3  # type: ignore[arg-type]
    )
    f = Forberakning.las(tmp_path / "f")
    assert f.form == (40, 40) and meta["noder"] == f.n["forald"].size
    assert f.rc(0.0, 0.0, 40.0, 40.0) == (0, 40, 0, 40)
    with pytest.raises(UppstromsFel):
        Forberakning.las(tmp_path / "saknas")
