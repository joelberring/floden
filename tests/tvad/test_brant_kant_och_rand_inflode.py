"""Regressionstester för kantkonsistent 2D-hastighet (brant kant/schakt) och randinflöde Q(t)."""

from __future__ import annotations

import numpy as np
import pytest
from numpy.typing import NDArray

from sankgraf.takvatten import bygg_takvatten
from sankgraf.typer import MARKSLAG_BYGGNAD
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo
from tvad.kalltermer import Kalltermer, TvingatDjup
from tvad.lokal_troghet import H_VEL_MIN_M, TvadFel, kor_2d_lokal_troghet
from tvad.rust_backend import hitta_tvad_karna, kor_2d_lokal_troghet_rust
from tvad.uppstroms_inflode import (
    UPPSTROMS_RAND_OPPEN_VARNING,
    RandInflode,
    RandInflodesPunkt,
    extrahera_uppstroms_inflode,
)


def _geo(
    hojd: int,
    bredd: int,
    dx: float = 0.5,
    x_min: float = 150000.0,
    y_max: float = 6580000.0,
) -> GeoTransformInfo:
    return GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=x_min,
        y_max=y_max,
        pixelstorlek_x=dx,
        pixelstorlek_y=dx,
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )


def _rust_finns() -> bool:
    try:
        hitta_tvad_karna()
    except TvadFel:
        return False
    return True


def _assert_bitidentisk(py_res: object, rs_res: object) -> None:
    assert py_res.antal_tidssteg == rs_res.antal_tidssteg  # type: ignore[attr-defined]
    for f in (
        "max_djup_m",
        "slut_djup_m",
        "max_hastighet_m_s",
        "fara_m2_s",
        "tid_till_0_1m_s",
        "tid_till_0_2m_s",
    ):
        a = np.asarray(getattr(py_res, f), dtype=np.float64)
        b = np.asarray(getattr(rs_res, f), dtype=np.float64)
        np.testing.assert_array_equal(np.isnan(a), np.isnan(b))
        ok = ~np.isnan(a)
        if np.any(ok):
            assert float(np.max(np.abs(a[ok] - b[ok]))) < 1e-6, f


# ---------------------------------------------------------------------------
# 1. Brant kant / 2 m mur- och schaktkant (tidigare 125–2 089 m/s-spikar)
# ---------------------------------------------------------------------------


def test_brant_2m_schaktkant_med_litet_brytpunktsgap_inga_spikar() -> None:
    """2 m vertikal mur/schaktkant + kort brytpunktssteg (`dt=0,0006 s`, tidigare 416,67 m/s).

    Med kantkonsistent hastighet (`u_kant = q / h_flow`) håller sig maxhastigheten under
    Froude-gränsen (`< 10 m/s`) oberoende av `dt`.
    """
    hojd, bredd = 10, 30
    z = np.full((hojd, bredd), 12.0, dtype=np.float32)
    z[:, 15:] = np.float32(10.0)  # 2 m vertikal mur-/schaktkant
    slag = np.ones((hojd, bredd), dtype=np.uint8)
    geo = _geo(hojd, bredd, dx=0.5)

    mask = np.zeros((hojd, bredd), dtype=np.bool_)
    mask[:, 0:15] = True
    kt = Kalltermer(tvingat_djup=TvingatDjup(mask=mask, djup_funktion=lambda _t: 0.8))

    for dt_gap in (0.0001, 0.0006, 0.001, 0.002):
        res = kor_2d_lokal_troghet(
            z,
            slag,
            geo,
            [0.0, 0.05, 0.10, 0.10 + dt_gap, 1.0],
            [0.0] * 5,
            slut_tid_s=1.0,
            dt_max_s=0.05,
            kalltermer=kt,
            anvand_rust=False,
        )
        v_max = float(np.nanmax(res.max_hastighet_m_s))
        assert 0.5 < v_max < 10.0, f"dt_gap={dt_gap}: v_max={v_max}"
        assert res.volymfel_rel < 1e-11


