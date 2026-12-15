"""Närfältet för VSC (`dagsljus.narfalt`): byggnader nära fasadpunkten mot fotavtrycken."""

from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
import pytest
import shapely
from shapely import affinity

from dagsljus.floden_losare import VSC_NARA_MARK_M, _vsc_pa_falt
from dagsljus.horisont import Hojdfalt, horisont_mipmap
from dagsljus.matt import halvplansriktningar, vsc_fran_halvplansprofil
from dagsljus.narfalt import STANDARD_NARFALT_RADIE_M, bygg_narfalt

N = 200
H = 15.0
Z0 = 1.5
K = 32


def _l_hus(vridning_grader: float) -> tuple[shapely.Polygon, Hojdfalt]:
    """L-format hus (15 m, platt tak) på plan mark, vridet kring det inre hörnet (100, 100)."""
    hus = shapely.Polygon([(80, 80), (130, 80), (130, 92), (92, 92), (92, 130), (80, 130)])
    hus = affinity.rotate(hus, vridning_grader, origin=(100, 100))
    xs = np.arange(N) + 0.5
    ys = N - np.arange(N) - 0.5
    gx, gy = np.meshgrid(xs, ys)
    z = np.where(shapely.contains_xy(hus, gx, gy), H, 0.0)
    falt = Hojdfalt(z_m=z, cell_m=1.0, x_min_m=0.0, y_max_m=float(N), terrang_z_m=np.zeros_like(z))
    return hus, falt


def _exakt_vsc(hus: shapely.Polygon, x: float, y: float, az: float) -> float:
    h = []
    for phi in halvplansriktningar(np.array([az]), K)[0]:
        stral = shapely.LineString([(x, y), (x + 300 * math.sin(phi), y + 300 * math.cos(phi))])
        snitt = stral.intersection(hus)
        d = shapely.Point(x, y).distance(snitt) if not snitt.is_empty else math.inf
        h.append(math.atan((H - Z0) / d) if math.isfinite(d) else 0.0)
    return float(vsc_fran_halvplansprofil(np.array([h]))[0])


def _punkter_nara_inre_hornet(vridning_grader: float) -> list[tuple[float, float, float]]:
    ut = []
    for a in (92.6, 93.0, 94.0, 96.0, 100.0, 110.0):
        for px, py, az0 in ((a, 92.0, 0.0), (92.0, a, 90.0)):
            p = affinity.rotate(shapely.Point(px, py), vridning_grader, origin=(100, 100))
            az = math.radians(az0 - vridning_grader)
            off = max(0.5, 0.5 * (1 + 1e-6) * (abs(math.sin(az)) + abs(math.cos(az))))
            ut.append((p.x + off * math.sin(az), p.y + off * math.cos(az), az))
    return ut


@pytest.mark.parametrize("vridning", [15.0, 30.0, 45.0])
def test_narfaltet_tar_bort_rasterfelet_vid_inre_horn(vridning: float) -> None:
    hus, falt = _l_hus(vridning)
    post = SimpleNamespace(polygon=list(hus.exterior.coords), hal=[], takhojd_rh2000=H)
    narfalt = bygg_narfalt(falt, [post])
    assert narfalt is not None
    fel_raster, fel_narfalt = [], []
    for x, y, az in _punkter_nara_inre_hornet(vridning):
        arg = (np.array([x]), np.array([y]), np.array([Z0]), np.array([az]))
        exakt = _exakt_vsc(hus, x, y, az)
        raster = _vsc_pa_falt(falt, *arg, 300.0, K)
        nara = _vsc_pa_falt(falt, *arg, 300.0, K, narfalt)
        fel_raster.append(abs(100 * (raster.vsc[0] - exakt)))
        fel_narfalt.append(abs(100 * (nara.vsc[0] - exakt)))
    # Rastret ger mätbart fel nära hörnet (mätt 2026-12-15: 0,69–0,98 procentenheter).
    assert max(fel_raster) > 0.5
    assert max(fel_narfalt) < 1e-6


