"""Tier 2 E2E-tester för Milstolpe M3 (F5, F6, F8) — gränsvärden, hörnfall och felhantering."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
from tools.kor_surrogat_pilot import kor_surrogat_pilot

from gemensamt.hash import sha256_fil
from gemensamt.manifest import las_manifest
from surrogat import (
    ByggbarhetsVillkor,
    FlodenMotor,
    GeometriSpec,
    LatinHypercubeUrval,
    MotorIndata,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    SlumpatUrval,
    SurrogatFel,
    berakna_punkt_sha256,
    skriv_forskningsdataset,
)
from tests.surrogat_e2e._stod import A1_INDATA_MAPP, REPO_ROT

pytestmark = [pytest.mark.tier2, pytest.mark.target_milestone("m3")]


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def _enkel_mall(*, x_namn: str = "vall_hojd_m") -> ParametriseradMall:
    return ParametriseradMall(
        mall_id="m3_t2_mall",
        bas_recept_sha256="c" * 64,
        parametrar=(
            ParameterSpec(x_namn, "m", 0.0, 0.6, "vall_hojd_m"),
            ParameterSpec("klimatfaktor", "-", 1.0, 1.4, "klimatfaktor"),
        ),
        geometrier={
            x_namn: GeometriSpec(
                polygon=_rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)
            )
        },
        bas_regn_mm=40.0,
    )


def _kor_pilot_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(REPO_ROT / "tools" / "kor_surrogat_pilot.py"), *args],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        check=False,
    )


# ---------------------------------------------------------------------------
# F5: Gränsvärden och negativ validering i urval & dataset-export
# ---------------------------------------------------------------------------


@pytest.mark.feature("f5")
def test_f5_omojligt_villkorsrum_slar_i_taket_och_kastar_surrogatfel() -> None:
    """Omöjligt villkorsrum (`x1 + x2 <= -1` för `x >= 0`) kastar `SurrogatFel` utan evig loop."""
    poly = _rektangel(150002.0, 6576002.0, 150006.0, 6576006.0)
    mall = ParametriseradMall(
        mall_id="omojlig",
        bas_recept_sha256="d" * 64,
        parametrar=(
            ParameterSpec("x1", "m", 0.0, 1.0, "vall_hojd_m"),
            ParameterSpec("x2", "m", 0.0, 1.0, "magasin_djup_m"),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="omojlig_summa",
                beskrivning="x1 + x2 <= -1.0",
                koefficienter={"x1": 1.0, "x2": 1.0},
                max_summa=-1.0,
            ),
        ),
        geometrier={"x1": poly, "x2": poly},
    )

    with pytest.raises(SurrogatFel):
        SlumpatUrval(slumpfro=42, max_forsok_faktor=5).valj_punkter(mall, 2)
    with pytest.raises(SurrogatFel):
        LatinHypercubeUrval(slumpfro=42, max_forsok_faktor=5).valj_punkter(mall, 2)


@pytest.mark.feature("f5")
def test_f5_ogiltiga_urvalsargument_avvisas_med_surrogatfel() -> None:
    """Ogiltiga `antal`, `slumpfro`, `max_forsok_faktor` och `scramble` kastar `SurrogatFel`."""
    mall = _enkel_mall()

    for ogiltigt_fro in (-1, True, 1.5):
        with pytest.raises(SurrogatFel):
            SlumpatUrval(slumpfro=ogiltigt_fro)  # type: ignore[arg-type]
        with pytest.raises(SurrogatFel):
            LatinHypercubeUrval(slumpfro=ogiltigt_fro)  # type: ignore[arg-type]

    for ogiltig_faktor in (0, -2, True, 1.5):
        with pytest.raises(SurrogatFel):
            SlumpatUrval(max_forsok_faktor=ogiltig_faktor)  # type: ignore[arg-type]
        with pytest.raises(SurrogatFel):
            LatinHypercubeUrval(max_forsok_faktor=ogiltig_faktor)  # type: ignore[arg-type]

    for ogiltig_scramble in (1, "true", None):
        with pytest.raises(SurrogatFel):
            LatinHypercubeUrval(scramble=ogiltig_scramble)  # type: ignore[arg-type]

    slump = SlumpatUrval()
    lhs = LatinHypercubeUrval()
    for ogiltigt_antal in (0, -3, True, False, 2.0):
        with pytest.raises(SurrogatFel):
            slump.valj_punkter(mall, ogiltigt_antal)  # type: ignore[arg-type]
        with pytest.raises(SurrogatFel):
            lhs.valj_punkter(mall, ogiltigt_antal)  # type: ignore[arg-type]


@pytest.mark.feature("f5")
def test_f5_skriv_forskningsdataset_avvisar_tom_resultat_sha_och_mottagare_fel(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Tom `resultat`, SHA-256-avvikelse i `punkter` och inkonsekventa `mottagare` avvisas."""
    mall = _enkel_mall()
    m1 = Mottagare("m1", "M1", 150008.0, 6576008.0, 0.10, radie_m=1.0)
    m2 = Mottagare("m2", "M2", 150012.0, 6576012.0, 0.10, radie_m=1.0)

    # 1. Tom resultatlista
    with pytest.raises(SurrogatFel):
        skriv_forskningsdataset([], mall, tmp_path / "tom")

    p_a = {"vall_hojd_m": 0.2, "klimatfaktor": 1.1}
    p_b = {"vall_hojd_m": 0.4, "klimatfaktor": 1.2}
    sha_a = berakna_punkt_sha256(mall, p_a)
    sha_b = berakna_punkt_sha256(mall, p_b)
    motor = FlodenMotor("statisk")
    res_a = motor.kor(syntetisk_motor_indata, {"regn_mm": 40.0}, [m1], sha_a)
    res_b = motor.kor(syntetisk_motor_indata, {"regn_mm": 40.0}, [m2], sha_b)

    # 2. Sequence punkter med fel SHA-256 (ingen tyst positionsmatchning)
    with pytest.raises(SurrogatFel):
        skriv_forskningsdataset([res_a], mall, tmp_path / "fel_seq", punkter=[p_b])

    # 3. Mapping punkter med felaktig nyckel eller saknad punkt_sha256
    with pytest.raises(SurrogatFel):
        skriv_forskningsdataset(
            [res_a],
            mall,
            tmp_path / "fel_map_nyckel",
            punkter={sha_b: p_a},
        )
    with pytest.raises(SurrogatFel):
        skriv_forskningsdataset(
            [res_a],
            mall,
            tmp_path / "fel_map_saknad",
            punkter={sha_b: p_b},
        )

    # 4. Olika mottagaruppsättningar mellan resultat utan explicit mottagare
    with pytest.raises(SurrogatFel):
        skriv_forskningsdataset([res_a, res_b], mall, tmp_path / "fel_mott_olika")

    # 5. Explicit mottagare som saknas i resultat
    with pytest.raises(SurrogatFel):
        skriv_forskningsdataset([res_a], mall, tmp_path / "fel_mott_saknas", mottagare=[m1, m2])