def test_brant_2m_mur_med_kraftigt_regn_och_randinflode_bitidentisk_python_rust() -> None:
    """2 m mur/schaktkant + kraftigt regn + stråk: `< 10 m/s` och bitidentisk Python ↔ Rust."""
    hojd, bredd = 12, 32
    z = np.full((hojd, bredd), 12.0, dtype=np.float32)
    for c in range(16):
        z[:, c] = np.float32(12.2 - 0.01 * c)
    z[:, 16:] = np.float32(10.0)  # 2 m vertikal schaktkant
    for c in range(16, bredd):
        z[:, c] = np.float32(10.0 - 0.02 * (c - 16))
    slag = np.ones((hojd, bredd), dtype=np.uint8)
    geo = _geo(hojd, bredd, dx=0.5)

    # Koncentrerat uppströms inflöde över kanten + kraftigt regn + litet brytpunktsgap
    punkter = tuple(
        RandInflodesPunkt(
            rad=r,
            kol=0,
            tid_s=(0.0, 15.0, 15.0006, 30.0),
            q_m3_s=(0.25, 0.25, 0.25, 0.0),
            yttre_tillrinning_m2=1000.0,
            sida="vast",
        )
        for r in range(4, 8)
    )
    inflode = RandInflode(punkter=punkter, metod="manuell")
    rt = [0.0, 15.0, 15.0006, 30.0]
    ri = [180.0, 180.0, 0.0, 0.0]

    py = kor_2d_lokal_troghet(
        z, slag, geo, rt, ri, slut_tid_s=30.0, rand_inflode=inflode, anvand_rust=False
    )
    v_max_py = float(np.nanmax(py.max_hastighet_m_s))
    assert 0.3 < v_max_py < 10.0
    assert py.volymfel_rel < 1e-12
    vb_py = py.volymbalans()
    assert float(vb_py["volymfel_rel"]) < 1e-12
    assert float(vb_py["rand_in_m3"]) == pytest.approx(inflode.total_volym_m3(0.0, 30.0), rel=1e-12)

    if not _rust_finns():
        pytest.skip("rust/tvad_karna är inte byggd")

    rs = kor_2d_lokal_troghet_rust(
        z, slag, geo, rt, ri, slut_tid_s=30.0, rand_inflode=inflode
    )
    _assert_bitidentisk(py, rs)
    assert float(np.nanmax(rs.max_hastighet_m_s)) < 10.0
    assert rs.volymfel_rel < 1e-12
    assert rs.rand_in_m3 == pytest.approx(py.rand_in_m3, rel=1e-12)
    assert float(rs.volymbalans()["volymfel_rel"]) < 1e-12

    # Automatisk Rust-dispatch med anvand_rust=True ger samma resultat
    auto = kor_2d_lokal_troghet(
        z, slag, geo, rt, ri, slut_tid_s=30.0, rand_inflode=inflode, anvand_rust=True
    )
    assert auto.anvande_rust is True
    _assert_bitidentisk(py, auto)


def test_tunnfilm_under_h_vel_min_ger_noll_hastighet() -> None:
    """Celler vars maxdjup aldrig når `H_VEL_MIN_M` (2 mm) ger 0 m/s hastighet."""
    z = np.tile(np.linspace(11.0, 10.0, 20, dtype=np.float32), (6, 1))
    slag = np.ones((6, 20), dtype=np.uint8)
    geo = _geo(6, 20, dx=0.5)
    # 1 mm regn på 60 s -> maxdjup << 2 mm överallt
    res = kor_2d_lokal_troghet(
        z, slag, geo, [0.0, 60.0], [1.0, 1.0], anvand_rust=False
    )
    assert float(np.max(res.max_djup_m)) < H_VEL_MIN_M
    assert float(np.max(res.max_hastighet_m_s)) == 0.0


