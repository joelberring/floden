"""Tester för öppna recipienter i sänkgrafen (Python + Rust `.flsg` v1/v2) och avrinningsnätet."""

from __future__ import annotations

import numpy as np
import pytest

from markmodell.hinder_oppningar import HARDGJORT, VATTEN
from sankgraf.avrinningsnat import berakna_avrinningsfalt
from sankgraf.fyllning import statisk_fyllning
from sankgraf.hierarki import bygg_sankgraf
from sankgraf.persistens import filtrera_persistens
from sankgraf.typer import HAV_NOD_ID, InstangtOmradeFel
from testsvit.k1_io import GeoTransformInfo


def _geo(hojd: int, bredd: int, pixel_m: float = 1.0) -> GeoTransformInfo:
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


def test_sluttande_plan_mot_oppen_recipient_python_och_rust_paritet() -> None:
    """Lutande plan mot öppen recipient stannar vid strandlinjen och uppfyller exakt volymbalans."""
    # Yttre byggnadsram hindrar att vatten rinner ut över yttre rasterranden — allt utflöde MÅSTE
    # gå genom den inre öppna recipienten i kolumn 8 (HAV_NOD_ID = -1).
    hojd, bredd = 10, 12
    geo = _geo(hojd, bredd, pixel_m=2.0)
    z = np.zeros((hojd, bredd), dtype=np.float32)
    slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    osak = np.full((hojd, bredd), 0.02, dtype=np.float32)

    # Ytterram = byggnad
    slag[0, :] = 9
    slag[-1, :] = 9
    slag[:, 0] = 9
    slag[:, -1] = 9

    # Plan mot kolumn 8 på vänster sida och högre vall på höger sida (kolumn 9-10)
    for c in range(1, 8):
        z[1:-1, c] = float(8 - c)  # 7.0 down to 1.0
    z[1:-1, 8] = 0.0  # öppen kanal
    slag[1:-1, 8] = VATTEN
    z[1:-1, 9] = 5.0
    z[1:-1, 10] = 6.0

    rec_mask = np.zeros((hojd, bredd), dtype=bool)
    rec_mask[1:-1, 8] = True

    graf_py = bygg_sankgraf(
        z, osak, slag, geo, recipient_mask=rec_mask, anvand_rust=False
    )
    graf_rs = bygg_sankgraf(
        z, osak, slag, geo, recipient_mask=rec_mask, anvand_rust=True
    )

    assert np.array_equal(graf_py.cell_till_nod, graf_rs.cell_till_nod)
    assert np.array_equal(
        graf_py.hav_till_recipient_mask, graf_rs.hav_till_recipient_mask
    )
    assert len(graf_py.noder) == len(graf_rs.noder) == 0  # rent dränerande plan

    # Recipientceller och landceller som rinner dit har HAV_NOD_ID och recipient-flagga.
    assert np.all(graf_py.cell_till_nod[1:-1, 1:11] == HAV_NOD_ID)
    assert graf_py.hav_till_recipient_mask is not None
    assert np.all(graf_py.hav_till_recipient_mask[1:-1, 1:11])

    res_py = statisk_fyllning(graf_py, 0.05)
    res_rs = statisk_fyllning(graf_rs, 0.05)
    assert res_py.volymfel_rel == pytest.approx(0.0, abs=1e-12)
    assert res_rs.volymfel_rel == pytest.approx(0.0, abs=1e-12)
    assert res_py.ut_recipient_m3 == pytest.approx(res_py.in_m3, rel=1e-12)
    assert res_py.ut_m3 == pytest.approx(res_py.ut_recipient_m3, rel=1e-12)
    assert res_py.ut_recipient_m3 == pytest.approx(res_rs.ut_recipient_m3, rel=1e-12)

    # Avrinningsfält: flödesvektorer stannar vid strandlinjen (flow_to == -1 på recipientceller),
    # och regn på kanalen ackumulerar inte in i nedströms land.
    aktiv = slag != 9
    flow_py, _ord_py, tillr_py = berakna_avrinningsfalt(
        z.astype(np.float64),
        aktiv,
        None,
        pixel_m=2.0,
        recipient_mask=rec_mask,
        anvand_rust=False,
    )
    flow_rs, _ord_rs, tillr_rs = berakna_avrinningsfalt(
        z.astype(np.float64),
        aktiv,
        None,
        pixel_m=2.0,
        recipient_mask=rec_mask,
        anvand_rust=True,
    )
    assert np.array_equal(flow_py, flow_rs)
    np.testing.assert_allclose(tillr_py, tillr_rs, rtol=1e-12, atol=1e-12)

    rec_flat = np.flatnonzero(rec_mask.ravel())
    assert np.all(flow_py[rec_flat] == -1)
    # Varje kanalsnittcell (kolumn 8) tar emot landavrinningen från väster (kol 1-7 = 28 m²)
    # och öster (kol 9-10 = 8 m²) = 36 m², med egen=0 och flow_to=-1 vid strandlinjen.
    tillr_2d = tillr_py.reshape(hojd, bredd)
    assert np.allclose(tillr_2d[1:-1, 8], 36.0)
    assert np.allclose(tillr_2d[2:-2, 9], 8.0)


