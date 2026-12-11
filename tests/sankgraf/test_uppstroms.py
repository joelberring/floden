"""`sankgraf.uppstroms` (P1c): den skarvade sänkgrafen mot facit (hela fältet räknat på en gång).

Små påhittade fält. Facit är Flodens egen statiska fyllning (eller dynamik) av hela fältet; testerna
visar att projektrutan med de yttre sänkorna som noder ger samma djup i varje cell i rutan, också
när ett förslag i rutan ändrar nivån i en sänka utanför. Varje test bär en del av metoden
(se kommentaren vid testet); stryks den delen faller testet.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sankgraf.fyllning import statisk_fyllning
from sankgraf.hierarki import bygg_sankgraf
from sankgraf.uppstroms import (
    Forberakning,
    UppstromsFel,
    forbered,
    overforingar,
    skarva,
    skarva_med_utokning,
)
from testsvit.k1_io import GeoTransformInfo


def _geo(form: tuple[int, int], x0: float = 0.0, y1: float | None = None) -> GeoTransformInfo:
    return GeoTransformInfo(
        bredd=form[1], hojd=form[0], x_min=x0, y_max=float(form[0]) if y1 is None else y1,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )  # fmt: skip


def _graf(z: np.ndarray) -> Any:
    return bygg_sankgraf(
        z, np.zeros_like(z), np.ones(z.shape, dtype=np.uint8), _geo(z.shape), anvand_rust=False
    )


def _forb(tmp: Path, z0: np.ndarray, regn: float) -> Forberakning:
    g0 = _graf(z0)
    r0 = statisk_fyllning(g0, regn)
    forbered(g0, r0.nod_niva_rh2000, regn, tmp / "f", lagrat_m3=r0.lagrat_m3, anvand_rust=False)
    return Forberakning.las(tmp / "f")


def _metod(
    f: Forberakning, z1: np.ndarray, prc: tuple[int, int, int, int], regn: float,
    *, utoka: bool = False,
) -> tuple[Any, Any]:  # fmt: skip
    r0, r1, c0, c1 = f.bbox(prc)
    x0, _, _, y1 = f.xy(r0, r1, c0, c1)
    z = np.ascontiguousarray(z1[r0:r1, c0:c1])
    args = (f, prc, z, np.ones(z.shape, dtype=np.uint8), _geo(z.shape, x0, y1))
    if utoka:
        sk = skarva_med_utokning(*args, regn, anvand_rust=False)
    else:
        sk = skarva(*args, anvand_rust=False)
    res = statisk_fyllning(sk.graf, sk.regn_raster(regn), extra_lov_m3=sk.extra_lov_m3)
    return sk, res


def _fel(
    f: Forberakning, z1: np.ndarray, prc: tuple[int, int, int, int], res: Any
) -> np.ndarray:  # fmt: skip
    facit = statisk_fyllning(_graf(z1), f.meta["regn_m"])
    r0, _, c0, _ = f.bbox(prc)
    p0, p1, q0, q1 = prc
    d = np.asarray(res.djup_m)[p0 - r0 : p1 - r0, q0 - c0 : q1 - c0].astype(np.float64)
    return d - np.asarray(facit.djup_m)[p0:p1, q0:q1].astype(np.float64)


def _ranna(bredd: float, n: int = 400) -> np.ndarray:
    """Granskarens fält: en ränna söderut genom rutan med en damm söder om rutan."""
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    g = 23 + 0.15 * (262 - rr)
    dc = np.abs(cc - 200)
    lat = 0.3 * np.minimum(dc, bredd) - 0.3 * np.maximum(dc - bredd, 0)
    z = g + lat
    z = np.where(rr < 220, (23 + 0.15 * 42 + lat) - 0.15 * (220 - rr), z)
    damm = np.where(rr > 262, np.minimum(23 + 0.9 * (rr - 262), 26.0) + lat, z)
    damm = np.where(rr > 300, 26.0 - 0.1 * (rr - 300) + lat, damm)
    z = np.where(rr > 262, damm, z)
    return np.asarray(z + 0.0005 * np.sin(0.7 * cc + 1.3 * rr), dtype=np.float32)


def _dal(*, inre_skal: bool = False, efter_dammen: bool = False) -> np.ndarray:
    """En dal söderut: en skål U långt uppströms (rinner över mot rutan), en skål A strax söder
    om rutan, en damm vid rad 100-108. Valfritt en skål i rutan och en skål C efter dammen."""
    n = 120
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    z = 30 - 0.1 * rr + 0.6 * np.abs(cc - 60) + 0.0007 * np.sin(0.7 * cc + 1.3 * rr)
    for r_, c_, rad, d in ((8, 60, 6, 1.2), (76, 60, 4, 0.8)):
        z -= d * np.clip(1 - (np.hypot(rr - r_, cc - c_) / rad) ** 2, 0, None)
    if inre_skal:
        # En skål med vall runt om, helt i rutan: en egen rotsänka utan celler utanför rutan.
        avst = np.hypot(rr - 50, cc - 50)
        z += np.where((avst >= 4) & (avst < 6), 1.0, 0.0)
        z -= 0.5 * np.clip(1 - (avst / 4) ** 2, 0, None)
    damm = (rr >= 100) & (rr < 108)
    z = np.where(damm, np.maximum(z, 24.5 + 0.6 * np.abs(cc - 60)), z)
    if efter_dammen:
        z -= 1.0 * np.clip(1 - (np.hypot(rr - 114, cc - 60) / 4) ** 2, 0, None)
    return np.asarray(z, dtype=np.float32)


DAL_RUTA = (30, 70, 40, 80)


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("regn_m", [0.005, 0.05, 0.5])
def test_overforingarna_ger_fyllningens_magasin(seed: int, regn_m: float) -> None:
    rng = np.random.default_rng(seed)
    n = 40
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float64)
    z = (10.0 + 0.03 * (n - yy) + 0.4 * np.sin(xx / 3.1) * np.cos(yy / 2.7)
         + 0.05 * rng.random((n, n))).astype(np.float32)  # fmt: skip
    graf = _graf(z)
    res = statisk_fyllning(graf, regn_m)
    ct = np.asarray(graf.cell_till_nod).ravel()
    lov_in = np.bincount(ct[ct >= 0], minlength=max(graf.noder) + 1).astype(np.float64) * regn_m
    _, kvar = overforingar(graf, lov_in)
    assert kvar == pytest.approx(res.lagrat_m3, rel=1e-9, abs=1e-9)


@pytest.mark.parametrize("bredd", [45.0, 60.0])
def test_granskarens_ranna_forslag_hojer_dammen_utanfor(tmp_path: Path, bredd: float) -> None:
    """Förslaget breddar rännan i rutan så att dammen söder om rutan får mer vatten och dämmer
    tillbaka in i rutan (facit upp till 0,93-0,99 m). Bär: yttre löv som noder, cellerna i rutan
    som rinner ut kopplade till rätt yttre del, och ramen runt utsnittet (inget falskt utlopp)."""
    z0 = _ranna(15.0)
    z1 = z0.copy()
    z1[150:250, 150:250] = _ranna(bredd)[150:250, 150:250]
    f = _forb(tmp_path, z0, 0.06)
    sk, res = _metod(f, z1, (150, 250, 150, 250), 0.06)
    fel = _fel(f, z1, (150, 250, 150, 250), res)
    assert float(fel.min()) > -1e-4 and float(fel.max()) < 1e-4
    assert not sk.stangda


def test_dal_med_forslag_och_overfall_langt_uppstroms(tmp_path: Path) -> None:
    """Bär: överfall från en sänka långt uppströms (inte inkopplad) läggs på rätt yttre del, och
    överfall från sänkor med celler i rutan räknas inte två gånger."""
    z0 = _dal(inre_skal=True)
    z1 = z0.copy()
    z1[45:70, 55:65] -= 0.4
    f = _forb(tmp_path, z0, 0.04)
    sk, res = _metod(f, z1, DAL_RUTA, 0.04)
    fel = _fel(f, z1, DAL_RUTA, res)
    assert float(np.abs(fel).max()) < 1e-4
    assert sk.info["overfall_fran_sankor_langre_bort_m3"] > 10.0


def test_dal_dynamik(tmp_path: Path) -> None:
    """Bär: dynamikens avrinningsyta för de yttre noderna (`Skarvning.dynamik_graf`)."""
    from dynamik.handelsestyrd import kor_dynamik_handelsestyrd

    z0 = _dal()
    f = _forb(tmp_path, z0, 0.04)
    sk, _ = _metod(f, z0, DAL_RUTA, 0.04)
    tider, mm_h = [0.0, 3600.0], [40.0, 40.0]
    facit = kor_dynamik_handelsestyrd(_graf(z0), tider, mm_h).max_djup_m[30:70, 40:80]
    res = kor_dynamik_handelsestyrd(sk.dynamik_graf(sk.graf, 0.04), tider, mm_h)
    assert float(np.abs(res.max_djup_m[1:-1, 1:-1] - facit).max()) < 1e-4


def test_mottagare_nedstroms_ar_utlopp(tmp_path: Path) -> None:
    """Dammen rinner över till en sänka efter dammen. Bär: en mottagare nedströms är ett utlopp
    (dess tröskel ligger lägre), inte en stängd kant."""
    z0 = _dal(efter_dammen=True)
    f = _forb(tmp_path, z0, 0.1)
    sk, res = _metod(f, z0, DAL_RUTA, 0.1)
    assert sk.info["nedstroms_utlopp"] >= 1 and not sk.stangda
    assert float(np.abs(_fel(f, z0, DAL_RUTA, res)).max()) < 1e-4


def test_stangd_kant_varnar_och_kopplas_in_vid_behov(tmp_path: Path) -> None:
    """En mur tvärs över rutan dämmer dalen uppströms tills vattnet når skålen U (inte inkopplad).
    Utan inkoppling: stängd kant, mer vatten än facit (aldrig mindre) och varning. Med inkoppling
    vid behov: facit. Bär: delningen av yttre löv efter var flödet går in i rutan, stängd kant och
    inkopplingen."""
    z0 = _dal()
    z1 = z0.copy()
    z1[34:37, 40:80] += 6.0
    f = _forb(tmp_path, z0, 0.04)
    sk, res = _metod(f, z1, DAL_RUTA, 0.04)
    fel = _fel(f, z1, DAL_RUTA, res)
    assert sk.stangda
    assert float(fel.min()) > -1e-4 and float(fel.max()) > 0.1
    ef = sk.efter_fyllning(res.nod_volym_m3, res.ut_m3)
    assert ef["varningar"] and any(
        v["kvar_over_troskeln_m3"] > 1.0 for v in ef["matvarden"]["stangd_kant"].values()
    )
    sk2, res2 = _metod(f, z1, DAL_RUTA, 0.04, utoka=True)
    assert not sk2.stangda and sk2.info["inkopplade_vid_behov"]
    assert float(np.abs(_fel(f, z1, DAL_RUTA, res2)).max()) < 1e-4


def test_forberakning_pa_annan_markmodell_ger_fel(tmp_path: Path) -> None:
    """Bär: kontrollen av ringen runt rutan mot förberäkningen (granskarens förskjutna terräng)."""
    z0 = _dal()
    f = _forb(tmp_path, np.roll(z0, 3, axis=0), 0.04)
    with pytest.raises(UppstromsFel, match="annan markmodell"):
        _metod(f, z0, DAL_RUTA, 0.04)


def test_forberakningens_antaganden_kontrolleras(tmp_path: Path) -> None:
    f = _forb(tmp_path, _dal(), 0.04)
    assert f.meta["takvatten"] is False and len(f.meta["sha256_mark_z"]) == 64
    assert f.kontrollera(regn_m=0.04, takvatten=False, avtappning=False, cellstorlek_m=1.0) == []
    with pytest.raises(UppstromsFel, match="regnet"):
        f.kontrollera(regn_m=0.05, takvatten=False, avtappning=False, cellstorlek_m=1.0)
    with pytest.raises(UppstromsFel, match="takvatten"):
        f.kontrollera(regn_m=0.04, takvatten=True, avtappning=False, cellstorlek_m=1.0)
    with pytest.raises(UppstromsFel, match="cellstorleken"):
        f.kontrollera(regn_m=0.04, takvatten=False, avtappning=False, cellstorlek_m=2.0)
    noter = f.kontrollera(regn_m=0.04, takvatten=False, avtappning=True, cellstorlek_m=1.0)
    assert noter and "avtappning" in noter[0]
    with pytest.raises(UppstromsFel):
        Forberakning.las(tmp_path / "saknas")


def _platt_med_damm(n: int = 400) -> np.ndarray:
    """Granskarens fält (f): nästan plant, svagt lutande söderut, en damm U strax norr om rutan och
    en skål i rutan. Vatten från ytorna kring dammen rinner i nuläget genom rutan ut ur fältet."""
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    z = 25.0 + 0.0005 * np.sin(0.7 * cc + 1.3 * rr) - 0.002 * rr
    for r_, c_, rad, d in ((125, 200, 22, 1.0), (215, 200, 10, 0.6)):
        z -= d * np.clip(1 - (np.hypot(rr - r_, cc - c_) / rad) ** 2, 0, None)
    return np.asarray(z, dtype=np.float32)


@pytest.mark.parametrize("regn", [0.07, 0.1, 0.12])
def test_sankt_troskel_pa_kanten_fangar_vatten_som_forut_rann_genom_rutan(
    tmp_path: Path, regn: float
) -> None:
    """Granskarens fall (f): förslaget sänker rutans kant (0,5 m) nedanför dammen U. Vatten från
    ytorna kring U, som i nuläget rann genom rutan och ut ur fältet, fångas nu i diket.
    Bär: celler som i nuläget rinner ut ur geografin genom rutan blir yttre delar (före rättelsen
    −0,065 till −0,114 m, utan varning)."""
    z0 = _platt_med_damm()
    z1 = z0.copy()
    z1[150:154, 185:215] -= 0.5
    prc = (150, 250, 150, 250)
    f = _forb(tmp_path, z0, regn)
    _, res = _metod(f, z1, prc, regn, utoka=True)
    fel = _fel(f, z1, prc, res)
    assert float(fel.min()) > -1e-4 and float(fel.max()) < 1e-4


def _svep_falt(
    seed: int, n: int = 160
) -> tuple[np.ndarray, np.ndarray, tuple[int, int, int, int], float]:
    """Nedskalat slumpfält som i granskarens svep: lutning, brus, skålar, ett förslag i rutan."""
    rng = np.random.default_rng(seed)
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    lutning = float(rng.choice([0.0, 0.003, 0.01, 0.03]))
    z = 30 - lutning * rr + 0.001 * np.sin(0.7 * cc + 1.3 * rr) + rng.normal(0, 0.002, (n, n))
    for _ in range(8):
        r_, c_ = rng.uniform(8, n - 8, 2)
        rad, d = rng.uniform(4, 14), rng.uniform(0.3, 1.6)
        z -= d * np.clip(1 - (np.hypot(rr - r_, cc - c_) / rad) ** 2, 0, None)
    r0, c0 = (int(x) for x in rng.integers(30, n - 70, 2))
    prc = (r0, r0 + 40, c0, c0 + 40)
    z1 = z.copy()
    typ = int(rng.integers(0, 4))
    if typ == 0:
        a, b = (int(x) for x in rng.integers(0, 28, 2))
        z1[r0 + a : r0 + a + 12, c0 + b : c0 + b + 12] += rng.uniform(0.3, 1.5)
    elif typ == 1:
        a = int(rng.integers(0, 36))
        z1[r0 + a : r0 + a + 3, c0 : c0 + 40] -= rng.uniform(0.2, 0.8)
    elif typ == 2:
        a = int(rng.integers(2, 36))
        z1[r0 + a : r0 + a + 2, c0 : c0 + 40] += rng.uniform(0.5, 2.0)
    else:
        z1[r0 : r0 + 2, c0 : c0 + 40] -= rng.uniform(0.3, 1.0)
        z1[r0 + 38 : r0 + 40, c0 : c0 + 40] -= rng.uniform(0.3, 1.0)
    regn = float(rng.choice([0.04, 0.08, 0.15]))
    return z.astype(np.float32), z1.astype(np.float32), prc, regn


@pytest.mark.parametrize("seed", range(16))
def test_slumpsvep_aldrig_for_lite_vatten_utan_varning(tmp_path: Path, seed: int) -> None:
    """Granskarens svep, nedskalat: inget fält får ge mer än 0,05 m för lite vatten i någon cell
    utan att metoden varnar."""
    z0, z1, prc, regn = _svep_falt(seed)
    f = _forb(tmp_path, z0, regn)
    sk, res = _metod(f, z1, prc, regn, utoka=True)
    fel = _fel(f, z1, prc, res)
    varningar = sk.efter_fyllning(res.nod_volym_m3, res.ut_m3)["varningar"]
    assert float(fel.min()) > -0.05 or varningar


def test_for_stor_geografi_ger_tydligt_fel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Spärren före inläsningen: geografin större än gränsen ger fel som säger vad som behövs."""
    f = _forb(tmp_path, _dal(), 0.04)
    monkeypatch.setenv("FLODEN_MAX_UPPSTROMS_GEOGRAFI_CELLER", "10000")
    with pytest.raises(UppstromsFel, match="för stor för den här servern"):
        _metod(f, _dal(), DAL_RUTA, 0.04)
    monkeypatch.setenv("FLODEN_MAX_UPPSTROMS_GEOGRAFI_CELLER", "20000")
    _metod(f, _dal(), DAL_RUTA, 0.04)


