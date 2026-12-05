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
from typing import Any

import numpy as np
import pytest

from dagsljus.exempelkvarter import bygg_rutnat, byggnads_id, rektangel, skriv_k9
from karna.analyslosare import hamta_losare
from karna.jamfor import ICKE_RASTER_UTDATA
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.scenario import Andring
from karna.utredning import FragaFel, fraga_fran_dict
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
    for f in diffar:
        d, geo = las_geotiff(f)
        v = np.asarray(d, dtype=np.float64)
        assert set(np.unique(v[np.isfinite(v)]).tolist()) <= {-1.0, 0.0}
        celler += int(np.count_nonzero(v == -1.0))
        cell_m2 = geo.pixelstorlek_x * geo.pixelstorlek_y
    assert celler > 0
    assert jf["yta_minskning_m2"] == pytest.approx(celler * cell_m2)


@pytest.mark.parametrize(
    ("analys", "utdata", "text"),
    [
        ("sol", "skuggmask_meta", "inte ett raster"),
        ("sol", "soltimmar", "har ingen utdata 'soltimmar'"),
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
    fraga = fraga_fran_dict(
        _fraga(bas, k9, [_jf("sol", "skuggmask"), _jf("sol", "trunkering")]), REPO
    )
    assert [j.utdata for j in fraga.jamforelser] == ["skuggmask", "trunkering"]


def test_tabellen_over_icke_raster_stammer_med_losarnas_utdataroller() -> None:
    for losare, roller in ICKE_RASTER_UTDATA.items():
        assert set(roller) <= set(hamta_losare(losare).utdataroller), losare