# ---------------------------------------------------------------------------
# 2. Uppströms randinflöde Q(t): volymbalans, subgrid, takvatten & extraktion
# ---------------------------------------------------------------------------


def test_rand_inflode_med_regn_takvatten_och_subgrid_klarar_volymbalans() -> None:
    """Randinflöde + regn + takvatten + subgrid=2 uppfyller `volymfel_rel < 1e-12`."""
    hojd, bredd = 16, 24
    z = np.tile(np.linspace(11.5, 10.5, bredd, dtype=np.float32), (hojd, 1))
    slag = np.ones((hojd, bredd), dtype=np.uint8)
    slag[4:8, 10:14] = MARKSLAG_BYGGNAD
    geo = _geo(hojd, bredd, dx=0.5)
    tak = bygg_takvatten(z, slag, geo)

    inflode = RandInflode(
        punkter=(
            RandInflodesPunkt(
                rad=2, kol=0, tid_s=(0.0, 30.0, 60.0), q_m3_s=(0.0, 0.12, 0.0), sida="vast"
            ),
            RandInflodesPunkt(
                rad=12,
                kol=0,
                tid_s=(0.0, 20.0, 20.0, 60.0),
                q_m3_s=(0.08, 0.08, 0.0, 0.0),
                sida="vast",
            ),
        ),
        metod="manuell",
    )
    forv_rand_vol = inflode.total_volym_m3(0.0, 60.0)
    assert forv_rand_vol == pytest.approx(0.5 * 60.0 * 0.12 + 20.0 * 0.08, rel=1e-12)

    for sg in (1, 2):
        res = kor_2d_lokal_troghet(
            z,
            slag,
            geo,
            [0.0, 60.0],
            [60.0, 60.0],
            subgrid_faktor=sg,
            takvatten=tak,
            rand_inflode=inflode,
            anvand_rust=False,
        )
        vb = res.volymbalans()
        assert res.rand_in_m3 == pytest.approx(forv_rand_vol, rel=1e-12)
        assert float(vb["rand_in_m3"]) == pytest.approx(forv_rand_vol, rel=1e-12)
        assert float(vb["volymfel_rel"]) < 1e-12, (sg, vb)

    if _rust_finns():
        py = kor_2d_lokal_troghet(
            z,
            slag,
            geo,
            [0.0, 60.0],
            [60.0, 60.0],
            takvatten=tak,
            rand_inflode=inflode,
            anvand_rust=False,
        )
        rs = kor_2d_lokal_troghet_rust(
            z, slag, geo, [0.0, 60.0], [60.0, 60.0], takvatten=tak, rand_inflode=inflode
        )
        _assert_bitidentisk(py, rs)
        assert float(rs.volymbalans()["volymfel_rel"]) < 1e-12


def _bygg_yttre_dal_mosaik(
    *,
    sluten_vattendelare: bool = True,
) -> tuple[NDArray[np.float32], NDArray[np.uint8], GeoTransformInfo, GeoTransformInfo]:
    """Bygger en 60×80 m (1 m celler) V-dal där västra halvan rinner in i östra 2D-rutan."""
    h_y, b_y = 60, 80
    dx = 1.0
    yy, xx = np.mgrid[0:h_y, 0:b_y]
    # V-formad dalgång centrerad på rad 30, lutande från väster (x=0) mot öster (x=79)
    z = (15.0 - 0.04 * xx + 0.06 * np.abs(yy - 30.0)).astype(np.float32)
    if sluten_vattendelare:
        # Rygg/vattendelare 4 celler in från västra, norra och södra kanten så hela
        # avrinningsområdet ryms inne i den mappade mosaiken (utan att nå yttre kanten).
        z[:, :4] = np.float32(18.0) - 0.5 * (4 - xx[:, :4]).astype(np.float32)
        z[:4, :] = np.float32(18.0) - 0.5 * (4 - yy[:4, :]).astype(np.float32)
        z[-4:, :] = np.float32(18.0) - 0.5 * (yy[-4:, :] - (h_y - 5)).astype(np.float32)
    slag = np.ones((h_y, b_y), dtype=np.uint8)
    yttre_geo = _geo(h_y, b_y, dx=dx, x_min=150000.0, y_max=6580060.0)
    # 2D-målfönstret är den östra rutan: rader [10:50], kolumner [40:76] (40×36 m)
    mal_geo = _geo(40, 36, dx=dx, x_min=150000.0 + 40.0 * dx, y_max=6580060.0 - 10.0 * dx)
    return z, slag, yttre_geo, mal_geo