def test_oppen_recipient_stoppar_flode_och_bevaras_genom_skarva(tmp_path: Path) -> None:
    """Öppen recipient (t.ex. kanal/älv) i `forbered` + `skarva` ska matcha full geografi."""
    n = 60
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    z = 12.0 - 0.05 * rr + 0.04 * np.abs(cc - 30)
    # Skapa en svacka norr om rutan + en öppen kanal genom södra kanten av rutan.
    z -= 0.7 * np.clip(1.0 - (np.hypot(rr - 15.0, cc - 30.0) / 5.0) ** 2, 0.0, None)
    z = z.astype(np.float32)
    rec = np.zeros((n, n), dtype=bool)
    rec[44:48, :] = True  # kanal
    prc = (20, 50, 15, 45)
    regn = 0.06
    geo = _geo(z.shape)
    g_full = bygg_sankgraf(
        z, np.zeros_like(z), np.ones(z.shape, dtype=np.uint8), geo,
        recipient_mask=rec, anvand_rust=False,
    )
    res_full = statisk_fyllning(g_full, regn)
    assert res_full.ut_recipient_m3 > 0.0

    forbered(
        g_full, res_full.nod_niva_rh2000, regn, tmp_path / "f_rec",
        lagrat_m3=res_full.lagrat_m3, recipient_mask=rec, anvand_rust=False,
    )
    f = Forberakning.las(tmp_path / "f_rec")
    assert f.recipient is not None
    r0, r1, c0, c1 = f.bbox(prc)
    x0, _, _, y1 = f.xy(r0, r1, c0, c1)
    sk = skarva_med_utokning(
        f, prc, np.ascontiguousarray(z[r0:r1, c0:c1]),
        np.ones((r1 - r0, c1 - c0), dtype=np.uint8), _geo((r1 - r0, c1 - c0), x0, y1), regn,
        recipient_mask=np.ascontiguousarray(rec[r0:r1, c0:c1]), anvand_rust=False,
    )
    res_sk = statisk_fyllning(sk.graf, sk.regn_raster(regn), extra_lov_m3=sk.extra_lov_m3)
    p0, p1, q0, q1 = prc
    djup_sk = np.asarray(res_sk.djup_m)[p0 - r0 : p1 - r0, q0 - c0 : q1 - c0]
    djup_full = np.asarray(res_full.djup_m)[p0:p1, q0:q1]
    assert float(np.max(np.abs(djup_sk - djup_full))) < 1e-4
    # Inget vatten får dämma/fyllas inne i recipientkanalen.
    assert float(djup_sk[rec[p0:p1, q0:q1]].max()) == 0.0


