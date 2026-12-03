"""Tier 2 E2E-tester för Milstolpe M1 (F1, F2, F3, F8) — gränsvärden, hörnfall och felhantering."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from surrogat import (
    MARKSLAG_BYGGNAD,
    FlodenMotor,
    LisfloodFel,
    LisfloodMotor,
    LisfloodSaknasFel,
    MotorIndata,
    MotorResultat,
    MottagarBesked,
    Mottagare,
    ParameterSpec,
    SurrogatFel,
    exportera_lisflood_indata,
    extrahera_mottagardjup,
    klassificera_besked,
    las_lisflood_maxdjup,
)
from tests.surrogat_e2e._stod import (
    REPO_ROT,
    SKYDDADE_BASLINJE_SHA256,
    bygg_syntetisk_motor_indata,
    hamta_paketmoduler,
    rensa_lisflood_env,
    skapa_mock_lisflood_skript,
    skriv_esri_ascii_max,
    verifiera_skyddade_baslinjehashar,
)

pytestmark = [pytest.mark.tier2, pytest.mark.target_milestone("m1")]


# ---------------------------------------------------------------------------
# F1: Gränsvärden och negativ validering i kontrakt
# ---------------------------------------------------------------------------


@pytest.mark.feature("f1")
@pytest.mark.parametrize(
    "ogiltigt",
    [float("nan"), float("inf"), float("-inf"), True, False, np.bool_(True)],
)
def test_f1_avvisar_nan_inf_och_bool_i_datatyper_och_klassificering(ogiltigt: Any) -> None:
    """`NaN`, `+Inf`, `-Inf`, `bool` och `np.bool_` avvisas med `SurrogatFel`."""
    with pytest.raises(SurrogatFel):
        Mottagare("m1", "Namn", ogiltigt, 6576000.0, 0.10)
    with pytest.raises(SurrogatFel):
        Mottagare("m1", "Namn", 150000.0, 6576000.0, ogiltigt)
    with pytest.raises(SurrogatFel):
        ParameterSpec("p", "m", ogiltigt, 1.0, "vall_hojd_m")
    with pytest.raises(SurrogatFel):
        MotorResultat("floden", "statisk", "a" * 64, {"m1": ogiltigt}, 0.1)
    with pytest.raises(SurrogatFel):
        klassificera_besked(ogiltigt, 0.2, 0.1)
    with pytest.raises(SurrogatFel):
        klassificera_besked(0.0, 0.2, ogiltigt)


@pytest.mark.feature("f1")
def test_f1_klassificera_besked_exakta_gransvarden() -> None:
    """Gränsvärdesregler: `djup_min_m == grans` -> 'over', `djup_max_m == grans` -> 'osakert'."""
    assert klassificera_besked(0.10, 0.10, 0.10) == "over"
    assert klassificera_besked(0.10, 0.20, 0.10) == "over"
    assert klassificera_besked(0.00, 0.10, 0.10) == "osakert"
    assert klassificera_besked(0.09, 0.10, 0.10) == "osakert"
    assert klassificera_besked(0.00, 0.10 - 1e-9, 0.10) == "under"
    assert klassificera_besked(0.0, 0.0, 0.0) == "over"


@pytest.mark.feature("f1")
def test_f1_avvisar_inverterat_intervall_och_inkonsistent_mottagarbesked() -> None:
    """`djup_min_m > djup_max_m` och felmatchad `status` i `MottagarBesked` avvisas."""
    with pytest.raises(SurrogatFel):
        klassificera_besked(0.20, 0.15, 0.10)
    with pytest.raises(SurrogatFel):
        MottagarBesked("m1", 0.01, 0.05, 0.10, "over", "Fel status")


@pytest.mark.feature("f1")
def test_f1_avvisar_negativa_varden_och_ogiltig_kortid() -> None:
    """Negativa gränsvärden, radier, djup, körtider och volymfel kastar `SurrogatFel`."""
    with pytest.raises(SurrogatFel):
        Mottagare("m1", "N", 150000.0, 6576000.0, -0.01)
    with pytest.raises(SurrogatFel):
        Mottagare("m1", "N", 150000.0, 6576000.0, 0.10, radie_m=-0.5)
    with pytest.raises(SurrogatFel):
        klassificera_besked(-0.01, 0.10, 0.10)
    with pytest.raises(SurrogatFel):
        klassificera_besked(0.0, 0.10, -0.10)
    with pytest.raises(SurrogatFel):
        MotorResultat("floden", "statisk", "a" * 64, {"m1": 0.1}, -0.01)
    with pytest.raises(SurrogatFel):
        MotorResultat("floden", "statisk", "a" * 64, {"m1": -0.01}, 0.1)
    with pytest.raises(SurrogatFel):
        MotorResultat("floden", "statisk", "a" * 64, {"m1": 0.1}, 0.1, volymfel_rel=-1e-9)


@pytest.mark.feature("f1")
def test_f1_parameterspec_ogiltigt_intervall_och_nivaer() -> None:
    """`ParameterSpec` avvisar omvänt intervall, osorterade/duplicerade nivåer och fel roll."""
    with pytest.raises(SurrogatFel):
        ParameterSpec("p", "m", 1.0, 0.5, "vall_hojd_m")
    with pytest.raises(SurrogatFel):
        ParameterSpec("p", "m", 0.0, 1.0, "vall_hojd_m", nivaer=())
    with pytest.raises(SurrogatFel):
        ParameterSpec("p", "m", 0.0, 1.0, "vall_hojd_m", nivaer=(0.2, 0.2, 0.8))
    with pytest.raises(SurrogatFel):
        ParameterSpec("p", "m", 0.0, 1.0, "vall_hojd_m", nivaer=(0.8, 0.4))
    with pytest.raises(SurrogatFel):
        ParameterSpec("p", "m", 0.0, 1.0, "vall_hojd_m", nivaer=(0.0, 1.2))
    with pytest.raises(SurrogatFel):
        ParameterSpec("p", "m", 0.0, 1.0, "okand_roll")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# F2: Gränsvärden och felhantering i FlodenMotor
# ---------------------------------------------------------------------------


@pytest.mark.feature("f2")
def test_f2_mottagare_enbart_pa_byggnad_kastar_surrogatfel() -> None:
    """Mottagare vars sökradie enbart täcker `MARKSLAG_BYGGNAD == 9` kastar `SurrogatFel`."""
    bas = bygg_syntetisk_motor_indata()
    slag = bas.markslag.copy()
    slag[6:11, 6:11] = MARKSLAG_BYGGNAD
    indata = MotorIndata(mark_z=bas.mark_z, osakerhet_z=bas.osakerhet_z, markslag=slag, geo=bas.geo)
    mott = [Mottagare("pa_hus", "På byggnad", 150008.5, 6576007.5, 0.10, radie_m=1.0)]

    with pytest.raises(SurrogatFel):
        FlodenMotor("statisk").kor(indata, {"regn_mm": 50.0}, mott, "bygg_statisk")
    with pytest.raises(SurrogatFel):
        FlodenMotor("2d", anvand_rust=False).kor(
            indata, {"regn_mm": 50.0, "varaktighet_min": 10.0}, mott, "bygg_2d"
        )


@pytest.mark.feature("f2")
def test_f2_blandad_byggnad_och_mark_exkluderar_byggnad_och_takhajd() -> None:
    """Blandad mottagarcirkel exkluderar `MARKSLAG_BYGGNAD` (`NaN`/takhöjd) från maxdjupet."""
    bas = bygg_syntetisk_motor_indata()
    mark_z = bas.mark_z.copy()
    slag = bas.markslag.copy()
    # Byggnad direkt intill sänkan med mycket hög takhöjd
    slag[8, 8] = MARKSLAG_BYGGNAD
    mark_z[8, 8] = 28.0
    indata = MotorIndata(mark_z=mark_z, osakerhet_z=bas.osakerhet_z, markslag=slag, geo=bas.geo)
    mott = [Mottagare("kant", "Vid fasad", 150008.5, 6576007.5, 0.10, radie_m=1.5)]

    res = FlodenMotor("statisk").kor(indata, {"regn_mm": 100.0}, mott, "blandad_fasad")
    assert 0.0 < res.djup_per_mottagare_m["kant"] < 2.0

    # Även om djupmatrisen innehåller NaN på byggnadscellen ska extrahera_mottagardjup ignorera den
    djup_arr = np.full(bas.mark_z.shape, 0.18, dtype=np.float32)
    djup_arr[8, 8] = np.nan
    ut = extrahera_mottagardjup(djup_arr, slag, bas.geo, mott)
    assert ut["kant"] == pytest.approx(0.18, abs=1e-6)


@pytest.mark.feature("f2")
def test_f2_nan_i_markcell_inom_radie_kastar_surrogatfel() -> None:
    """`NaN` i icke-byggnadscell inom mottagarradien avvisas strikt (aldrig tyst nollfyllning)."""
    bas = bygg_syntetisk_motor_indata()
    djup_arr = np.full(bas.mark_z.shape, 0.12, dtype=np.float32)
    djup_arr[7, 7] = np.nan
    mott = [Mottagare("m_nan", "Mark-NaN", 150007.5, 6576008.5, 0.10, radie_m=1.0)]

    with pytest.raises(SurrogatFel):
        extrahera_mottagardjup(djup_arr, bas.markslag, bas.geo, mott)

    mark_nan = bas.mark_z.copy()
    mark_nan[7, 7] = np.nan
    indata_nan = MotorIndata(
        mark_z=mark_nan, osakerhet_z=bas.osakerhet_z, markslag=bas.markslag, geo=bas.geo
    )
    with pytest.raises(SurrogatFel):
        FlodenMotor("statisk").kor(indata_nan, {"regn_mm": 50.0}, mott, "mark_nan_statisk")


@pytest.mark.feature("f2")
def test_f2_mottagare_utanfor_utbredning_kastar_surrogatfel(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Mottagare utanför rastrets bbox kastar `SurrogatFel`."""
    mott = [Mottagare("utanfor", "Utanför", 149990.0, 6576008.0, 0.10, radie_m=1.0)]
    with pytest.raises(SurrogatFel):
        FlodenMotor("statisk").kor(syntetisk_motor_indata, {"regn_mm": 50.0}, mott, "oob_statisk")


