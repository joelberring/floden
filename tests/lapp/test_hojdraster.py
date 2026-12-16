"""Bearbetad terräng i ett förslag (`lapp.hojdraster`, K9 `markhojd.terrang`): kända svar."""

from __future__ import annotations

import numpy as np
import pytest

from karna.k9_till_k1 import k9_till_lapp, markhojd_till_hojdyta
from karna.scenario import Andring, Planscenario, ScenarioFel
from lapp.hojdraster import (
    FORMAT_HOJDRASTER,
    avkoda_hojdraster,
    forbered_terrang,
    koda_hojdraster,
    sampla,
)
from lapp.kontrakt import HojdYta, LappFel, ProjektLapp
from lapp.tillampa import tillampa_lapp
from sankgraf.skarvkontroll import kontrollera_skarvar
from testsvit.k1_io import GeoTransformInfo

DX = 0.5
N = 160  # 80 × 80 m
GEO = GeoTransformInfo(
    bredd=N, hojd=N, x_min=0.0, y_max=N * DX, pixelstorlek_x=DX, pixelstorlek_y=DX,
    epsg=3011, dtype="float32",
)  # fmt: skip
OSAK = np.full((N, N), 0.1, dtype=np.float32)
SLAG = np.full((N, N), 4, dtype=np.uint8)
FYRKANT = ((20.0, 20.0), (60.0, 20.0), (60.0, 60.0), (20.0, 60.0))


def _xy(dx: float = DX, n: int = N) -> tuple[np.ndarray, np.ndarray]:
    x = (np.arange(n) + 0.5) * dx
    y = n * dx - (np.arange(n) + 0.5) * dx
    return np.meshgrid(x, y)


def _bas() -> np.ndarray:
    """Plan som faller mot söder, 2 cm per meter."""
    _, y = _xy()
    return (10.0 + 0.02 * y).astype(np.float32)


def _terrang(fn, skarv_m: float = 0.0, dx: float = 1.0) -> dict:  # type: ignore[no-untyped-def]
    n = int(80 / dx)
    x, y = _xy(dx, n)
    d = koda_hojdraster(fn(x, y), (dx, 0.0, 0.0, 0.0, -dx, 80.0))
    d["skarv_m"] = skarv_m
    return d


def _kor(yta: HojdYta, z0: np.ndarray, slag: np.ndarray = SLAG):  # type: ignore[no-untyped-def]
    lapp = ProjektLapp(lapp_id="t", bas_recept=("x",), hojdytor=(yta,))
    return tillampa_lapp(z0, OSAK, slag, GEO, lapp, bas_recept_sha256="x", sektioner={})


def test_kodning_rundtur_millimeter_och_saknade_celler() -> None:
    rng = np.random.default_rng(1)
    z = 15.0 + rng.random((40, 50)) * 30.0
    z[3, 4] = np.nan
    d = koda_hojdraster(z, (2.0, 0.0, 100.0, 0.0, -2.0, 500.0))
    assert d["format"] == FORMAT_HOJDRASTER
    ut, t = avkoda_hojdraster(d)
    assert t == (2.0, 0.0, 100.0, 0.0, -2.0, 500.0)
    assert np.isnan(ut[3, 4])
    fin = np.isfinite(z)
    assert d["typ"] == "u2" and d["skala_m"] == 0.001
    assert np.max(np.abs(ut[fin] - z[fin])) <= 0.0005 + 1e-5
    # Bilinjär sampling i cellmitt ger cellens värde; utanför NaN.
    assert sampla(d, np.array([101.0]), np.array([499.0]))[0] == pytest.approx(ut[0, 0])
    assert np.isnan(sampla(d, np.array([50.0]), np.array([499.0]))[0])
    with pytest.raises(LappFel):
        avkoda_hojdraster({**d, "data": "inte base64!"})
    # Större spann än 65,5 m kodas som uint32, fortfarande i millimeter.
    z_stor = np.array([[0.0, 700.0], [np.nan, 123.4567]])
    stor = koda_hojdraster(z_stor, (1.0, 0.0, 0.0, 0.0, -1.0, 2.0))
    assert stor["typ"] == "u4"
    z4, _ = avkoda_hojdraster(stor)
    assert z4[0, 1] == pytest.approx(700.0, abs=1e-3)
    assert z4[1, 1] == pytest.approx(123.457, abs=1e-3)
    assert np.isnan(z4[1, 0])
    with pytest.raises(LappFel):
        avkoda_hojdraster({**stor, "typ": "u8"})


def test_forbered_terrang_samplar_fyller_hal_och_ger_kant() -> None:
    dx = 0.5
    x, y = _xy(dx, 200)  # 100 × 100 m
    z = 20.0 + 0.01 * x
    utanfor = (x < 10) | (x > 90) | (y < 10) | (y > 90)
    z[utanfor] = np.nan
    z[(x > 40) & (x < 50) & (y > 40) & (y < 50)] = np.nan  # hål under ett hus
    z[(x < 3) & (y < 3)] = 25.0  # ett litet löst flak tas bort
    f = forbered_terrang(z, (dx, 0.0, 0.0, 0.0, -dx, 100.0), cellstorlek_m=2.0)
    ut, t = avkoda_hojdraster(f.terrang)
    assert t[0] == 2.0 and ut.shape == (50, 50)
    assert f.fyllda_celler == 25  # 10 × 10 m hål i 2 m-celler
    assert np.isfinite(ut[22, 22])  # mitt i hålet
    assert np.isnan(ut[49, 0])  # flaket i hörnet är borta
    # Kanten ligger en halv cell innanför 10..90 m.
    xs = [p[0] for p in f.polygon]
    assert min(xs) == pytest.approx(11.0, abs=1e-6) and max(xs) == pytest.approx(89.0, abs=1e-6)
    assert f.area_m2 == pytest.approx(78.0 * 78.0, rel=1e-6)