def test_yttre_brytlinjer_respekteras_utanfor_och_blandas_ej_med_inre(tmp_path: Path) -> None:
    """Yttre brytlinjer i `forbered` stoppar flöde utanför rutan oberoende av inre förslag."""
    from testsvit.k1_io import BrytlinjePost

    n = 60
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    z = (15.0 - 0.05 * rr + 0.04 * np.abs(cc - 30)).astype(np.float32)
    # Yttre mur (brytlinje) norr om rutan som leder bort vatten åt sidorna, + skål i rutan.
    z -= 0.8 * np.clip(1.0 - (np.hypot(rr - 35.0, cc - 30.0) / 5.0) ** 2, 0.0, None)
    bryt_yttre = (
        BrytlinjePost(typ="mur", hojd_m=1.5, koordinater=((10.0, 44.0), (50.0, 44.0))),
    )
    # Inre förslagsbrytlinje i rutan.
    bryt_inre = (
        BrytlinjePost(typ="mur", hojd_m=1.0, koordinater=((24.0, 28.0), (36.0, 28.0))),
    )
    prc = (20, 50, 15, 45)
    regn = 0.05
    geo = _geo(z.shape)
    g0 = bygg_sankgraf(
        z, np.zeros_like(z), np.ones(z.shape, dtype=np.uint8), geo,
        brytlinjer=bryt_yttre, anvand_rust=False,
    )
    r0_f = statisk_fyllning(g0, regn)
    forbered(
        g0, r0_f.nod_niva_rh2000, regn, tmp_path / "f_bryt",
        lagrat_m3=r0_f.lagrat_m3, brytlinjer=bryt_yttre, anvand_rust=False,
    )
    f = Forberakning.las(tmp_path / "f_bryt")
    assert len(f.brytlinjer) == 1

    # Facit: både yttre och inre brytlinjer i hela fältet.
    g_facit = bygg_sankgraf(
        z, np.zeros_like(z), np.ones(z.shape, dtype=np.uint8), geo,
        brytlinjer=(*bryt_yttre, *bryt_inre), anvand_rust=False,
    )
    res_facit = statisk_fyllning(g_facit, regn)

    r0, r1, c0, c1 = f.bbox(prc)
    x0, _, _, y1 = f.xy(r0, r1, c0, c1)
    sk = skarva_med_utokning(
        f, prc, np.ascontiguousarray(z[r0:r1, c0:c1]),
        np.ones((r1 - r0, c1 - c0), dtype=np.uint8), _geo((r1 - r0, c1 - c0), x0, y1), regn,
        brytlinjer=(*bryt_yttre, *bryt_inre), anvand_rust=False,
    )
    res_sk = statisk_fyllning(sk.graf, sk.regn_raster(regn), extra_lov_m3=sk.extra_lov_m3)
    p0, p1, q0, q1 = prc
    djup_sk = np.asarray(res_sk.djup_m)[p0 - r0 : p1 - r0, q0 - c0 : q1 - c0]
    djup_facit = np.asarray(res_facit.djup_m)[p0:p1, q0:q1]
    assert float(np.max(np.abs(djup_sk - djup_facit))) < 1e-4