def test_extrahera_uppstroms_inflode_tid_area_manning_och_2d_effekt() -> None:
    """Extraherar stråk >= 500 m², når facit Q = i*A och ökar 2D-djup med exakt massbalans."""
    z_y, slag_y, y_geo, m_geo = _bygg_yttre_dal_mosaik(sluten_vattendelare=True)
    regn_mm_h = 100.0
    t_slut = 600.0

    inflode = extrahera_uppstroms_inflode(
        z_y,
        slag_y,
        y_geo,
        m_geo,
        [0.0, t_slut],
        [regn_mm_h, regn_mm_h],
        min_tillrinning_m2=500.0,
        metod="tid_area_manning",
        dt_hydrograf_s=10.0,
    )
    assert not inflode.tom
    assert inflode.nar_yttre_kant is False
    assert inflode.varningar == ()
    assert inflode.total_yttre_tillrinning_m2 > 1000.0
    assert all(p.yttre_tillrinning_m2 >= 500.0 for p in inflode.punkter)
    assert any(p.sida == "vast" and p.kol == 0 for p in inflode.punkter)

    # Vid stationärt tillstånd (t = 600 s >> gångtid) ska total Q = i * A_yttre!
    i_m_s = regn_mm_h / 1000.0 / 3600.0
    q_slut = sum(p.q_m3_s[-1] for p in inflode.punkter)
    q_facit = i_m_s * inflode.total_yttre_tillrinning_m2
    assert q_slut == pytest.approx(q_facit, rel=1e-6)

    # Avtappning minskar inflödeshydrografen deterministiskt (avtappning = regn => Q == 0)
    inflode_avt = extrahera_uppstroms_inflode(
        z_y,
        slag_y,
        y_geo,
        m_geo,
        [0.0, t_slut],
        [regn_mm_h, regn_mm_h],
        avtappning_mm_h=regn_mm_h,
        min_tillrinning_m2=500.0,
    )
    assert inflode_avt.total_volym_m3(0.0, t_slut) == pytest.approx(0.0, abs=1e-12)

    # Initialförlust på 10 mm fördröjer avrinningen och minskar totalvolymen
    inflode_init = extrahera_uppstroms_inflode(
        z_y,
        slag_y,
        y_geo,
        m_geo,
        [0.0, t_slut],
        [regn_mm_h, regn_mm_h],
        initialforlust_mm=10.0,
        min_tillrinning_m2=500.0,
    )
    assert 0.0 < inflode_init.total_volym_m3(0.0, t_slut) < inflode.total_volym_m3(0.0, t_slut)

    # Kör 2D-rutan utan vs med uppströms randinflöde
    z_m = z_y[10:50, 40:76].copy()
    slag_m = slag_y[10:50, 40:76].copy()
    utan = kor_2d_lokal_troghet(
        z_m, slag_m, m_geo, [0.0, 300.0], [regn_mm_h, regn_mm_h], anvand_rust=False
    )
    med = kor_2d_lokal_troghet(
        z_m,
        slag_m,
        m_geo,
        [0.0, 300.0],
        [regn_mm_h, regn_mm_h],
        rand_inflode=inflode,
        anvand_rust=False,
    )
    assert float(np.max(med.max_djup_m)) > float(np.max(utan.max_djup_m))
    assert med.rand_in_m3 == pytest.approx(inflode.total_volym_m3(0.0, 300.0), rel=1e-12)
    assert float(med.volymbalans()["volymfel_rel"]) < 1e-12