def test_isolerad_smadamm_fylls_och_svammar_over() -> None:
    """En isolerad smådamm utan recipient bildar sluten sänka och svämmar över till recipient."""
    hojd, bredd = 9, 12
    geo = _geo(hojd, bredd, pixel_m=2.0)
    z = np.full((hojd, bredd), 5.0, dtype=np.float32)
    slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    osak = np.full((hojd, bredd), 0.02, dtype=np.float32)

    slag[0, :] = 9
    slag[-1, :] = 9
    slag[:, 0] = 9
    slag[:, -1] = 9

    # Isolerad smådamm i (3..5, 2..4) med plan vattenyta 2.0 m och tröskel 2.5 m mot kanalen
    z[1:-1, 1:8] = 3.0
    z[3:6, 2:5] = 2.0
    slag[3:6, 2:5] = VATTEN
    z[4, 5:8] = 2.5  # överfallspassage mot kanal i kolumn 8

    # Öppen recipient i kolumn 8
    z[1:-1, 8:10] = 0.0
    slag[1:-1, 8:10] = VATTEN
    z[1:-1, 10] = 6.0

    rec_mask = np.zeros((hojd, bredd), dtype=bool)
    rec_mask[1:-1, 8:10] = True  # bara huvudkanalen är recipient; dammen (3..5, 2..4) är False

    graf = bygg_sankgraf(z, osak, slag, geo, recipient_mask=rec_mask, anvand_rust=True)
    assert len(graf.noder) >= 1
    # Sänkan på smådammen har beräknad volym > 0 och mynnar i HAV (recipient)
    rot_noder = graf.rotnoder()
    assert rot_noder
    assert any(n.max_volym_m3 > 0.0 for n in rot_noder)
    assert all(graf.ut_till_recipient.get(n.nod_id, False) for n in rot_noder)

    # Litet regn stannar i dammen; stort regn svämmar över till öppen recipient med exakt balans.
    res_liten = statisk_fyllning(graf, 0.01)
    res_stor = statisk_fyllning(graf, 0.40)
    assert res_stor.ut_recipient_m3 > res_liten.ut_recipient_m3
    assert res_stor.ut_m3 == pytest.approx(res_stor.ut_recipient_m3, rel=1e-12)
    assert res_stor.volymfel_rel == pytest.approx(0.0, abs=1e-12)


def test_bitidentitet_utan_recipient_mask_och_innesluten_slutsanka() -> None:
    """`recipient_mask=None` ger bitidentisk graf; NaN-ring utan recipient ger InstangtOmradeFel."""
    hojd, bredd = 8, 8
    geo = _geo(hojd, bredd, pixel_m=1.0)
    z = np.full((hojd, bredd), 4.0, dtype=np.float32)
    z[3:5, 3:5] = 2.0
    slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    osak = np.full((hojd, bredd), 0.01, dtype=np.float32)

    g_py = bygg_sankgraf(z, osak, slag, geo, anvand_rust=False)
    g_rs = bygg_sankgraf(z, osak, slag, geo, anvand_rust=True)
    assert g_py.recipient_mask is None
    assert g_py.hav_till_recipient_mask is None
    assert g_py.ut_till_recipient == {}
    assert np.array_equal(g_py.cell_till_nod, g_rs.cell_till_nod)
    assert statisk_fyllning(g_py, 0.05).volymbalans() == statisk_fyllning(g_rs, 0.05).volymbalans()

    # Helt instängd gård bakom NaN-ring UTAN recipient måste fortfarande ge InstangtOmradeFel
    z_ingard = z.copy()
    z_ingard[1:7, 1:7] = np.nan
    z_ingard[2:6, 2:6] = 4.0
    slag_ingard = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    with pytest.raises(InstangtOmradeFel):
        bygg_sankgraf(z_ingard, osak, slag_ingard, geo, anvand_rust=False)
    with pytest.raises(InstangtOmradeFel):
        bygg_sankgraf(z_ingard, osak, slag_ingard, geo, anvand_rust=True)

    # Samma NaN-omringade gård MED en öppen recipientcell blir ett öppet område och lyckas
    rec_ingard = np.zeros((hojd, bredd), dtype=bool)
    rec_ingard[3, 3] = True
    slag_ingard[3, 3] = VATTEN
    g_oppen_gard = bygg_sankgraf(
        z_ingard, osak, slag_ingard, geo, recipient_mask=rec_ingard, anvand_rust=True
    )
    assert np.all(g_oppen_gard.cell_till_nod[2:6, 2:6] == HAV_NOD_ID)