def test_takvatten_korsar_projektruta_kant_noll_volymfel(tmp_path: Path) -> None:
    """Byggnad som korsar `projektruta`-kanten ger exakt 0,0 % volymfel mot full geografi."""
    from dataclasses import replace as dc_replace

    from dynamik.handelsestyrd import kor_dynamik_handelsestyrd
    from sankgraf.takvatten import TakPolygon, bygg_takvatten
    from sankgraf.typer import MARKSLAG_BYGGNAD

    n = 60
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    # Sluten skål som rymmer hela fältets regn (inkl. byggnaden på norra kanten av prc).
    z = (10.0 + 0.03 * ((rr - 32.0) ** 2 + (cc - 30.0) ** 2)).astype(np.float32)
    slag = np.ones((n, n), dtype=np.uint8)
    # Byggnad som korsar prc:s norra gräns (rad 20): rader 14..26 (12 x 8 m),
    # delvis i W (20..26), delvis i ringen (19) och delvis utanför bbox (14..18).
    slag[14:26, 26:34] = MARKSLAG_BYGGNAD
    z[14:26, 26:34] = 20.0
    tp = TakPolygon(
        byggnad_id="granshus_1",
        polygon=((26.0, 34.0), (34.0, 34.0), (34.0, 46.0), (26.0, 46.0)),
    )
    prc = (20, 48, 12, 48)
    regn = 0.05
    geo = _geo(z.shape)

    g_full = bygg_sankgraf(z, np.zeros_like(z), slag, geo, anvand_rust=False)
    tv_full = bygg_takvatten(
        g_full.mark_z, g_full.markslag, g_full.geo, byggnader=[tp], andel_ledning=0.0
    )
    g_full = dc_replace(g_full, takvatten=tv_full)
    res_full = statisk_fyllning(g_full, regn)

    forbered(
        g_full, res_full.nod_niva_rh2000, regn, tmp_path / "f_tak",
        lagrat_m3=res_full.lagrat_m3, anvand_rust=False,
    )
    f = Forberakning.las(tmp_path / "f_tak")
    assert f.tak_per_cell is not None

    r0, r1, c0, c1 = f.bbox(prc)
    x0, _, _, y1 = f.xy(r0, r1, c0, c1)
    geo_b = _geo((r1 - r0, c1 - c0), x0, y1)
    sk = skarva_med_utokning(
        f, prc, np.ascontiguousarray(z[r0:r1, c0:c1]), np.ascontiguousarray(slag[r0:r1, c0:c1]),
        geo_b, regn, anvand_rust=False,
    )
    tv_proj = bygg_takvatten(
        sk.graf.mark_z, sk.graf.markslag, sk.graf.geo, byggnader=[tp], andel_ledning=0.0
    )
    sk_med = sk.med_takvatten(tv_proj, regn)
    res_sk = statisk_fyllning(
        sk_med.graf, sk_med.regn_raster(regn), extra_lov_m3=sk_med.extra_lov_m3
    )

    # Exakt 0,0 % volymfel mot full geografi!
    rel_fel = abs(res_sk.in_m3 - res_full.in_m3) / res_full.in_m3
    assert rel_fel < 1e-6, f"Volymfel {rel_fel:.6%} mot full geografi"
    p0, p1, q0, q1 = prc
    d_sk = np.asarray(res_sk.djup_m)[p0 - r0 : p1 - r0, q0 - c0 : q1 - c0]
    d_full = np.asarray(res_full.djup_m)[p0:p1, q0:q1]
    assert abs(float(d_sk.sum()) - float(d_full.sum())) < 1e-3
    assert float(np.max(np.abs(d_sk - d_full))) < 1e-4

    # Samma volymbalans gäller även i dynamiken!
    dyn_full = kor_dynamik_handelsestyrd(g_full, [0.0, 3600.0], [50.0, 50.0])
    dyn_sk = kor_dynamik_handelsestyrd(
        sk_med.dynamik_graf(sk_med.graf, regn), [0.0, 3600.0], [50.0, 50.0]
    )
    assert abs(dyn_sk.in_m3 - dyn_full.in_m3) / dyn_full.in_m3 < 1e-6


