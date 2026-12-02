"""Regressionstester för NMD-komplettering av öppna recipienter (`_komplettera_nmd_recipienter`).

Verifierar att stora öppna vattenytor ur NMD (t.ex. Göta älv utan strandlinjekluster i baskartan)
klassas som öppna recipienter (`recipient_mask == True` -> `HAV_NOD_ID`) så att rinnstråk stannar
vid strandlinjen i stället för att ringla inne i älven, medan isolerade smådammar förblir stängda.
"""

from __future__ import annotations

import numpy as np

from geografi.stadsbatch import _komplettera_nmd_recipienter
from markmodell.hinder_oppningar import VATTEN
from markmodell.rutnat import Ruta
from sankgraf.avrinningsnat import avrinningsnat
from sankgraf.hierarki import bygg_sankgraf
from testsvit.k1_io import GeoTransformInfo


def _ruta(e0: float = 0.0, n0: float = 0.0, sida: float = 100.0, px: float = 1.0) -> Ruta:
    return Ruta(
        e_min_m=e0,
        n_min_m=n0,
        storlek_m=sida,
        overlapp_m=0.0,
        upplosning_m=px,
    )


def test_komplettera_nmd_recipienter_stort_vattendrag_vs_liten_damm() -> None:
    """Stort NMD-vattendrag (>= 2 500 m²) blir öppen recipient; liten damm förblir False."""
    ruta = _ruta(0.0, 0.0, 100.0, 1.0)
    slag = np.ones((100, 100), dtype=np.uint8)
    # Stor älv: 40 × 100 m = 4 000 m² (>= 2 500 m²) på norra delen (rader 0..39)
    slag[0:40, :] = VATTEN
    # Isolerad liten damm: 20 × 20 m = 400 m² (< 2 500 m²) mitt i landområdet (rader 60..79)
    slag[60:80, 40:60] = VATTEN

    rec = _komplettera_nmd_recipienter(
        slag,
        None,
        ruta=ruta,
        recipient_min_yta_m2=2_500.0,
        ytter_bbox_3011=(-1000.0, -1000.0, 1000.0, 1000.0),
    )
    assert rec is not None
    assert bool(np.all(rec[0:40, :]))
    assert not bool(np.any(rec[60:80, 40:60]))
    assert not bool(np.any(rec[slag != VATTEN]))


def test_komplettera_nmd_recipienter_ansluten_och_ytterrand() -> None:
    """NMD-vatten som ansluter till befintlig recipient eller når domänrand blir öppen recipient."""
    ruta = _ruta(0.0, 0.0, 100.0, 1.0)
    slag = np.ones((100, 100), dtype=np.uint8)
    # Mindre vattenyta (400 m²) ansluten till befintlig recipientpixel
    slag[10:30, 10:30] = VATTEN
    befintlig = np.zeros((100, 100), dtype=bool)
    befintlig[10, 10] = True
    # Mindre vattenyta (200 m²) som berör domänens västra ytterrand (kolumn 0)
    slag[50:70, 0:10] = VATTEN
    # Isolerad liten damm (100 m²) mitt i rutan
    slag[75:85, 75:85] = VATTEN

    rec = _komplettera_nmd_recipienter(
        slag,
        befintlig,
        ruta=ruta,
        recipient_min_yta_m2=2_500.0,
        ytter_bbox_3011=(0.0, -500.0, 1000.0, 500.0),
    )
    assert rec is not None
    assert bool(np.all(rec[10:30, 10:30]))
    assert bool(np.all(rec[50:70, 0:10]))
    assert not bool(np.any(rec[75:85, 75:85]))


def test_rinnstrak_stannar_vid_nmd_alv_strandlinje() -> None:
    """Slut-till-slut: NMD-älv som recipient ger noll rinnstråkssegment inne i älven."""
    h, w = 80, 80
    ruta = _ruta(1000.0, 2000.0, 80.0, 1.0)
    geo = GeoTransformInfo(
        bredd=w,
        hojd=h,
        x_min=1000.0,
        y_max=2080.0,
        pixelstorlek_x=1.0,
        pixelstorlek_y=1.0,
        epsg=3011,
        dtype="float32",
    )
    # Land i söder (rader 40..79) sluttar ned mot älven i norr (rader 0..39, 3 200 m²)
    rr, cc = np.indices((h, w), dtype=np.float32)
    z = np.where(rr >= 40, 2.0 + 0.08 * (rr - 40) + 0.002 * np.abs(cc - 40), 0.1).astype(
        np.float32
    )
    # Lite brus inne i älven som UTAN recipient_mask skulle skapa falska rinnstråk inne i älven
    z[0:40, :] += (0.01 * np.sin(cc[0:40, :] * 0.25) + 0.002 * rr[0:40, :]).astype(np.float32)
    slag = np.ones((h, w), dtype=np.uint8)
    slag[0:40, :] = VATTEN
    osak = np.full((h, w), 0.02, dtype=np.float32)

    rec = _komplettera_nmd_recipienter(slag, None, ruta=ruta, recipient_min_yta_m2=2_500.0)
    assert rec is not None and int(np.count_nonzero(rec)) == 40 * 80

    graf = bygg_sankgraf(z, osak, slag, geo, recipient_mask=rec)
    strak_lista = avrinningsnat(graf, min_yta_m2=20.0)

    assert len(strak_lista) > 0
    # Inget rinnstråk får gå in i NMD-älven (y > 2041.0, d.v.s. rad < 39)
    for strak in strak_lista:
        for _x, y in strak.koordinater:
            assert y <= 2041.5, f"Rinnstråk gick in i NMD-älven (y={y:.2f} > 2041.5)"