@pytest.mark.feature("f2")
def test_f2_nollregn_och_ogiltiga_2d_regnspecifikationer(
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Nollregn ger 0,0 m utan noll-division; ofullständiga 2D-regnspecifikationer avvisas."""
    mott = [Mottagare("sanka", "Sänka", 150008.0, 6576008.0, 0.10, radie_m=1.0)]

    res_stat = FlodenMotor("statisk").kor(
        syntetisk_motor_indata, {"regn_mm": 0.0}, mott, "noll_stat"
    )
    assert res_stat.djup_per_mottagare_m["sanka"] == 0.0
    assert res_stat.volymfel_rel == 0.0

    res_2d = FlodenMotor("2d", anvand_rust=False).kor(
        syntetisk_motor_indata, {"regn_mm": 0.0, "varaktighet_min": 10.0}, mott, "noll_2d"
    )
    assert res_2d.djup_per_mottagare_m["sanka"] == 0.0
    assert res_2d.volymfel_rel == 0.0

    motor_2d = FlodenMotor("2d", anvand_rust=False)
    with pytest.raises(SurrogatFel):
        motor_2d.kor(syntetisk_motor_indata, {"regn_mm": 50.0}, mott, "saknar_varaktighet")
    with pytest.raises(SurrogatFel):
        motor_2d.kor(
            syntetisk_motor_indata,
            {"regn_mm": 50.0, "varaktighet_min": 10.0, "initialforlust_mm": 2.0},
            mott,
            "saknar_jordart",
        )


# ---------------------------------------------------------------------------
# F3: Gränsvärden och felhantering i LisfloodMotor
# ---------------------------------------------------------------------------


@pytest.mark.feature("f3")
def test_f3_saknad_lisflood_binar_kastar_lisflood_saknas_fel(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Avsaknad av `lisflood`-binär kastar explicit `LisfloodSaknasFel` utan tyst fallback."""
    rensa_lisflood_env(monkeypatch)
    mott = [Mottagare("m1", "M1", 150008.0, 6576008.0, 0.10)]
    regn = {"regn_mm": 40.0, "varaktighet_min": 30.0}

    with pytest.raises(LisfloodSaknasFel):
        LisfloodMotor().kor(syntetisk_motor_indata, regn, mott, "saknas_default")

    icke_korbar = tmp_path / "ej_korbar_bin"
    icke_korbar.write_text("#!/bin/sh\n", encoding="utf-8")
    with pytest.raises(LisfloodSaknasFel):
        LisfloodMotor(binar_sokvag=icke_korbar).kor(
            syntetisk_motor_indata, regn, mott, "saknas_ej_exec"
        )


@pytest.mark.feature("f3")
def test_f3_timeout_pa_sovande_mock_skript_kastar_lisflood_fel(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Tidsgränsöverskridande i `subprocess.run` fångas och kastar `LisfloodFel`."""
    sov_bin = skapa_mock_lisflood_skript(tmp_path / "bin", sov_s=0.5)
    motor = LisfloodMotor(binar_sokvag=sov_bin, timeout_s=0.05, arbets_rot=tmp_path / "work")
    mott = [Mottagare("m1", "M1", 150008.0, 6576008.0, 0.10)]

    with pytest.raises(LisfloodFel, match="tidsgränsen"):
        motor.kor(
            syntetisk_motor_indata,
            {"regn_mm": 40.0, "varaktighet_min": 30.0},
            mott,
            "timeout_punkt",
        )


@pytest.mark.feature("f3")
def test_f3_max_med_enbart_nodata_eller_nan_kastar_lisflood_fel(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`.max` med enbart `NODATA_value` eller `NaN` vid mottagare kastar `LisfloodFel`."""
    geo = syntetisk_motor_indata.geo
    nodata_mat = np.full((geo.hojd, geo.bredd), -9999.0, dtype=np.float32)
    max_fil = skriv_esri_ascii_max(tmp_path / "nodata.max", nodata_mat, geo)
    mott = [Mottagare("m1", "M1", 150008.5, 6576007.5, 0.10, radie_m=1.0)]

    with pytest.raises(LisfloodFel):
        las_lisflood_maxdjup(max_fil, mott, geo=geo)

    nan_fil = tmp_path / "nan.max"
    skriv_esri_ascii_max(nan_fil, np.zeros((geo.hojd, geo.bredd)), geo)
    txt = nan_fil.read_text(encoding="utf-8").replace("0.0000", "NaN", 200)
    nan_fil.write_text(txt, encoding="utf-8")
    with pytest.raises(LisfloodFel):
        las_lisflood_maxdjup(nan_fil, mott, geo=geo)


@pytest.mark.feature("f3")
def test_f3_mottagare_utanfor_max_utbredning_kastar_lisflood_fel(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Mottagare utanför `.max`-rastrets utbredning kastar `LisfloodFel`."""
    geo = syntetisk_motor_indata.geo
    max_fil = skriv_esri_ascii_max(
        tmp_path / "ok.max", np.zeros((geo.hojd, geo.bredd), dtype=np.float32), geo
    )
    mott = [Mottagare("oob", "Utanför", 150050.0, 6576008.0, 0.10, radie_m=1.0)]

    with pytest.raises(LisfloodFel):
        las_lisflood_maxdjup(max_fil, mott, geo=geo)


@pytest.mark.feature("f3")
def test_f3_nodata_pa_byggnad_bredvid_giltig_mark_exkluderas_och_icke_kvadratisk_avvisas(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`NoData` på byggnadscell intill giltig cell exkluderas; `NoData` på markcell avvisas."""
    geo = syntetisk_motor_indata.geo
    slag = syntetisk_motor_indata.markslag.copy()
    slag[8, 8] = MARKSLAG_BYGGNAD

    max_mat = np.full((geo.hojd, geo.bredd), 0.10, dtype=np.float32)
    max_mat[8, 8] = -9999.0  # byggnad med NoData
    max_mat[8, 9] = 0.42     # giltig markcell intill
    max_fil = skriv_esri_ascii_max(tmp_path / "bygg_nodata.max", max_mat, geo)
    mott = [Mottagare("m_adj", "Intill", 150008.5, 6576007.5, 0.15, radie_m=1.5)]

    djup = las_lisflood_maxdjup(max_fil, mott, geo=geo, markslag=slag)
    assert djup["m_adj"] == pytest.approx(0.42, abs=1e-4)

    # Om en markcell (ej byggnad) inom radien har NoData måste läsningen faila
    slag[8, 8] = 1
    with pytest.raises(LisfloodFel):
        las_lisflood_maxdjup(max_fil, mott, geo=geo, markslag=slag)

    # Icke-kvadratisk cellstorlek i exportera_lisflood_indata avvisas
    skef_geo = type(geo)(
        bredd=geo.bredd,
        hojd=geo.hojd,
        x_min=geo.x_min,
        y_max=geo.y_max,
        pixelstorlek_x=1.0,
        pixelstorlek_y=2.0,
        epsg=geo.epsg,
        dtype=geo.dtype,
    )
    with pytest.raises(LisfloodFel):
        exportera_lisflood_indata(
            syntetisk_motor_indata.mark_z, skef_geo, 50.0, 600.0, tmp_path / "skef"
        )


# ---------------------------------------------------------------------------
# F8: Isolering och baslinjespärrar under gränsvillkor
# ---------------------------------------------------------------------------


@pytest.mark.feature("f8")
def test_f8_sys_meta_path_blockerar_webb_och_floden_mcp() -> None:
    """`surrogat` kan importeras och köras när `webb.*` och `floden_mcp.*` är totalblockerade."""
    webb_mods = sorted(hamta_paketmoduler("webb"))
    mcp_mods = sorted(hamta_paketmoduler("floden_mcp"))
    assert len(webb_mods) >= 36
    assert len(mcp_mods) >= 13

    kod = """
import importlib.abc
import sys
import numpy as np

class _BlockFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        root = fullname.split(".", 1)[0]
        if root in {"webb", "floden_mcp"}:
            raise ImportError(f"Blockerad modul: {fullname}")
        return None

sys.meta_path.insert(0, _BlockFinder())
import surrogat
from testsvit.k1_io import GeoTransformInfo

geo = GeoTransformInfo(8, 8, 150000.0, 6576008.0, 1.0, 1.0, 3011, "float32")
z = np.full((8, 8), 10.5, dtype=np.float32)
z[3:5, 3:5] = 10.0
indata = surrogat.MotorIndata(
    mark_z=z,
    osakerhet_z=np.full((8, 8), 0.02, dtype=np.float32),
    markslag=np.full((8, 8), 1, dtype=np.uint8),
    geo=geo,
)
mott = [surrogat.Mottagare("c", "Centrum", 150004.0, 6576004.0, 0.10, radie_m=1.0)]
res = surrogat.FlodenMotor("statisk").kor(indata, {"regn_mm": 60.0}, mott, "iso")
assert res.djup_per_mottagare_m["c"] > 0.0
assert surrogat.klassificera_besked(0.05, 0.15, 0.10) == "osakert"
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROT / "src")
    proc = subprocess.run(
        [sys.executable, "-c", kod],
        cwd=str(REPO_ROT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Blockerad import misslyckades:\n{proc.stderr}"


@pytest.mark.feature("f8")
def test_f8_pyproject_toml_oforandrad_och_inga_nya_beroenden() -> None:
    """`pyproject.toml` är oförändrad mot baslinjen och har inga nya beroenden."""
    avvikelser = verifiera_skyddade_baslinjehashar()
    assert "pyproject.toml" not in avvikelser
    data = tomllib.loads((REPO_ROT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    assert len(deps) == 8
    assert SKYDDADE_BASLINJE_SHA256["pyproject.toml"]


@pytest.mark.feature("f8")
def test_f8_metodstatus_toml_fortfarande_alla_skiss() -> None:
    """Samtliga poster i `data/mcp/metodstatus.toml` står kvar som `'skiss'`."""
    metod_fil = REPO_ROT / "data" / "mcp" / "metodstatus.toml"
    data = tomllib.loads(metod_fil.read_text(encoding="utf-8"))
    assert data["defaults"]["status"] == "skiss"
    metoder = {k: v for k, v in data.items() if k != "defaults" and isinstance(v, dict)}
    assert len(metoder) == 16
    assert all(post.get("status") == "skiss" for post in metoder.values())


@pytest.mark.feature("f8")
def test_f8_aktiv_git_gren_ar_feat_surrogat_grundmodul() -> None:
    """Repo är på `main` (sammanslagen), `feat/surrogat-grundmodul` eller giltig detached HEAD."""
    proc = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        check=True,
    )
    gren = proc.stdout.strip()
    if gren:
        assert gren in {"main", "feat/surrogat-grundmodul"}
    else:
        subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=str(REPO_ROT),
            capture_output=True,
            text=True,
            check=True,
        )


@pytest.mark.feature("f8")
def test_f8_ingen_tyst_nan_nollfyllning_i_extrahera_mottagardjup() -> None:
    """`extrahera_mottagardjup` avvisar `NaN`/`Inf` och negativa djup, men klämmer [-1e-6, 0)."""
    bas = bygg_syntetisk_motor_indata()
    mott = [Mottagare("m1", "Test", 150008.5, 6576007.5, 0.10, radie_m=0.0)]

    for ogiltigt in (np.nan, np.inf, -np.inf, -0.01):
        djup = np.zeros(bas.mark_z.shape, dtype=np.float32)
        djup[8, 8] = ogiltigt
        with pytest.raises(SurrogatFel):
            extrahera_mottagardjup(djup, bas.markslag, bas.geo, mott)

    # Numeriskt avrundningsbrus i [-1e-6, 0.0) kläms deterministiskt till 0.0
    brus = np.zeros(bas.mark_z.shape, dtype=np.float32)
    brus[8, 8] = -5e-7
    ut = extrahera_mottagardjup(brus, bas.markslag, bas.geo, mott)
    assert ut["m1"] == 0.0