def test_k1_integritetskontroll_direkt_i_skarva(tmp_path: Path) -> None:
    """`skarva` kräver `k1_rotter` (eller `tillat_okontrollerad_k1=True`) vid K1-summor."""
    from testsvit.k1_io import skriv_geotiff

    z = _dal()
    g0 = _graf(z)
    r0_f = statisk_fyllning(g0, 0.04)
    k1 = tmp_path / "k1"
    rm = k1 / "mm_0_0"
    rm.mkdir(parents=True)
    skriv_geotiff(rm / "mark.tif", z, x_min=0.0, y_max=float(z.shape[0]), pixelstorlek=1.0)
    from sankgraf.uppstroms import k1_kontrollsummor_for_mapp

    summor = k1_kontrollsummor_for_mapp(k1)
    forbered(
        g0, r0_f.nod_niva_rh2000, 0.04, tmp_path / "f_k1",
        lagrat_m3=r0_f.lagrat_m3, k1_kontrollsummor=summor, anvand_rust=False,
    )
    f = Forberakning.las(tmp_path / "f_k1")
    r0, r1, c0, c1 = f.bbox(DAL_RUTA)
    x0, _, _, y1 = f.xy(r0, r1, c0, c1)
    zb = np.ascontiguousarray(z[r0:r1, c0:c1])
    ms = np.ones(zb.shape, dtype=np.uint8)
    gb = _geo(zb.shape, x0, y1)
    with pytest.raises(UppstromsFel, match="k1_rotter"):
        skarva(f, DAL_RUTA, zb, ms, gb, anvand_rust=False)
    sk = skarva(f, DAL_RUTA, zb, ms, gb, anvand_rust=False, tillat_okontrollerad_k1=True)
    assert sk.graf.noder


