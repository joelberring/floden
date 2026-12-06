"""Åtgärdsplan 3.1 (L1, K7, T1): skuggmaskens före/efter-jämförelse och kontrollen vid inläsning.

1. Ett ritat förslag med sol vid klockslag (`dagsljus.skuggmask_vid_klockslag`, jämförelsen
   `utdata = "skuggmask"`) föll med `JamforFel: Jämförelse stöder bara GeoTIFF, 'skuggmask' är
   skuggmask.npy.` efter att alla jobb räknats. Nu jämförs antalet valda klockslag med sol per cell.
2. En fråga vars jämförelse pekar på en utdata som lösaren inte har, eller som inte är ett raster,
   ger `FragaFel` när den läses, inte efter körningen.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from dagsljus.exempelkvarter import bygg_rutnat, byggnads_id, rektangel, skriv_k9
from karna.analyslosare import hamta_losare
from karna.jamfor import (
    ICKE_RASTER_UTDATA,
    VALFRIA_RASTER_UTDATA,
    JamforFel,
    kor_jamforelse,
)
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.scenario import Andring
from karna.utredning import FragaFel, Jamforelse, fraga_fran_dict
from testsvit.k1_io import las_geotiff

REPO = Path(__file__).resolve().parents[2]
E0, N0, RUTA_M, ANTAL = 150000.0, 6576000.0, 40.0, 3
SKUGGA = {
    "hojd_max_m": 20.0,
    "h_min_grader": 15.0,
    "azimutriktningar": 36,
    "datum": "2026-03-20",
    "klockslag": [12.0],
}


def _fraga(bas: Path, k9: Path, jamforelser: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "kontrakt": "K20/v1",
        "fraga_id": "e3-1-skuggmask",
        "scenarier": {"fore": {"bas": str(bas)}, "hogre": {"bas": str(bas), "k9": [str(k9)]}},
        "analyser": [
            {"id": "sol", "losare": "dagsljus.skuggmask_vid_klockslag", "parametrar": SKUGGA},
            {
                "id": "vsc",
                "losare": "dagsljus.vsc_fasad",
                "parametrar": {"hojd_max_m": 20.0, "h_min_grader": 15.0, "azimutriktningar": 36},
            },
        ],
        "jamforelser": jamforelser,
    }


def _jf(analys: str, utdata: str) -> dict[str, Any]:
    return {"analys": analys, "utdata": utdata, "fore": "fore", "efter": "hogre", "troskel": 0.5}


@pytest.fixture(scope="module")
def kvarter() -> Any:
    tmp = Path(tempfile.mkdtemp())
    x = rektangel(E0 + 50, E0 + 70, N0 + 40, N0 + 52, 12.0, "x")
    bas = bygg_rutnat(tmp / "bas", [x], e_min_m=E0, n_min_m=N0, antal=ANTAL, rutstorlek_m=RUTA_M)
    k9 = skriv_k9(
        tmp / "hogre.json",
        bas,
        "hogre",
        [
            Andring(
                "byggnad_hojd", "hojd_x", None, {"byggnads_id": byggnads_id("x"), "hojd_m": 18.0}
            )
        ],
    )
    yield tmp, bas, k9
    shutil.rmtree(tmp, ignore_errors=True)


def test_skuggmask_jamfors_fore_efter_i_hela_korningen(kvarter: Any) -> None:
    tmp, bas, k9 = kvarter
    data = _fraga(bas, k9, [_jf("sol", "skuggmask")])
    data["analyser"] = data["analyser"][:1]
    fraga = fraga_fran_dict(data, REPO)
    ut = tmp / "ut"
    kor_utredning(fraga, ResultatCache(tmp / "cache"), ut)

    sam = json.loads((ut / "sammanstallning.json").read_text(encoding="utf-8"))
    assert len(sam["jamforelser"]) == 1
    jf = sam["jamforelser"][0]
    assert jf["utdata"] == "skuggmask"
    assert jf["rutor"] == ANTAL * ANTAL
    # Ett högre hus ger mer skugga norr om sig och aldrig mer sol (ett klockslag: diff -1, 0, 1).
    assert jf["max_minskning"] == 1.0
    assert jf["max_okning"] == 0.0
    assert jf["yta_okning_m2"] == 0.0
    assert jf["yta_minskning_m2"] > 0.0

    # Ytan stämmer med maskerna själva: celler som gick från sol (1) till skugga (0), räknat i
    # differensrastren (en ruta per fil, ägda celler, inga överlapp i bygg_rutnat).
    diffar = sorted(Path(jf["mapp"]).glob("*.tif"))
    assert len(diffar) == ANTAL * ANTAL
    celler = 0
    xs: list[float] = []
    ys: list[float] = []
    for f in diffar:
        d, geo = las_geotiff(f)
        v = np.asarray(d, dtype=np.float64)
        assert set(np.unique(v[np.isfinite(v)]).tolist()) <= {-1.0, 0.0}
        celler += int(np.count_nonzero(v == -1.0))
        cell_m2 = geo.pixelstorlek_x * geo.pixelstorlek_y
        rad, kol = np.nonzero(v == -1.0)
        xs += (geo.x_min + (kol + 0.5) * geo.pixelstorlek_x).tolist()
        ys += (geo.y_max - (rad + 0.5) * geo.pixelstorlek_y).tolist()
    assert celler > 0
    # Var skuggan hamnar: kl. 12 lokal soltid står solen i söder, så den nya skuggan ligger norr om
    # huset (taket y = N0 + 52) och inom husets bredd (x = E0 + 50 … E0 + 70). Fångar vända rader
    # och förskjuten georeferens.
    assert min(ys) > N0 + 52.0
    assert max(ys) < N0 + 52.0 + 18.0 / np.tan(np.radians(20.0))
    assert min(xs) > E0 + 50.0 - 1.0 and max(xs) < E0 + 70.0 + 1.0
    assert jf["yta_minskning_m2"] == pytest.approx(celler * cell_m2)


@pytest.mark.parametrize(
    ("analys", "utdata", "text"),
    [
        ("sol", "skuggmask_meta", "inte ett raster"),
        ("sol", "soltimmar", r"ingen utdata 'soltimmar'\. Jämförbara utdata .*: skuggmask, "),
        ("sol", "finns_inte", "ingen utdata 'finns_inte'"),
        ("vsc", "vsc", "inte ett raster"),
    ],
)
def test_jamforelse_som_inte_gar_att_jamfora_ger_fel_vid_inlasning(
    kvarter: Any, analys: str, utdata: str, text: str
) -> None:
    _tmp, bas, k9 = kvarter
    with pytest.raises(FragaFel, match=text):
        fraga_fran_dict(_fraga(bas, k9, [_jf(analys, utdata)]), REPO)


def test_jamforbara_utdata_godtas_vid_inlasning(kvarter: Any) -> None:
    _tmp, bas, k9 = kvarter
    data = _fraga(bas, k9, [_jf("sol", "skuggmask"), _jf("sol", "trunkering")])
    # Valfria GeoTIFF som lösaren skriver ibland, utanför `utdataroller`: förut jämförbara, ska
    # inte nekas vid inläsning (granskningen av #271).
    data["analyser"].append({"id": "vatten", "losare": "vatten.statisk_fyllning"})
    data["jamforelser"] += [_jf("sol", "osaker_data"), _jf("vatten", "slutsanka")]
    fraga = fraga_fran_dict(data, REPO)
    assert [j.utdata for j in fraga.jamforelser] == [
        "skuggmask",
        "trunkering",
        "osaker_data",
        "slutsanka",
    ]


# ------------------------------------------------- skuggmaskens nodata och klockslag (syntetiskt)

_X0, _Y1, _CELL = 150000.0, 6576004.0, 1.0


def _skuggjobb(
    cache: ResultatCache, nyckel: str, mask: np.ndarray[Any, Any], klockslag: list[float]
) -> Any:
    ut = cache.jobbmapp(nyckel) / "utdata"
    ut.mkdir(parents=True, exist_ok=True)
    np.save(ut / "skuggmask.npy", mask.astype(np.uint8))
    meta = {
        "nodata": 255,
        "datum": "2026-03-20",
        "klockslag": klockslag,
        "x_min_m": _X0,
        "y_max_m": _Y1,
        "cellstorlek_m": _CELL,
        "epsg": 3011,
    }
    (ut / "skuggmask.json").write_text(json.dumps(meta), encoding="utf-8")
    filer = {"skuggmask": {"fil": "skuggmask.npy"}, "skuggmask_meta": {"fil": "skuggmask.json"}}
    return SimpleNamespace(nyckel=nyckel, etikett=nyckel, ruta=None, utdata={"filer": filer})


def _kor_syntetisk(tmp_path: Path, fore: Any, efter: Any) -> dict[str, Any]:
    cache = ResultatCache(tmp_path / "cache")
    jf = _skuggjobb(cache, "a" * 64, *fore)
    je = _skuggjobb(cache, "b" * 64, *efter)
    plan = SimpleNamespace(jobb_for=lambda _a, s: [jf] if s == "fore" else [je])
    jamf = Jamforelse(analys="sol", utdata="skuggmask", fore="fore", efter="efter", troskel=0.5)
    return kor_jamforelse(jamf, plan, cache, tmp_path / "ut")  # type: ignore[arg-type]


def test_skuggmaskens_nodata_blir_nan_och_raknas_inte(tmp_path: Path) -> None:
    fore = np.ones((2, 4, 3), dtype=np.uint8)  # två klockslag, 4 rader, 3 kolumner, sol överallt
    efter = fore.copy()
    efter[:, 0, 0] = 0  # rad 0 (norr), kolumn 0: skugga båda klockslagen -> −2
    efter[1, 3, 2] = 0  # rad 3, kolumn 2: skugga ett klockslag -> −1
    efter[:, 1, 1] = 255  # saknar höjddata efter
    fore[:, 2, 0] = 255  # saknar höjddata före
    res = _kor_syntetisk(tmp_path, (fore, [12.0, 15.0]), (efter, [12.0, 15.0]))
    assert res["yta_minskning_m2"] == 2.0
    assert res["max_minskning"] == 2.0
    assert res["yta_okning_m2"] == 0.0
    d, geo = las_geotiff(Path(res["mapp"]) / "diff.tif")
    v = np.asarray(d, dtype=np.float64)
    assert (geo.x_min, geo.y_max, v.shape) == (_X0, _Y1, (4, 3))
    assert np.isnan(v[1, 1]) and np.isnan(v[2, 0])
    assert int(np.isnan(v).sum()) == 2
    assert v[0, 0] == -2.0 and v[3, 2] == -1.0  # rad 0 är norr (y_max), inte vänd


def test_skuggmask_med_olika_klockslag_fore_och_efter_ger_fel(tmp_path: Path) -> None:
    m = np.ones((1, 2, 2), dtype=np.uint8)
    with pytest.raises(JamforFel, match="olika datum eller klockslag"):
        _kor_syntetisk(tmp_path, (m, [12.0]), (m, [15.0]))
    m2 = np.ones((2, 2, 2), dtype=np.uint8)
    with pytest.raises(JamforFel, match="olika datum eller klockslag"):
        _kor_syntetisk(tmp_path / "b", (m, [12.0]), (m2, [12.0, 15.0]))


def test_tabellen_over_icke_raster_stammer_med_losarnas_utdataroller() -> None:
    for losare, roller in ICKE_RASTER_UTDATA.items():
        assert set(roller) <= set(hamta_losare(losare).utdataroller), losare


_VALFRIA_UTAN_RASTER = {"rannsten_flode"}
"""Valfria utdata som inte är raster (vatten.2d:s geojson); de ska inte gå att jämföra."""


def test_tabellen_over_valfria_raster_haller_takt_med_losarna() -> None:
    """Varje valfri roll i tabellen hör till en registrerad lösare och står inte i dess
    `utdataroller`; och varje roll som lösarmodulerna lägger till i `filer` i efterhand
    (`filer["x"] = …`) är deklarerad, en valfri raster i tabellen eller känd icke-raster."""
    import inspect
    import re

    from karna.analyslosare import lista_losare

    for namn, roller in VALFRIA_RASTER_UTDATA.items():
        los = hamta_losare(namn)
        assert not set(roller) & set(los.utdataroller), namn
        assert not set(roller) & set(ICKE_RASTER_UTDATA.get(namn, ())), namn
    moduler: dict[str, set[str]] = {}
    for los in lista_losare():
        mod = inspect.getsourcefile(type(los))
        assert mod is not None
        kanda = moduler.setdefault(mod, set())
        kanda |= set(los.utdataroller) | set(VALFRIA_RASTER_UTDATA.get(los.namn, ()))
    for mod, kanda in moduler.items():
        text = Path(mod).read_text(encoding="utf-8")
        tillagda = set(re.findall(r'filer\["(\w+)"\]\s*=', text))
        assert tillagda <= kanda | _VALFRIA_UTAN_RASTER, (
            mod,
            tillagda - kanda - _VALFRIA_UTAN_RASTER,
        )
