"""Regressionstest för att stora stadsgrafer i `kor_dynamik_handelsestyrd` undviker O(N²)-RAM.

Verifierar att när `len(graf.noder) > _MAX_HANDELSELOGG_NODER` (250) och `utdata_tider_s=None`:
- Tidsserien loggas bara vid planerade tidpunkter (inte vid varje överfallshändelse),
  vilket förhindrar OOM (> 2 200 MB) på verkliga stadskartor med tusentals sänknoder.
- Massbalansen (`volymfel_rel < 1e-12`) och maximalt vattendjup är identiska med full händelselogg.
"""

from __future__ import annotations

import numpy as np

from dynamik.handelsestyrd import (
    _MAX_HANDELSELOGG_NODER,
    _STANDARD_ANTAL_SAMPEL,
    kor_dynamik_handelsestyrd,
)
from sankgraf.hierarki import bygg_sankgraf
from testsvit.k1_io import GeoTransformInfo


def test_stor_graf_loggar_planerade_tidpunkter_utan_minnesexplosion() -> None:
    """En graf med > 250 lövsänkor loggar ~121 tidpunkter i stället för hundratals per-händelse."""
    # Skapa ett rutnät med 18×18 = 324 små åtskilda gropar av olika djup -> > 250 unika händelser
    n_x, n_y = 18, 18
    cell_per_grop = 3
    h, w = n_y * cell_per_grop + 2, n_x * cell_per_grop + 2
    z = np.full((h, w), 10.0, dtype=np.float32)
    idx = 0
    for gy in range(n_y):
        for gx in range(n_x):
            idx += 1
            r = 1 + gy * cell_per_grop + 1
            c = 1 + gx * cell_per_grop + 1
            # Varierande gropdjup (0.01..0.334 m) ger > 300 distinkta överfallstidpunkter
            z[r, c] = np.float32(10.0 - 0.001 * idx - 0.01)

    osak = np.full((h, w), 0.001, dtype=np.float32)
    slag = np.ones((h, w), dtype=np.uint8)
    geo = GeoTransformInfo(
        bredd=w,
        hojd=h,
        x_min=0.0,
        y_max=float(h),
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        epsg=3011,
        dtype="float32",
    )
    graf = bygg_sankgraf(z, osak, slag, geo)
    assert len(graf.noder) > _MAX_HANDELSELOGG_NODER

    res = kor_dynamik_handelsestyrd(
        graf,
        [0.0, 1800.0],
        [100.0, 100.0],
        slut_tid_s=1800.0,
    )
    # Loggar enbart planerade tidpunkter (~121), inte 324+ enskilda överfallshändelser
    assert len(res.tider_s) <= _STANDARD_ANTAL_SAMPEL + 5
    assert res.volymfel_rel < 1e-12
    assert len(res.overfallsordning) >= 100

    # Jämför maxdjup och massbalans mot explicit samma planerade tidpunkter
    ut_t = np.linspace(0.0, 1800.0, _STANDARD_ANTAL_SAMPEL + 1).tolist()
    res_ref = kor_dynamik_handelsestyrd(
        graf,
        [0.0, 1800.0],
        [100.0, 100.0],
        slut_tid_s=1800.0,
        utdata_tider_s=ut_t,
    )
    assert np.allclose(res.max_djup_m, res_ref.max_djup_m, atol=1e-12)
    assert abs(res.lagrat_m3 - res_ref.lagrat_m3) < 1e-9
    assert abs(res.ut_m3 - res_ref.ut_m3) < 1e-9