def test_arbetare_krok_over_12m_celler(tmp_path: Path) -> None:
    """Över `STANDARD_MAX_GEOGRAFI_CELLER` krävs arbetare; öppna geografier köas till `JobbKo`."""
    from drift.jobbko import JobbKo
    from sankgraf.uppstroms import (
        STANDARD_MAX_GEOGRAFI_CELLER,
        forbered_geografi_eller_koa,
        uppstroms_forberakning_kraver_arbetare,
    )
    from testsvit.k1_io import skriv_geotiff

    assert not uppstroms_forberakning_kraver_arbetare(STANDARD_MAX_GEOGRAFI_CELLER)
    assert uppstroms_forberakning_kraver_arbetare(STANDARD_MAX_GEOGRAFI_CELLER + 1)

    k1 = tmp_path / "k1"
    rm = k1 / "mm_0_0"
    rm.mkdir(parents=True)
    z = _dal()
    skriv_geotiff(rm / "mark.tif", z, x_min=0.0, y_max=float(z.shape[0]), pixelstorlek=1.0)
    skriv_geotiff(
        rm / "markslag.tif", np.ones(z.shape, dtype=np.uint8),
        x_min=0.0, y_max=float(z.shape[0]), pixelstorlek=1.0,
    )

    # Utan aktiverad arbetare -> tydligt svenskt fel.
    with pytest.raises(UppstromsFel, match="kan inte förberäknas på basservern"):
        forbered_geografi_eller_koa(
            k1, tmp_path / "ut1", regn_m=0.04, takvatten=False,
            arbetare_aktiv=False, antal_celler_overstyr=STANDARD_MAX_GEOGRAFI_CELLER + 1,
        )

    ko = JobbKo(tmp_path / "jobbko.sqlite")
    ko.satt_kvot("org1", max_aktiva_jobb=5, manadsbudget_sek=100.0)
    # Stängd geografi får aldrig skickas till arbetaren.
    with pytest.raises(UppstromsFel, match="dataklassen"):
        forbered_geografi_eller_koa(
            k1, tmp_path / "ut2", regn_m=0.04, takvatten=False,
            jobbko=ko, arbetare_aktiv=True, org_id="org1", dataklass="internt",
            antal_celler_overstyr=STANDARD_MAX_GEOGRAFI_CELLER + 1,
        )

    # Öppen geografi > 12M celler köas som batch-uppdrag `uppstroms_forberakning`.
    res = forbered_geografi_eller_koa(
        k1, tmp_path / "ut3", regn_m=0.04, takvatten=False,
        jobbko=ko, arbetare_aktiv=True, org_id="org1", geografi_id="gbg-test",
        dataklass="oppet", antal_celler_overstyr=STANDARD_MAX_GEOGRAFI_CELLER + 1,
    )
    assert res["status"] == "ko"
    assert res["nyttolast"]["uppdrag"] == "uppstroms_forberakning"
    jobb_post = ko.hamta_jobb(res["jobb_id"])
    assert jobb_post is not None and jobb_post.typ == "batch"

    # Liten geografi (<= 12M celler) körs direkt lokalt och skapar K52.
    lokal = forbered_geografi_eller_koa(
        k1, tmp_path / "ut4", regn_m=0.04, takvatten=False, anvand_rust=False,
    )
    assert lokal["status"] == "klar"
    assert (tmp_path / "ut4" / "meta.json").is_file()