def test_kaskad_utflode_genom_full_bassang_till_recipient() -> None:
    """Överflöde A -> full bassäng B -> recipient ger exakt ut_recipient_m3 == ut_m3."""
    hojd, bredd = 10, 12
    geo = _geo(hojd, bredd, pixel_m=1.0)
    z = np.full((hojd, bredd), 5.0, dtype=np.float32)
    slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    osak = np.full((hojd, bredd), 0.01, dtype=np.float32)

    # Ytterram = byggnad så ALL avrinning måste gå ut via öppen recipient (5, 10)
    slag[0, :] = 9
    slag[-1, :] = 9
    slag[:, 0] = 9
    slag[:, -1] = 9

    # Bassäng A (djup, col 2..3, rad 4..5, z=1.0) rinner över sadel vid (4,4) z=2.0 in i Bassäng B
    z[4:6, 2:4] = 1.0
    z[4, 4] = 2.0
    z[3, 4] = 4.5
    z[5, 4] = 4.5

    # Bassäng B (z=1.8) rinner över sadel vid (5,8) z=2.2 ut till öppen recipient vid (5,10)
    z[4:6, 5:8] = 1.8
    z[5, 8] = 2.2
    z[5, 9] = 1.0
    z[5, 10] = 0.0

    rec = np.zeros((hojd, bredd), dtype=bool)
    rec[5, 10] = True
    slag[5, 10] = VATTEN

    for anvand_rust in (False, True):
        g = bygg_sankgraf(z, osak, slag, geo, recipient_mask=rec, anvand_rust=anvand_rust)
        res = statisk_fyllning(g, 1.0)
        assert res.ut_m3 > 0.0
        assert res.ut_recipient_m3 == pytest.approx(res.ut_m3, rel=1e-12)
        assert res.volymbalans()["volymfel_rel"] < 1e-12

        # När persistensfilter klipper bort grundare bassäng (pers=0.4 m < 50*0.01) bevaras ut_rec
        g_filt = filtrera_persistens(g, faktor=50.0)
        res_filt = statisk_fyllning(g_filt, 1.0)
        assert res_filt.ut_m3 > 0.0
        assert res_filt.ut_recipient_m3 == pytest.approx(res_filt.ut_m3, rel=1e-12)
        assert res_filt.volymbalans()["volymfel_rel"] < 1e-12


