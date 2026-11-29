"""Tester för rimlighetsvakter (`vatten.rimlighet`), artefaktflaggor och `uppstroms_inflode`."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from gemensamt.hash import sha256_fil
from karna import Berakningsgraf, Cache, Planscenario
from karna.analyslosare import LosarFel
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from sankgraf.typer import MARKSLAG_BYGGNAD
from testsvit.k1_io import EPSG_SWEREF99_1800, GeoTransformInfo, skriv_geotiff
from tvad.uppstroms_inflode import RandInflode, RandInflodesPunkt
from vatten import (
    MAX_FYSIKALISK_HASTIGHET_M_S,
    RimlighetsFel,
    blaytor_nod,
    kontrollera_skyfall_rimlighet,
    nod_2d,
    registrera_bas,
)


def _geo(
    h: int,
    b: int,
    dx: float = 0.5,
    x_min: float = -210000.0,
    y_max: float = 6414000.0,
) -> GeoTransformInfo:
    return GeoTransformInfo(
        bredd=b,
        hojd=h,
        x_min=x_min,
        y_max=y_max,
        pixelstorlek_x=dx,
        pixelstorlek_y=dx,
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )


def _skapa_k1_mapp(
    mapp: Path,
    mark_z: np.ndarray,
    markslag: np.ndarray,
    *,
    dx: float = 0.5,
    x_min: float = -210000.0,
    y_max: float = 6414000.0,
) -> tuple[Path, str]:
    mapp.mkdir(parents=True, exist_ok=True)
    osak = np.full(mark_z.shape, 0.02, dtype=np.float32)
    skriv_geotiff(
        mapp / "mark.tif",
        mark_z.astype(np.float32),
        x_min=x_min,
        y_max=y_max,
        pixelstorlek=dx,
    )
    skriv_geotiff(
        mapp / "markslag.tif",
        markslag.astype(np.uint8),
        x_min=x_min,
        y_max=y_max,
        pixelstorlek=dx,
    )
    skriv_geotiff(mapp / "osakerhet.tif", osak, x_min=x_min, y_max=y_max, pixelstorlek=dx)
    recept_fil = mapp / "recept.json"
    recept_fil.write_text(json.dumps({"test": mapp.name}) + "\n", encoding="utf-8")
    return mapp, sha256_fil(recept_fil)


# ---------------------------------------------------------------------------
# 1. Enhetstester av `kontrollera_skyfall_rimlighet`
# ---------------------------------------------------------------------------


def test_rimlighet_godkanner_normala_djup_och_hastigheter() -> None:
    geo = _geo(10, 10)
    z = np.full((10, 10), 12.0, dtype=np.float32)
    slag = np.ones((10, 10), dtype=np.uint8)
    djup = np.full((10, 10), 0.25, dtype=np.float32)
    hast = np.full((10, 10), 1.8, dtype=np.float32)

    rap = kontrollera_skyfall_rimlighet(djup, z, slag, geo, max_hastighet_m_s=hast)
    assert rap.rimlighet_ok is True
    assert rap.felmeddelande is None
    assert rap.artefakt_flaggor == ()
    assert rap.varningar == ()
    assert rap.max_hastighet_m_s == pytest.approx(1.8)
    assert rap.max_hastighet_grans_m_s == MAX_FYSIKALISK_HASTIGHET_M_S


def test_rimlighet_stoppar_ofysikalisk_hastighet_med_koordinat() -> None:
    """Hastighet > 15 m/s (t.ex. 2 089,22 m/s) stoppar med `RimlighetsFel` och (E, N)."""
    geo = _geo(10, 10, dx=0.5, x_min=-210000.0, y_max=6414000.0)
    z = np.full((10, 10), 12.0, dtype=np.float32)
    slag = np.ones((10, 10), dtype=np.uint8)
    djup = np.full((10, 10), 0.10, dtype=np.float32)
    hast = np.full((10, 10), 1.2, dtype=np.float32)
    hast[4, 6] = np.float32(2089.22)

    with pytest.raises(RimlighetsFel) as exc_info:
        kontrollera_skyfall_rimlighet(djup, z, slag, geo, max_hastighet_m_s=hast)
    msg = str(exc_info.value)
    assert "2089.22" in msg
    assert "15.0" in msg
    assert "E=-209996.8" in msg
    assert "N=6413997.8" in msg
    assert exc_info.value.rapport is not None
    assert exc_info.value.rapport.rimlighet_ok is False

    # Diagnostikläge (`kasta_vid_fel=False`) returnerar `rimlighet_ok=False`
    rap = kontrollera_skyfall_rimlighet(
        djup, z, slag, geo, max_hastighet_m_s=hast, kasta_vid_fel=False
    )
    assert rap.rimlighet_ok is False
    mv = rap.till_matvarden()
    assert mv["rimlighet_ok"] is False
    assert "2089.22" in mv["rimlighet_fel"]


def test_rimlighet_stoppar_nan_och_inf_pa_aktiv_cell_men_ignorerar_byggnad() -> None:
    geo = _geo(6, 6)
    z = np.full((6, 6), 10.0, dtype=np.float32)
    slag = np.ones((6, 6), dtype=np.uint8)
    slag[0, 0] = MARKSLAG_BYGGNAD
    djup = np.full((6, 6), 0.1, dtype=np.float32)
    djup[0, 0] = np.nan  # byggnadscell är inaktiv och ignoreras
    hast = np.full((6, 6), 0.5, dtype=np.float32)
    hast[0, 0] = np.inf

    rap_ok = kontrollera_skyfall_rimlighet(djup, z, slag, geo, max_hastighet_m_s=hast)
    assert rap_ok.rimlighet_ok is True

    hast[3, 3] = np.nan
    with pytest.raises(RimlighetsFel, match="Icke-ändlig strömningshastighet"):
        kontrollera_skyfall_rimlighet(djup, z, slag, geo, max_hastighet_m_s=hast)


def test_rimlighet_flaggar_vastlanken_schakt_och_extremt_djup_men_ej_vattenyta() -> None:
    """Flaggar schakt `mark_z < -1,0 m` och `djup > 2,0 m` utanför vatten (`markslag != 8`)."""
    geo = _geo(20, 20, dx=0.5, x_min=-210000.0, y_max=6414000.0)
    z = np.full((20, 20), 5.0, dtype=np.float32)
    slag = np.ones((20, 20), dtype=np.uint8)
    djup = np.full((20, 20), 0.10, dtype=np.float32)

    # 1. Västlänken-liknande byggschakt (-7,06 m RH 2000, djup 6,87 m, markslag 1)
    z[2:6, 2:6] = np.float32(-7.06)
    djup[2:6, 2:6] = np.float32(6.87)

    # 2. Extremt djup (2,50 m) på land över -1,0 m RH 2000
    djup[14:16, 14:16] = np.float32(2.50)

    # 3. Känd vattenyta (markslag == 8) med botten -4,0 m och djup 4,2 m -> ska INTE flaggas
    slag[10:13, 2:5] = np.uint8(8)
    z[10:13, 2:5] = np.float32(-4.0)
    djup[10:13, 2:5] = np.float32(4.2)

    rap = kontrollera_skyfall_rimlighet(djup, z, slag, geo, max_hastighet_m_s=None)
    assert rap.rimlighet_ok is True
    assert len(rap.artefakt_flaggor) == 2

    flagg_per_slag = {f.slag: f for f in rap.artefakt_flaggor}
    assert "schakt_under_havsniva" in flagg_per_slag
    assert "extremt_djup_utanfor_vatten" in flagg_per_slag

    schakt = flagg_per_slag["schakt_under_havsniva"]
    assert schakt.min_mark_z_m == pytest.approx(-7.06, abs=1e-4)
    assert schakt.max_djup_m == pytest.approx(6.87, abs=1e-4)
    assert schakt.yta_m2 == pytest.approx(16 * 0.25)
    d_schakt = schakt.till_dict()
    for nyckel in ("slag", "max_djup_m", "min_mark_z_m", "yta_m2", "e_m", "n_m"):
        assert nyckel in d_schakt

    djupt = flagg_per_slag["extremt_djup_utanfor_vatten"]
    assert djupt.max_djup_m == pytest.approx(2.50, abs=1e-4)
    assert djupt.yta_m2 == pytest.approx(4 * 0.25)


# ---------------------------------------------------------------------------
# 2. Inkoppling i `losare_2d.py`, `losare.py` och K21 (`vatten.statisk_fyllning` / `vatten.2d`)
# ---------------------------------------------------------------------------


def test_losare_2d_med_uppstroms_inflode_och_rimlighet_i_run_json(tmp_path: Path) -> None:
    """`nod_2d` stöder `uppstroms_inflode`, skriver rimlighet i `run.json` och stoppar vid tak."""
    h, b = 12, 20
    z = np.tile(np.linspace(11.0, 10.0, b, dtype=np.float32), (h, 1))
    # Lägg in ett schakt under -1 m i ett hörn (slutet) för att verifiera artefaktflaggan i run.json
    z[8:11, 14:17] = np.float32(-3.5)
    slag = np.ones((h, b), dtype=np.uint8)
    k1_mapp, recept = _skapa_k1_mapp(tmp_path / "k1_2d", z, slag)
    registrera_bas(recept, k1_mapp)
    scen = Planscenario("bas", (recept,))

    inflode = RandInflode(
        punkter=(
            RandInflodesPunkt(
                rad=4,
                kol=0,
                tid_s=(0.0, 60.0),
                q_m3_s=(0.05, 0.05),
                yttre_tillrinning_m2=600.0,
                sida="vast",
            ),
        ),
        metod="manuell",
    )

    graf = Berakningsgraf(Cache(tmp_path / "cache"))
    regn = {"regn_tid_s": [0.0, 60.0], "regn_mm_h": [60.0, 60.0], "takvatten": False}

    res_utan = graf.kor(nod_2d(scen, regn))
    res_med = graf.kor(nod_2d(scen, {**regn, "uppstroms_inflode": inflode}))

    assert res_med.matvarden["rimlighet_ok"] is True
    assert res_med.matvarden["rand_in_m3"] == pytest.approx(3.0, rel=1e-12)
    assert res_med.matvarden["in_m3"] > res_utan.matvarden["in_m3"]
    assert float(res_med.matvarden["volymbalans"]["volymfel_rel"]) < 1e-12
    assert len(res_med.matvarden["artefakt_flaggor"]) == 1
    assert res_med.matvarden["artefakt_flaggor"][0]["slag"] == "schakt_under_havsniva"

    run = json.loads((res_med.katalog / "run.json").read_text(encoding="utf-8"))
    assert run["matvarden"]["rimlighet_ok"] is True
    assert run["matvarden"]["rand_in_m3"] == pytest.approx(3.0, rel=1e-12)
    assert run["matvarden"]["uppstroms_inflode"]["antal_punkter"] == 1
    assert len(run["matvarden"]["artefakt_flaggor"]) == 1

    # Diagnostiskt hastighetstak som medvetet överskrids stoppar med RimlighetsFel
    with pytest.raises(RimlighetsFel, match="Ofysikalisk strömningshastighet"):
        graf.kor(
            nod_2d(
                scen,
                {
                    **regn,
                    "uppstroms_inflode": inflode,
                    "max_fysikalisk_hastighet_m_s": 0.01,
                },
            )
        )


def test_losare_blaytor_och_k21_statisk_fyllning_flaggar_schakt(tmp_path: Path) -> None:
    """Både `vatten.blaytor` (`losare.py`) och K21 `vatten.statisk_fyllning` flaggar schakt."""
    h, b = 16, 16
    z = np.full((h, b), 10.0, dtype=np.float32)
    z[5:10, 5:10] = np.float32(-7.06)  # Västlänken-schakt
    slag = np.ones((h, b), dtype=np.uint8)
    k1_mapp, recept = _skapa_k1_mapp(tmp_path / "k1_schakt", z, slag)
    registrera_bas(recept, k1_mapp)
    scen = Planscenario("bas", (recept,))

    # 1. `vatten.blaytor` (`src/vatten/losare.py`)
    g = Berakningsgraf(Cache(tmp_path / "cache_b"))
    rb = g.kor(blaytor_nod(scen, 60.0, takvatten=False))
    assert rb.matvarden["rimlighet_ok"] is True
    assert len(rb.matvarden["artefakt_flaggor"]) == 1
    assert rb.matvarden["artefakt_flaggor"][0]["slag"] == "schakt_under_havsniva"
    assert rb.matvarden["artefakt_flaggor"][0]["min_mark_z_m"] == pytest.approx(-7.06, abs=1e-4)
    run_b = json.loads((rb.katalog / "run.json").read_text(encoding="utf-8"))
    assert run_b["matvarden"]["rimlighet_ok"] is True
    assert len(run_b["matvarden"]["artefakt_flaggor"]) == 1

    # 2. K21 `vatten.statisk_fyllning` och `vatten.2d` (`src/karna/inbyggda.py`)
    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "rimlighet-k21-test",
            "scenarier": {"bas": {"bas": str(k1_mapp)}},
            "analyser": [
                {
                    "id": "statisk",
                    "losare": "vatten.statisk_fyllning",
                    "parametrar": {"regn_mm": 60.0, "takvatten": False},
                },
                {
                    "id": "tvad",
                    "losare": "vatten.2d",
                    "parametrar": {
                        "regn_mm": 60.0,
                        "varaktighet_min": 10.0,
                        "slut_tid_s": 60.0,
                        "takvatten": False,
                    },
                },
            ],
        },
        tmp_path,
    )
    res_k21 = kor_utredning(fraga, ResultatCache(tmp_path / "cache_k21"), tmp_path / "ut_k21")
    jobb_per_id = {j["analys"]: j["matvarden"] for j in res_k21.sammanstallning["jobb"]}
    for aid in ("statisk", "tvad"):
        mv = jobb_per_id[aid]
        assert mv["rimlighet_ok"] is True
        assert len(mv["artefakt_flaggor"]) == 1
        assert mv["artefakt_flaggor"][0]["slag"] == "schakt_under_havsniva"
        assert mv["artefakt_flaggor"][0]["min_mark_z_m"] == pytest.approx(-7.06, abs=1e-4)
    # 2D-hastigheten på en 17 m schaktkant med regn förblir helt rimlig!
    assert jobb_per_id["tvad"]["max_hastighet_m_s"] < 10.0

    # Verifiera att LosarFel fortfarande är typen som K21-valideringen använder (import-användning)
    assert issubclass(LosarFel, Exception)