def test_terrang_ersatter_marken_inne_och_mots_basen_utan_kant() -> None:
    bas = _bas()
    # Terrängen är basen plus 0,5 m (t.ex. en uppfylld gård).
    terr = _terrang(lambda x, y: 10.0 + 0.02 * y + 0.5, skarv_m=5.0)
    res = _kor(HojdYta(yta_id="t", polygon=FYRKANT, terrang=terr), bas)
    x, y = _xy()
    d = np.minimum.reduce([x - 20, 60 - x, y - 20, 60 - y])
    djupt = d > 5.0 + DX
    assert np.max(np.abs(res.mark_z[djupt] - (bas[djupt] + 0.5))) < 0.006
    # I skarven växer tillskottet linjärt från 0 vid kanten till 0,5 m på 5 m.
    skarv = (d > 0) & (d < 5.0)
    forv = bas[skarv] + 0.5 * d[skarv] / 5.0
    assert np.max(np.abs(res.mark_z[skarv] - forv)) < 0.01
    # Utanför ändras inget, och markslaget är kvar.
    assert np.array_equal(res.mark_z[d < 0], bas[d < 0])
    assert np.array_equal(res.markslag, SLAG)
    # Inget hopp större än lutningen ger (0,02 · 0,5 m) plus skarvens (0,5 / 5 · 0,5 m).
    assert np.max(np.abs(np.diff(res.mark_z.astype(np.float64), axis=1))) < 0.07


def test_terrang_behaller_befintliga_hus() -> None:
    slag = SLAG.copy()
    slag[60:80, 60:80] = 9  # hus mitt i ytan
    bas = _bas()
    bas[60:80, 60:80] = 30.0
    terr = _terrang(lambda x, y: np.full(x.shape, 12.0), skarv_m=2.0)
    res = _kor(HojdYta(yta_id="t", polygon=FYRKANT, terrang=terr), bas, slag)
    assert np.array_equal(res.mark_z[60:80, 60:80], bas[60:80, 60:80])
    assert res.mark_z[50, 50] == pytest.approx(12.0, abs=0.006)


def test_skarven_ger_ingen_ny_sanka_dar_hard_kant_ger_det() -> None:
    """En terräng som ligger 10 cm under basen (t.ex. fel Z i modellen) på en sluttning: den
    hårda kanten blir en tröskel nedströms där vatten blir stående; en skarv på 10 m gör det
    inte."""
    bas = _bas()

    def lagre(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        return 10.0 + 0.02 * y - 0.10

    def kontroll(skarv_m: float):  # type: ignore[no-untyped-def]
        yta = HojdYta(yta_id="t", polygon=FYRKANT, terrang=_terrang(lagre, skarv_m))
        res = _kor(yta, bas)
        mask = np.zeros(bas.shape, dtype=bool)
        mask[40:120, 40:120] = True
        return kontrollera_skarvar(bas, res.mark_z, SLAG, OSAK, GEO, mask)

    hard = kontroll(0.0)
    assert hard.fynd, "en hård kant 10 cm under basen ska ge en sänka vid södra kanten"
    assert max(f.storsta_djup_m for f in hard.fynd) == pytest.approx(0.10, abs=0.02)
    mjuk = kontroll(10.0)
    assert not mjuk.fynd


def test_k9_markhojd_med_terrang_till_k3_och_nyckel() -> None:
    terr = _terrang(lambda x, y: 12.0 + 0.0 * x, skarv_m=3.0)
    ring = [list(p) for p in FYRKANT] + [list(FYRKANT[0])]
    a = Andring("markhojd", "terr1", {"type": "Polygon", "coordinates": [ring]}, {"terrang": terr})
    yta = markhojd_till_hojdyta(a)
    assert yta.terrang is not None and yta.terrang["skarv_m"] == 3.0
    assert HojdYta.fran_dict(yta.till_dict()) == yta
    lapp1 = k9_till_lapp([a], Planscenario("s", ("b",), (a,)))
    terr2 = _terrang(lambda x, y: 12.5 + 0.0 * x, skarv_m=3.0)
    a2 = Andring("markhojd", "terr1", a.geometri, {"terrang": terr2})
    lapp2 = k9_till_lapp([a2], Planscenario("s", ("b",), (a2,)))
    assert lapp1.till_dict() != lapp2.till_dict()  # terrängen ingår i lappen och dess nyckel
    with pytest.raises(ScenarioFel, match="exakt en"):
        markhojd_till_hojdyta(
            Andring("markhojd", "x", a.geometri, {"terrang": terr, "niva_rh2000": 3.0})
        )
    with pytest.raises(ScenarioFel, match="slänt"):
        markhojd_till_hojdyta(
            Andring("markhojd", "x", a.geometri, {"terrang": terr, "slant": {"bredd_m": 2}})
        )
    with pytest.raises(ScenarioFel, match="skarv_m"):
        markhojd_till_hojdyta(
            Andring("markhojd", "x", a.geometri, {"terrang": {**terr, "skarv_m": -1}})
        )