def test_axelparallellt_hus_ger_samma_vsc_med_och_utan_narfalt() -> None:
    hus, falt = _l_hus(0.0)
    post = SimpleNamespace(polygon=list(hus.exterior.coords), hal=[], takhojd_rh2000=H)
    narfalt = bygg_narfalt(falt, [post])
    for x, y, az in _punkter_nara_inre_hornet(0.0):
        arg = (np.array([x]), np.array([y]), np.array([Z0]), np.array([az]))
        a = _vsc_pa_falt(falt, *arg, 300.0, K).vsc[0]
        b = _vsc_pa_falt(falt, *arg, 300.0, K, narfalt).vsc[0]
        assert b == pytest.approx(a, abs=1e-12)


def test_narfalt_av_eller_utan_terrang_ger_none() -> None:
    hus, falt = _l_hus(30.0)
    post = SimpleNamespace(polygon=list(hus.exterior.coords), hal=[], takhojd_rh2000=H)
    assert bygg_narfalt(falt, [post], 0.0) is None
    utan_terrang = Hojdfalt(z_m=falt.z_m, cell_m=1.0, x_min_m=0.0, y_max_m=float(N))
    assert bygg_narfalt(utan_terrang, [post]) is None
    assert STANDARD_NARFALT_RADIE_M == 50.0


def test_mark_i_narfaltet_finns_kvar() -> None:
    """En jordvall utan byggnad inom radien skuggar lika mycket med närfält som utan."""
    z = np.zeros((N, N))
    z[90:110, 104:106] = 6.0  # vall öster om punkten, i terrängen
    falt = Hojdfalt(z_m=z, cell_m=1.0, x_min_m=0.0, y_max_m=float(N), terrang_z_m=z.copy())
    narfalt = bygg_narfalt(falt, [])
    assert narfalt is not None
    arg = (np.array([100.5]), np.array([100.5]), np.array([Z0]), np.array([math.pi / 2]))
    a = _vsc_pa_falt(falt, *arg, 300.0, K).vsc[0]
    b = _vsc_pa_falt(falt, *arg, 300.0, K, narfalt).vsc[0]
    assert a < 0.39
    assert b == pytest.approx(a, abs=1e-12)


def test_start_avstand_hoppar_over_nara_celler() -> None:
    z = np.zeros((50, 50))
    z[:, 27] = 10.0  # vägg 2 m öster om punkten
    falt = Hojdfalt(z_m=z, cell_m=1.0, x_min_m=0.0, y_max_m=50.0)
    arg = (np.array([25.5]), np.array([25.5]), np.array([0.0]), np.array([math.pi / 2]))
    assert horisont_mipmap(falt, *arg, 20.0).h_rad[0] > 1.0
    assert horisont_mipmap(falt, *arg, 20.0, start_avstand_m=5.0).h_rad[0] == 0.0


def test_punkt_nara_mark_far_status_och_ingen_vsc() -> None:
    """En punkt under 1 m över marken i sin cell räknas inte (Joel 2026-12-15)."""
    z = np.zeros((N, N))
    falt = Hojdfalt(z_m=z, cell_m=1.0, x_min_m=0.0, y_max_m=float(N), terrang_z_m=z.copy())
    x = np.array([100.5, 100.5])
    y = np.array([100.5, 100.5])
    z0 = np.array([0.9, 1.0])
    az = np.array([0.0, 0.0])
    res = _vsc_pa_falt(falt, x, y, z0, az, 300.0, K, None, VSC_NARA_MARK_M)
    assert res.status == ["nara_mark", "ok"]
    assert math.isnan(res.vsc[0])
    assert res.vsc[1] == pytest.approx(0.396, abs=1e-3)
    utan_terrang = Hojdfalt(z_m=z, cell_m=1.0, x_min_m=0.0, y_max_m=float(N))
    assert _vsc_pa_falt(utan_terrang, x, y, z0, az, 300.0, K, None, 1.0).status == ["ok", "ok"]
    assert _vsc_pa_falt(falt, x, y, z0, az, 300.0, K).status == ["ok", "ok"]  # CSV-punkter