@pytest.mark.feature("f5")
def test_f5_skriv_forskningsdataset_avvisar_gis_och_reserverade_kolumner(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """Skiftlägesokänsliga förbjudna GIS- och reserverade kolumnnamn kastar `SurrogatFel`."""
    mott = [Mottagare("m1", "M1", 150008.0, 6576008.0, 0.10, radie_m=1.0)]
    motor = FlodenMotor("statisk")

    for forbjudet_namn in (
        "Geometry",
        "E_M",
        "WKB",
        "wkt",
        "Polygon",
        "Geom",
        "n_m",
        "Kortid_S",
        "MOTOR_NAMN",
        "Punkt_Sha256",
        "kvalitet",
        "Volymfel_Rel",
        "Antal_Varningar",
    ):
        mall = _enkel_mall(x_namn=forbjudet_namn)
        punkt = {forbjudet_namn: 0.2, "klimatfaktor": 1.1}
        sha = berakna_punkt_sha256(mall, punkt)
        res = motor.kor(syntetisk_motor_indata, {"regn_mm": 40.0}, mott, sha)
        with pytest.raises(SurrogatFel):
            skriv_forskningsdataset(
                [res],
                mall,
                tmp_path / f"bad_{forbjudet_namn}",
                punkter=[punkt],
                mottagare=mott,
            )


@pytest.mark.feature("f5")
def test_f5_skriv_forskningsdataset_punkter_none_och_inkludera_geometrier_true(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`punkter=None` utelämnar parametrar med varning; `inkludera_geometrier=True` ger False."""
    mall = _enkel_mall()
    mott = [Mottagare("m1", "M1", 150008.0, 6576008.0, 0.10, radie_m=1.0)]
    punkt = {"vall_hojd_m": 0.2, "klimatfaktor": 1.1}
    sha = berakna_punkt_sha256(mall, punkt)
    res = FlodenMotor("statisk").kor(syntetisk_motor_indata, {"regn_mm": 40.0}, mott, sha)

    ut_utan = tmp_path / "utan_punkter"
    filer_utan = skriv_forskningsdataset([res], mall, ut_utan, punkter=None, mottagare=None)
    tab_utan = pq.read_table(filer_utan["dataset_parquet"])
    assert "vall_hojd_m" not in tab_utan.column_names
    assert "klimatfaktor" not in tab_utan.column_names
    assert "djup_m1_m" in tab_utan.column_names

    design_utan = json.loads(filer_utan["designrum_json"].read_text(encoding="utf-8"))
    assert design_utan["gis_fri"] is True
    assert design_utan["mottagare"] == [{"mottagare_id": "m1"}]

    man_utan = las_manifest(filer_utan["run"])
    assert man_utan.parametrar["har_parametrar"] is False
    assert any("punkter=None" in v for v in man_utan.varningar)

    ut_med_geo = tmp_path / "med_geo"
    filer_geo = skriv_forskningsdataset(
        [res],
        mall,
        ut_med_geo,
        punkter=[punkt],
        mottagare=mott,
        inkludera_geometrier=True,
    )
    design_geo = json.loads(filer_geo["designrum_json"].read_text(encoding="utf-8"))
    assert design_geo["gis_fri"] is False
    assert "polygon" in design_geo["geometrier"]["vall_hojd_m"]
    assert "e_m" in design_geo["mottagare"][0]


# ---------------------------------------------------------------------------
# F6: Gränsvärden och negativ validering i pilot-CLI
# ---------------------------------------------------------------------------


@pytest.mark.feature("f6")
@pytest.mark.parametrize(
    "ogiltiga_flaggor",
    [
        ["--antal-punkter", "0"],
        ["--antal-punkter", "-2"],
        ["--slut-tid-s", "nan"],
        ["--slut-tid-s", "inf"],
        ["--slut-tid-s", "0"],
        ["--slut-tid-s", "-5"],
        ["--k1-mapp", "finns_inte_alls_k1_mapp"],
        ["--endast-statisk", "--motorer", "2d"],
        ["--motorer", "invalid"],
    ],
)
def test_f6_pilot_cli_ogiltiga_argument_ger_felkod_2(
    tmp_path: Path,
    ogiltiga_flaggor: list[str],
) -> None:
    """Ogiltiga CLI-argument till `kor_surrogat_pilot.py` ger kod 2 och tydligt stderr-fel."""
    bas_flaggor: list[str] = ["--ut-mapp", str(tmp_path / "ogiltig_ut")]
    if "--k1-mapp" not in ogiltiga_flaggor:
        bas_flaggor.extend(["--k1-mapp", str(A1_INDATA_MAPP), "--mall-typ", "enkel"])
    proc = _kor_pilot_cli([*bas_flaggor, *ogiltiga_flaggor])
    assert proc.returncode == 2
    assert proc.stderr.strip() != ""
    assert any(ord_ in proc.stderr for ord_ in ("Fel:", "error:", "invalid choice"))


@pytest.mark.feature("f6")
def test_f6_pilot_cli_slut_tid_mindre_an_varaktighet_avvisas_rent(tmp_path: Path) -> None:
    """`--slut-tid-s 10.0` med `varaktighet >= 5 min` (`300 s`) avslutas med kod 2 utan Parquet."""
    ut_mapp = tmp_path / "kort_sluttid"
    proc = _kor_pilot_cli(
        [
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--mall-typ",
            "enkel",
            "--antal-punkter",
            "1",
            "--endast-statisk",
            "--slut-tid-s",
            "10.0",
            "--ut-mapp",
            str(ut_mapp),
        ]
    )
    assert proc.returncode == 2
    assert "Fel:" in proc.stderr
    assert not (ut_mapp / "dataset.parquet").exists()


@pytest.mark.feature("f6")
def test_f6_pilot_olika_slumpfro_ger_olika_urvalspunkter(tmp_path: Path) -> None:
    """Skilda `--slumpfro` (`42` vs `99`) ger skilda designpunkter och `punkt_sha256`."""
    ut_42 = tmp_path / "fro_42"
    ut_99 = tmp_path / "fro_99"
    gem = [
        "--k1-mapp",
        str(A1_INDATA_MAPP),
        "--mall-typ",
        "enkel",
        "--antal-punkter",
        "2",
        "--endast-statisk",
    ]
    p42 = _kor_pilot_cli([*gem, "--slumpfro", "42", "--ut-mapp", str(ut_42)])
    p99 = _kor_pilot_cli([*gem, "--slumpfro", "99", "--ut-mapp", str(ut_99)])
    assert p42.returncode == 0, p42.stderr
    assert p99.returncode == 0, p99.stderr

    t42 = pq.read_table(ut_42 / "dataset.parquet").to_pydict()
    t99 = pq.read_table(ut_99 / "dataset.parquet").to_pydict()
    assert t42["punkt_sha256"] != t99["punkt_sha256"]
    assert t42["magasin_djup_m"] != t99["magasin_djup_m"]


@pytest.mark.feature("f6")
def test_f6_pilot_muterar_aldrig_kallfiler_i_k1_mapp(tmp_path: Path) -> None:
    """`kor_surrogat_pilot.py` muterar inga indatafiler i K1-källmappen."""
    fore = {
        p.name: sha256_fil(p)
        for p in sorted(A1_INDATA_MAPP.iterdir())
        if p.is_file()
    }
    ut_mapp = tmp_path / "oforandrad_k1"
    proc = _kor_pilot_cli(
        [
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--mall-typ",
            "enkel",
            "--antal-punkter",
            "1",
            "--endast-statisk",
            "--ut-mapp",
            str(ut_mapp),
        ]
    )
    assert proc.returncode == 0, proc.stderr

    efter = {
        p.name: sha256_fil(p)
        for p in sorted(A1_INDATA_MAPP.iterdir())
        if p.is_file()
    }
    assert efter == fore


@pytest.mark.feature("f6")
def test_f6_pilot_biblioteks_api_minimal_korning_lyckas(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`kor_surrogat_pilot(..., antal_punkter=1, subgrid_faktor=1, skriv_ut=False)` lyckas."""
    ut_mapp = tmp_path / "api_minimal"
    svar: dict[str, Any] = kor_surrogat_pilot(
        k1_mapp=A1_INDATA_MAPP,
        ut_mapp=ut_mapp,
        antal_punkter=1,
        slumpfro=42,
        subgrid_faktor=1,
        endast_statisk=True,
        mall_typ="enkel",
        skriv_ut=False,
    )
    fanga = capsys.readouterr()
    assert fanga.out == ""
    assert set(svar) == {"mall", "mottagare", "punkter", "resultat", "filer"}
    assert len(svar["punkter"]) == 1
    assert len(svar["resultat"]) == 1
    assert svar["filer"]["dataset_parquet"].is_file()
    assert svar["filer"]["designrum_json"].is_file()
    assert svar["filer"]["run"].is_file()


# ---------------------------------------------------------------------------
# F8: Förbjudna platshållarbetyg i STATUS.md
# ---------------------------------------------------------------------------


@pytest.mark.feature("f8")
def test_f8_status_md_saknar_forbjudna_platshallar_procentbetyg() -> None:
    """`STATUS.md` saknar förbjudna sammanfattningsbetyg (`GODKÄND (100`, `100 %)`, `100%)`)."""
    text = (REPO_ROT / "STATUS.md").read_text(encoding="utf-8")
    rubrik_match = re.search(r"^## \d{4}-\d{2}-\d{2} – Surrogat\b.*$", text, re.MULTILINE)
    assert rubrik_match is not None
    rest = text[rubrik_match.start() :]
    nasta = re.search(r"\n## \d{4}-\d{2}-\d{2} ", rest)
    surrogat_sektion = rest[: nasta.start()] if nasta is not None else rest

    for forbjuden_fras in ("GODKÄND (100", "100 %)", "100%)"):
        assert forbjuden_fras.lower() not in surrogat_sektion.lower()
        assert forbjuden_fras.lower() not in text.lower()