def test_filtrera_persistens_flerstegs_rotkaskad_bevarar_ut_recipient() -> None:
    """A -> grund B -> C -> recipient med persistensfilter bevarar full ut_recipient_m3."""
    hojd, bredd = 9, 23
    geo = _geo(hojd, bredd, pixel_m=1.0)
    z = np.full((hojd, bredd), 6.0, dtype=np.float32)
    slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    osak = np.full((hojd, bredd), 0.04, dtype=np.float32)

    slag[0, :] = 9
    slag[-1, :] = 9
    slag[:, 0] = 9
    slag[:, -1] = 9

    # A (djup, bot=3.0, pers=0.50) -> tröskel 3.50 -> B (grund, bot=2.50, pers=0.05) ->
    # tröskel 2.55 -> C (bot=1.50, pers=0.30) -> tröskel 1.80 -> öppen recipient i kolumn 20..21.
    z[2:7, 2:6] = 3.0
    z[4, 6] = 3.50

    z[2:7, 7:12] = 2.50
    z[4, 12] = 2.55

    z[2:7, 13:18] = 1.50
    z[4, 18] = 1.80
    z[4, 19] = 1.0

    z[1:-1, 20:22] = 0.0
    slag[1:-1, 20:22] = VATTEN
    rec = np.zeros((hojd, bredd), dtype=bool)
    rec[1:-1, 20:22] = True

    for anvand_rust in (False, True):
        g = bygg_sankgraf(z, osak, slag, geo, recipient_mask=rec, anvand_rust=anvand_rust)
        assert len(g.noder) == 3
        res = statisk_fyllning(g, 2.0)
        assert res.ut_m3 > 0.0
        assert abs(res.ut_m3 - res.ut_recipient_m3) < 1e-12

        # faktor=2.0 klipper B (0.05 < 0.08) in i C (0.30 >= 0.08)
        g_f2 = filtrera_persistens(g, faktor=2.0)
        assert len(g_f2.noder) == 2
        res_f2 = statisk_fyllning(g_f2, 2.0)
        assert abs(res_f2.ut_m3 - res_f2.ut_recipient_m3) < 1e-12
        assert res_f2.volymbalans()["volymfel_rel"] < 1e-12

        # faktor=10.0 klipper B -> C, och sedan C (0.30 < 0.40) -> HAV_NOD_ID (A=0.50 kvar)
        g_f10 = filtrera_persistens(g, faktor=10.0)
        assert len(g_f10.noder) == 1
        assert g_f10.hav_till_recipient_mask is not None
        assert np.all(g_f10.hav_till_recipient_mask[2:7, 7:12])
        assert np.all(g_f10.hav_till_recipient_mask[2:7, 13:18])
        res_f10 = statisk_fyllning(g_f10, 2.0)
        assert res_f10.ut_m3 > 0.0
        assert abs(res_f10.ut_m3 - res_f10.ut_recipient_m3) < 1e-12
        assert res_f10.volymbalans()["volymfel_rel"] < 1e-12


def test_filtrera_persistens_sammansatt_syster_och_rot_bevarar_ut_recipient() -> None:
    """Sammansatt (A1 + grund A2 -> P) -> recipient med faktor=10.0 bevarar full ut_recipient_m3."""
    hojd, bredd = 9, 15
    geo = _geo(hojd, bredd, pixel_m=1.0)
    z = np.full((hojd, bredd), 6.0, dtype=np.float32)
    slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    osak = np.full((hojd, bredd), 0.08, dtype=np.float32)

    slag[0, :] = 9
    slag[-1, :] = 9
    slag[:, 0] = 9
    slag[:, -1] = 9

    # A1 (z=1.0) + grund A2 (z=1.47) möts i sadel 1.50 -> förälder P (överfall 1.60) -> recipient
    z[2:7, 2:5] = 1.00
    z[4, 5] = 1.50
    z[2:7, 6:9] = 1.47
    z[4, 9] = 1.60
    z[4, 10] = 0.80

    z[1:-1, 11:14] = 0.0
    slag[1:-1, 11:14] = VATTEN
    rec = np.zeros((hojd, bredd), dtype=bool)
    rec[1:-1, 11:14] = True

    for anvand_rust in (False, True):
        g = bygg_sankgraf(z, osak, slag, geo, recipient_mask=rec, anvand_rust=anvand_rust)
        assert len(g.noder) == 3
        res = statisk_fyllning(g, 2.0)
        assert abs(res.ut_m3 - res.ut_recipient_m3) < 1e-12

        # faktor=2.0 klipper bara A2 (0.03 < 0.16) in i A1 (0.60 >= 0.16)
        g_f2 = filtrera_persistens(g, faktor=2.0)
        assert len(g_f2.noder) == 1
        res_f2 = statisk_fyllning(g_f2, 2.0)
        assert abs(res_f2.ut_m3 - res_f2.ut_recipient_m3) < 1e-12
        assert res_f2.volymbalans()["volymfel_rel"] < 1e-12

        # faktor=10.0 klipper A2 -> A1 -> HAV_NOD_ID
        g_f10 = filtrera_persistens(g, faktor=10.0)
        assert len(g_f10.noder) == 0
        assert g_f10.hav_till_recipient_mask is not None
        assert np.all(g_f10.hav_till_recipient_mask[2:7, 6:9])
        res_f10 = statisk_fyllning(g_f10, 2.0)
        assert res_f10.ut_m3 > 0.0
        assert abs(res_f10.ut_m3 - res_f10.ut_recipient_m3) < 1e-12
        assert res_f10.volymbalans()["volymfel_rel"] < 1e-12