def test_kontrollera_takvatten_andel_ledning_mismatch(tmp_path: Path) -> None:
    """K52 regel 2: avvikande `takvatten_andel_ledning` med `takvatten=True` ger `UppstromsFel`."""
    from dataclasses import replace as dc_replace

    from sankgraf.takvatten import bygg_takvatten
    from sankgraf.typer import MARKSLAG_BYGGNAD

    z = _dal()
    slag = np.ones(z.shape, dtype=np.uint8)
    slag[14:18, 14:18] = MARKSLAG_BYGGNAD
    z[14:18, 14:18] = 35.0
    g0 = bygg_sankgraf(z, np.zeros_like(z), slag, _geo(z.shape), anvand_rust=False)
    tv = bygg_takvatten(g0.mark_z, g0.markslag, g0.geo, andel_ledning=0.0)
    g0 = dc_replace(g0, takvatten=tv)
    r0 = statisk_fyllning(g0, 0.04)
    forbered(
        g0, r0.nod_niva_rh2000, 0.04, tmp_path / "f_led",
        lagrat_m3=r0.lagrat_m3, anvand_rust=False,
    )
    f = Forberakning.las(tmp_path / "f_led")

    # Samma andel eller takvatten=False godtas.
    f.kontrollera(
        regn_m=0.04, takvatten=True, avtappning=False,
        cellstorlek_m=1.0, takvatten_andel_ledning=0.0,
    )
    f.kontrollera(
        regn_m=0.04, takvatten=False, avtappning=False,
        cellstorlek_m=1.0, takvatten_andel_ledning=0.25,
    )
    # Avvikande andel när takvatten=True måste stoppas.
    with pytest.raises(UppstromsFel, match="takvatten_andel_ledning"):
        f.kontrollera(
            regn_m=0.04,
            takvatten=True,
            avtappning=False,
            cellstorlek_m=1.0,
            takvatten_andel_ledning=0.25,
        )