def test_extrahera_uppstroms_inflode_flaggar_nar_tillrinning_nar_yttre_kant() -> None:
    """När tillrinningsområdet når kanten av den tillgängliga geografin sätts uttrycklig flagga."""
    z_y, slag_y, y_geo, m_geo = _bygg_yttre_dal_mosaik(sluten_vattendelare=False)
    inflode = extrahera_uppstroms_inflode(
        z_y,
        slag_y,
        y_geo,
        m_geo,
        [0.0, 300.0],
        [100.0, 100.0],
        min_tillrinning_m2=500.0,
    )
    assert inflode.nar_yttre_kant is True
    assert UPPSTROMS_RAND_OPPEN_VARNING in inflode.varningar
    # Varningen följer med ut till TvadResultat
    z_m = z_y[10:50, 40:76].copy()
    slag_m = slag_y[10:50, 40:76].copy()
    res = kor_2d_lokal_troghet(
        z_m, slag_m, m_geo, [0.0, 120.0], [100.0, 100.0], rand_inflode=inflode, anvand_rust=False
    )
    assert UPPSTROMS_RAND_OPPEN_VARNING in res.varningar
    assert float(res.volymbalans()["volymfel_rel"]) < 1e-12


def test_extrahera_uppstroms_inflode_grov_2d() -> None:
    """Metod `grov_2d` mäter verkligt yttre 2D-inflöde och bevarar massbalans i fin 2D."""
    z_y, slag_y, y_geo, m_geo = _bygg_yttre_dal_mosaik(sluten_vattendelare=True)
    inflode = extrahera_uppstroms_inflode(
        z_y,
        slag_y,
        y_geo,
        m_geo,
        [0.0, 180.0],
        [120.0, 120.0],
        min_tillrinning_m2=500.0,
        metod="grov_2d",
        initialforlust_mm=1.0,
        grov_subgrid_faktor=2,
        dt_hydrograf_s=15.0,
    )
    assert inflode.metod == "grov_2d"
    assert not inflode.tom
    assert inflode.total_volym_m3(0.0, 180.0) > 0.0

    z_m = z_y[10:50, 40:76].copy()
    slag_m = slag_y[10:50, 40:76].copy()
    res = kor_2d_lokal_troghet(
        z_m, slag_m, m_geo, [0.0, 180.0], [120.0, 120.0], rand_inflode=inflode, anvand_rust=False
    )
    assert float(res.volymbalans()["volymfel_rel"]) < 1e-12


def test_rand_inflode_validering_kastar_tydliga_fel() -> None:
    """Ogiltiga hydrografer eller inaktiva byggnadsceller ger tydligt fel."""
    with pytest.raises(ValueError, match="Negativt"):
        RandInflodesPunkt(rad=0, kol=0, tid_s=(0.0, 10.0), q_m3_s=(0.0, -1.0))
    with pytest.raises(ValueError, match="sorterad"):
        RandInflodesPunkt(rad=0, kol=0, tid_s=(10.0, 5.0), q_m3_s=(0.0, 1.0))

    z = np.full((8, 8), 10.0, dtype=np.float32)
    slag = np.ones((8, 8), dtype=np.uint8)
    slag[0, 0] = MARKSLAG_BYGGNAD
    geo = _geo(8, 8)
    inf_bygg = RandInflode(
        punkter=(RandInflodesPunkt(rad=0, kol=0, tid_s=(0.0, 10.0), q_m3_s=(0.1, 0.1)),)
    )
    with pytest.raises(TvadFel, match="inaktiv cell"):
        kor_2d_lokal_troghet(
            z, slag, geo, [0.0, 10.0], [0.0, 0.0], rand_inflode=inf_bygg, anvand_rust=False
        )