def test_takvatten_fall_a_b_c_exakt_volym(tmp_path: Path) -> None:
    """Fall A, B och C (inkl. andel_ledning) har <1e-6 relativt volymfel mot full geografi."""
    from dataclasses import replace as dc_replace

    from sankgraf.takvatten import bygg_takvatten
    from sankgraf.typer import MARKSLAG_BYGGNAD

    n = 60
    rr, cc = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5, indexing="ij")
    z_base = (10.0 + 0.03 * ((rr - 32.0) ** 2 + (cc - 30.0) ** 2)).astype(np.float32)
    regn = 0.05
    prc = (20, 48, 12, 48)
    geo_full = _geo(z_base.shape)

    def _kor_fall(
        namn: str,
        slag0: np.ndarray,
        z0: np.ndarray,
        slag1: np.ndarray,
        z1: np.ndarray,
        *,
        andel_ledning: float = 0.0,
    ) -> None:
        g0 = bygg_sankgraf(z0, np.zeros_like(z0), slag0, geo_full, anvand_rust=False)
        g0 = dc_replace(
            g0,
            takvatten=bygg_takvatten(
                g0.mark_z, g0.markslag, g0.geo, andel_ledning=andel_ledning
            ),
        )
        r0_f = statisk_fyllning(g0, regn)
        forbered(
            g0, r0_f.nod_niva_rh2000, regn, tmp_path / f"f_{namn}",
            lagrat_m3=r0_f.lagrat_m3, anvand_rust=False,
        )
        f = Forberakning.las(tmp_path / f"f_{namn}")

        g_full = bygg_sankgraf(z1, np.zeros_like(z1), slag1, geo_full, anvand_rust=False)
        g_full = dc_replace(
            g_full,
            takvatten=bygg_takvatten(
                g_full.mark_z, g_full.markslag, g_full.geo, andel_ledning=andel_ledning
            ),
        )
        res_full = statisk_fyllning(g_full, regn)

        r0, r1, c0, c1 = f.bbox(prc)
        x0, _, _, y1 = f.xy(r0, r1, c0, c1)
        sk = skarva_med_utokning(
            f,
            prc,
            np.ascontiguousarray(z1[r0:r1, c0:c1]),
            np.ascontiguousarray(slag1[r0:r1, c0:c1]),
            _geo((r1 - r0, c1 - c0), x0, y1),
            regn,
            anvand_rust=False,
        )
        tv_sk = bygg_takvatten(
            sk.graf.mark_z, sk.graf.markslag, sk.graf.geo, andel_ledning=andel_ledning
        )
        sk_med = sk.med_takvatten(tv_sk, regn)
        res_sk = statisk_fyllning(
            sk_med.graf, sk_med.regn_raster(regn), extra_lov_m3=sk_med.extra_lov_m3
        )
        rel_fel = abs(res_sk.in_m3 - res_full.in_m3) / res_full.in_m3
        assert rel_fel < 1e-6, f"{namn}: rel_fel={rel_fel}"
        p0, p1, q0, q1 = prc
        d_sk = np.asarray(res_sk.djup_m)[p0 - r0 : p1 - r0, q0 - c0 : q1 - c0]
        d_full = np.asarray(res_full.djup_m)[p0:p1, q0:q1]
        assert float(np.max(np.abs(d_sk - d_full))) < 1e-3

    # Fall A: oförändrad gränsbyggnad bredvid sänkt mark i W (oforandrad[g] == False).
    slagA = np.ones((n, n), dtype=np.uint8)
    slagA[18:23, 26:34] = MARKSLAG_BYGGNAD
    zA0 = z_base.copy()
    zA0[18:23, 26:34] = 20.0
    zA1 = zA0.copy()
    zA1[23, 26:34] -= 0.5
    _kor_fall("A", slagA, zA0, slagA, zA1)

    # Fall B: oförändrad gränsbyggnad (18:22) nära riven inre byggnad (23:25).
    slagB0 = np.ones((n, n), dtype=np.uint8)
    slagB0[18:22, 26:34] = MARKSLAG_BYGGNAD
    slagB0[23:25, 26:34] = MARKSLAG_BYGGNAD
    zB0 = z_base.copy()
    zB0[18:22, 26:34] = 20.0
    zB0[23:25, 26:34] = 20.0
    slagB1 = np.ones((n, n), dtype=np.uint8)
    slagB1[18:22, 26:34] = MARKSLAG_BYGGNAD
    zB1 = z_base.copy()
    zB1[18:22, 26:34] = 20.0
    _kor_fall("B", slagB0, zB0, slagB1, zB1)

    # Fall C: gränsbyggnad 15:20 förlängd över ring in i W till 15:22 (med andel_ledning).
    slagC0 = np.ones((n, n), dtype=np.uint8)
    slagC0[15:20, 26:34] = MARKSLAG_BYGGNAD
    zC0 = z_base.copy()
    zC0[15:20, 26:34] = 20.0
    slagC1 = np.ones((n, n), dtype=np.uint8)
    slagC1[15:22, 26:34] = MARKSLAG_BYGGNAD
    zC1 = z_base.copy()
    zC1[15:22, 26:34] = 20.0
    _kor_fall("C", slagC0, zC0, slagC1, zC1, andel_ledning=0.25)
