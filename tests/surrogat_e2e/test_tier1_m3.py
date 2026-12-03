"""Tier 1 E2E-tester för Milstolpe M3 (F5, F6, F8) — funktionstäckning (happy path)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pyarrow.parquet as pq
import pytest

import surrogat
from gemensamt.hash import sha256_fil
from gemensamt.manifest import KONTRAKT_K0, las_manifest
from lapp.tillampa import tillampa_lapp
from surrogat import (
    BESKED_ETIKETTER,
    HAR_PYARROW,
    ByggbarhetsVillkor,
    FlodenMotor,
    GeometriSpec,
    LatinHypercubeUrval,
    MotorIndata,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    SlumpatUrval,
    UrvalsStrategi,
    berakna_punkt_sha256,
    bygg_lapp_och_regn,
    skriv_forskningsdataset,
    validera_byggbarhet,
)
from tests.surrogat_e2e._stod import A1_INDATA_MAPP, REPO_ROT

pytestmark = [pytest.mark.tier1, pytest.mark.target_milestone("m3")]

_M3_EXPORTER: tuple[str, ...] = (
    "HAR_PYARROW",
    "LatinHypercubeUrval",
    "SlumpatUrval",
    "skriv_forskningsdataset",
)

_FORBJUDNA_GIS_KOLUMNER: frozenset[str] = frozenset(
    {"geom", "geometry", "wkb", "wkt", "polygon", "e_m", "n_m"}
)


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def _skapa_begransad_mall() -> ParametriseradMall:
    return ParametriseradMall(
        mall_id="m3_urval_mall",
        bas_recept_sha256="a" * 64,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 0.8, "magasin_djup_m"),
            ParameterSpec("vall_hojd_m", "m", 0.0, 0.6, "vall_hojd_m"),
            ParameterSpec(
                "klimatfaktor",
                "-",
                1.0,
                1.5,
                "klimatfaktor",
                nivaer=(1.0, 1.25, 1.4),
            ),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="schakt_och_vall_tak",
                beskrivning="magasin_djup_m + vall_hojd_m <= 0.9",
                koefficienter={"magasin_djup_m": 1.0, "vall_hojd_m": 1.0},
                max_summa=0.9,
            ),
            ByggbarhetsVillkor(
                namn="klimat_kraver_magasin",
                beskrivning="Om klimatfaktor >= 1.4 krävs magasin_djup_m >= 0.15",
                kontroll=lambda p: p["klimatfaktor"] < 1.4 or p["magasin_djup_m"] >= 0.15,
            ),
        ),
        geometrier={
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576005.0, 150005.0, 6576009.0),
                markslag=4,
            ),
            "vall_hojd_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576010.0, 150005.0, 6576014.0),
                markslag=3,
            ),
        },
        bas_regn_mm=50.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=15.0,
        efterrinning_s=120.0,
    )


class _GenerisktDesignRum:
    """Enkelt fristående `DesignRum` (utanför `ParametriseradMall`)."""

    @property
    def parametrar(self) -> Sequence[ParameterSpec]:
        return (
            ParameterSpec("x", "m", 0.0, 1.0, "vall_hojd_m"),
            ParameterSpec("y", "-", 1.0, 1.4, "klimatfaktor", nivaer=(1.0, 1.2, 1.4)),
        )

    @property
    def villkor(self) -> Sequence[ByggbarhetsVillkor]:
        return (
            ByggbarhetsVillkor(
                namn="linjar_grans",
                beskrivning="x + 0.5 * y <= 1.3",
                koefficienter={"x": 1.0, "y": 0.5},
                max_summa=1.3,
            ),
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
# F5: Baslinjeurval och GIS-fri forskningsexport
# ---------------------------------------------------------------------------


@pytest.mark.feature("f5")
def test_f5_m3_exporter_och_urvalsstrategi_protokoll() -> None:
    """M3-symboler exporteras i `surrogat.__all__` och uppfyller `UrvalsStrategi`."""
    assert set(_M3_EXPORTER) <= set(surrogat.__all__)
    for namn in _M3_EXPORTER:
        assert hasattr(surrogat, namn)
    assert HAR_PYARROW is True

    slump = SlumpatUrval(slumpfro=7, max_forsok_faktor=50)
    lhs = LatinHypercubeUrval(slumpfro=7, max_forsok_faktor=50, scramble=False)

    assert isinstance(slump, UrvalsStrategi)
    assert isinstance(lhs, UrvalsStrategi)
    assert slump.namn == "slumpat_urval"
    assert slump.slumpfro == 7
    assert slump.max_forsok_faktor == 50
    assert lhs.namn == "latin_hypercube_urval"
    assert lhs.slumpfro == 7
    assert lhs.max_forsok_faktor == 50
    assert lhs.scramble is False


@pytest.mark.feature("f5")
def test_f5_slumpat_urval_pa_parametriserad_mall_och_generiskt_designrum() -> None:
    """`SlumpatUrval` returnerar exakt `antal` byggbara punkter inom gränser och villkor."""
    mall = _skapa_begransad_mall()
    urval = SlumpatUrval(slumpfro=42)
    punkter = urval.valj_punkter(mall, 6)

    assert len(punkter) == 6
    for punkt in punkter:
        assert set(punkt) == {"magasin_djup_m", "vall_hojd_m", "klimatfaktor"}
        assert 0.0 <= punkt["magasin_djup_m"] <= 0.8
        assert 0.0 <= punkt["vall_hojd_m"] <= 0.6
        assert punkt["klimatfaktor"] in (1.0, 1.25, 1.4)
        ok, orsaker = validera_byggbarhet(mall, punkt)
        assert ok is True, f"Icke byggbar punkt: {orsaker}"

    generiskt = _GenerisktDesignRum()
    gen_punkter = urval.valj_punkter(generiskt, 4)
    assert len(gen_punkter) == 4
    for p in gen_punkter:
        assert 0.0 <= p["x"] <= 1.0
        assert p["y"] in (1.0, 1.2, 1.4)
        assert p["x"] + 0.5 * p["y"] <= 1.3 + 1e-12


@pytest.mark.feature("f5")
def test_f5_latin_hypercube_urval_stratifiering_och_1d_deduplicering() -> None:
    """`LatinHypercubeUrval` ger exakt `antal` stratifierade, byggbara och unika 1D-punkter."""
    mall = _skapa_begransad_mall()
    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 6)

    assert len(punkter) == 6
    for punkt in punkter:
        ok, orsaker = validera_byggbarhet(mall, punkt)
        assert ok is True, f"Icke byggbar LHS-punkt: {orsaker}"

    # Obegränsat 2D-rum med n=5 ska täcka varje 1/5-stratum exakt en gång per dimension
    class _Fritt2DRum:
        @property
        def parametrar(self) -> Sequence[ParameterSpec]:
            return (
                ParameterSpec("a", "m", 0.0, 1.0, "vall_hojd_m"),
                ParameterSpec("b", "m", 0.0, 1.0, "magasin_djup_m"),
            )

        @property
        def villkor(self) -> Sequence[ByggbarhetsVillkor]:
            return ()

    strat_punkter = LatinHypercubeUrval(slumpfro=11).valj_punkter(_Fritt2DRum(), 5)
    assert len(strat_punkter) == 5
    strata_a = {min(4, int(p["a"] * 5.0)) for p in strat_punkter}
    strata_b = {min(4, int(p["b"] * 5.0)) for p in strat_punkter}
    assert strata_a == {0, 1, 2, 3, 4}
    assert strata_b == {0, 1, 2, 3, 4}

    # 1D begränsat rum med scramble=False får aldrig avge dubblettpunkter över batcher
    mall_1d = ParametriseradMall(
        mall_id="lhs_1d_unscrambled",
        bas_recept_sha256="b" * 64,
        parametrar=(ParameterSpec("vall_hojd_m", "m", 0.0, 1.0, "vall_hojd_m"),),
        villkor=(
            ByggbarhetsVillkor(
                namn="halva_intervallet",
                beskrivning="vall_hojd_m <= 0.45",
                koefficienter={"vall_hojd_m": 1.0},
                max_summa=0.45,
            ),
        ),
        geometrier={"vall_hojd_m": GeometriSpec(polygon=_rektangel(0.0, 0.0, 4.0, 4.0))},
    )
    pts_1d = LatinHypercubeUrval(slumpfro=42, scramble=False).valj_punkter(mall_1d, 5)
    assert len(pts_1d) == 5
    unika_1d = {p["vall_hojd_m"] for p in pts_1d}
    assert len(unika_1d) == 5
    assert all(0.0 <= v <= 0.45 + 1e-12 for v in unika_1d)


@pytest.mark.feature("f5")
def test_f5_reproducerbarhet_identiskt_slumpfro() -> None:
    """Identiskt `slumpfro` ger bitidentisk punktsekvens för både `SlumpatUrval` och LHS."""
    mall = _skapa_begransad_mall()

    s1 = SlumpatUrval(slumpfro=42).valj_punkter(mall, 5)
    s2 = SlumpatUrval(slumpfro=42).valj_punkter(mall, 5)
    assert s1 == s2

    l1 = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 5)
    l2 = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 5)
    assert l1 == l2


@pytest.mark.feature("f5")
def test_f5_skriv_forskningsdataset_gis_fri_parquet_designrum_och_k0(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """`skriv_forskningsdataset` ger GIS-fri Parquet, `designrum.json` och `K0/v1` `run.json`."""
    mall = _skapa_begransad_mall()
    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 3)
    mott = [
        Mottagare("sanka", "Sänka", 150008.0, 6576008.0, 0.15, radie_m=1.0, kategori="kanslig"),
        Mottagare("rygg", "Rygg", 150014.5, 6576001.5, 0.10, radie_m=0.5, kategori="granne"),
    ]
    motor = FlodenMotor("statisk")
    motor.forbered_bas(syntetisk_motor_indata, bas_recept_sha256=mall.bas_recept_sha256)

    resultat = []
    for punkt in punkter:
        lapp, regn = bygg_lapp_och_regn(mall, punkt, mall.bas_recept_sha256)
        p_sha = berakna_punkt_sha256(mall, punkt, mall.bas_recept_sha256)
        till = tillampa_lapp(
            syntetisk_motor_indata.mark_z,
            syntetisk_motor_indata.osakerhet_z,
            syntetisk_motor_indata.markslag,
            syntetisk_motor_indata.geo,
            lapp,
            bas_recept_sha256=mall.bas_recept_sha256,
        )
        resultat.append(motor.kor(till, regn, mott, p_sha))

    ut_mapp = tmp_path / "f5_export"
    filer = skriv_forskningsdataset(resultat, mall, ut_mapp, punkter=punkter, mottagare=mott)
    assert set(filer) == {"dataset_parquet", "designrum_json", "run"}
    assert all(p.is_file() for p in filer.values())

    tabell = pq.read_table(filer["dataset_parquet"])
    kolumner = set(tabell.column_names)
    assert tabell.num_rows == 3
    assert {c.lower() for c in kolumner}.isdisjoint(_FORBJUDNA_GIS_KOLUMNER)
    assert {
        "punkt_sha256",
        "motor_namn",
        "kvalitet",
        "magasin_djup_m",
        "vall_hojd_m",
        "klimatfaktor",
        "djup_sanka_m",
        "djup_rygg_m",
        "kortid_s",
        "volymfel_rel",
        "antal_varningar",
    } <= kolumner

    designrum = json.loads(filer["designrum_json"].read_text(encoding="utf-8"))
    assert designrum["kontrakt"] == "surrogat-designrum/v1"
    assert designrum["gis_fri"] is True
    for geom in designrum["geometrier"].values():
        assert "polygon" not in geom
    for mot_post in designrum["mottagare"]:
        assert "e_m" not in mot_post
        assert "n_m" not in mot_post

    manifest = las_manifest(filer["run"])
    assert manifest.kontrakt == KONTRAKT_K0
    assert manifest.modul == "surrogat.urval_bas"
    assert manifest.parametrar["har_parametrar"] is True
    assert manifest.parametrar["inkludera_geometrier"] is False
    utdata_per_roll = {post.roll: post for post in manifest.utdata}
    assert utdata_per_roll["dataset_parquet"].sha256 == sha256_fil(filer["dataset_parquet"])
    assert utdata_per_roll["designrum_json"].sha256 == sha256_fil(filer["designrum_json"])


# ---------------------------------------------------------------------------
# F6: Pilot-CLI (`tools/kor_surrogat_pilot.py`)
# ---------------------------------------------------------------------------


@pytest.mark.feature("f6")
def test_f6_pilot_cli_help_visar_alla_flaggor() -> None:
    """`kor_surrogat_pilot.py --help` returnerar 0 och dokumenterar alla CLI-flaggor."""
    proc = _kor_pilot_cli(["--help"])
    assert proc.returncode == 0
    for flagga in (
        "--k1-mapp",
        "--ut-mapp",
        "--antal-punkter",
        "--slumpfro",
        "--slut-tid-s",
        "--subgrid-faktor",
        "--endast-statisk",
        "--motorer",
        "--mall-typ",
    ):
        assert flagga in proc.stdout


@pytest.mark.feature("f6")
def test_f6_pilot_cli_a1_endast_statisk_skriver_artefakter(tmp_path: Path) -> None:
    """Pilot-CLI mot `A1_enkel_sanka` skriver `dataset.parquet`, `designrum.json` och `run.json`."""
    ut_mapp = tmp_path / "pilot_a1_statisk"
    proc = _kor_pilot_cli(
        [
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--mall-typ",
            "enkel",
            "--antal-punkter",
            "2",
            "--endast-statisk",
            "--ut-mapp",
            str(ut_mapp),
        ]
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}"
    assert (ut_mapp / "dataset.parquet").is_file()
    assert (ut_mapp / "designrum.json").is_file()
    assert (ut_mapp / "run.json").is_file()

    tabell = pq.read_table(ut_mapp / "dataset.parquet")
    assert tabell.num_rows == 2
    assert set(tabell["kvalitet"].to_pylist()) == {"statisk"}


@pytest.mark.feature("f6")
def test_f6_pilot_cli_stdout_sammanfattning_och_tabeller(tmp_path: Path) -> None:
    """Pilot-CLI skriver strukturerad sammanfattning med körtider, volymfel, besked och filer."""
    ut_mapp = tmp_path / "pilot_stdout"
    proc = _kor_pilot_cli(
        [
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--mall-typ",
            "enkel",
            "--antal-punkter",
            "2",
            "--endast-statisk",
            "--ut-mapp",
            str(ut_mapp),
        ]
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}"
    out = proc.stdout
    assert "=== Sammanfattning surrogatpilot ===" in out
    assert "Motorstatistik:" in out
    assert "Mottagardjup per motor (m):" in out
    assert "Exporterade filer:" in out
    assert "floden_statisk" in out
    assert "volymfel=" in out
    assert any(etikett in out for etikett in BESKED_ETIKETTER.values())


@pytest.mark.feature("f6")
def test_f6_pilot_cli_a1_motorer_bada_skriver_statisk_och_2d(tmp_path: Path) -> None:
    """`--motorer bada` på `A1` exporterar rader för både `floden_statisk` och `floden_2d`."""
    ut_mapp = tmp_path / "pilot_a1_bada"
    proc = _kor_pilot_cli(
        [
            "--k1-mapp",
            str(A1_INDATA_MAPP),
            "--mall-typ",
            "enkel",
            "--antal-punkter",
            "1",
            "--motorer",
            "bada",
            "--subgrid-faktor",
            "1",
            "--ut-mapp",
            str(ut_mapp),
        ]
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}"
    tabell = pq.read_table(ut_mapp / "dataset.parquet")
    assert tabell.num_rows == 2
    assert set(tabell["motor_namn"].to_pylist()) == {"floden_statisk", "floden_2d"}
    assert set(tabell["kvalitet"].to_pylist()) == {"statisk", "2d"}
    for t in tabell["kortid_s"].to_pylist():
        assert t > 0.0
    for vf in tabell["volymfel_rel"].to_pylist():
        assert vf is not None and vf < 1e-12


@pytest.mark.feature("f6")
def test_f6_pilot_determinism_identiskt_slumpfro(tmp_path: Path) -> None:
    """Två pilotkörningar med samma `--slumpfro` ger identiska parametervektorer och SHA-256."""
    ut_a = tmp_path / "det_a"
    ut_b = tmp_path / "det_b"
    gemensamma = [
        "--k1-mapp",
        str(A1_INDATA_MAPP),
        "--mall-typ",
        "enkel",
        "--antal-punkter",
        "2",
        "--slumpfro",
        "42",
        "--endast-statisk",
    ]
    proc_a = _kor_pilot_cli([*gemensamma, "--ut-mapp", str(ut_a)])
    proc_b = _kor_pilot_cli([*gemensamma, "--ut-mapp", str(ut_b)])
    assert proc_a.returncode == 0, proc_a.stderr
    assert proc_b.returncode == 0, proc_b.stderr

    tab_a = pq.read_table(ut_a / "dataset.parquet").to_pydict()
    tab_b = pq.read_table(ut_b / "dataset.parquet").to_pydict()

    assert tab_a["punkt_sha256"] == tab_b["punkt_sha256"]
    assert tab_a["magasin_djup_m"] == tab_b["magasin_djup_m"]
    assert tab_a["klimatfaktor"] == tab_b["klimatfaktor"]
    assert all(t > 0.0 for t in tab_a["kortid_s"])
    assert all(t > 0.0 for t in tab_b["kortid_s"])


# ---------------------------------------------------------------------------
# F8: STATUS.md-efterlevnad
# ---------------------------------------------------------------------------


@pytest.mark.feature("f8")
def test_f8_status_md_har_daterad_surrogatpost_med_alla_uppmattningar() -> None:
    """`STATUS.md` har daterad `Surrogat`-post med `Gjort:`, `Mätt:`, `Öppet:`, `Nästa:`."""
    status_fil = REPO_ROT / "STATUS.md"
    assert status_fil.is_file()
    text = status_fil.read_text(encoding="utf-8")

    rubrik_match = re.search(r"^## \d{4}-\d{2}-\d{2} – Surrogat\b.*$", text, re.MULTILINE)
    assert rubrik_match is not None, "Saknar daterad 'Surrogat'-post i STATUS.md"

    rest = text[rubrik_match.start() :]
    nasta_post = re.search(r"\n## \d{4}-\d{2}-\d{2} ", rest)
    sektion = rest[: nasta_post.start()] if nasta_post is not None else rest

    for nyckelord in ("Gjort:", "Mätt:", "Öppet:", "Nästa:"):
        assert nyckelord in sektion, f"Surrogat-posten i STATUS.md saknar {nyckelord!r}"

    matt_del = sektion.split("Mätt:", 1)[1].split("Öppet:", 1)[0]
    for mat_krav in ("pytest", "ruff", "mypy", "floden testsvit", "goteborg-guldheden"):
        assert mat_krav in matt_del, f"Mätt-sektionen saknar verkligt mätvärde för {mat_krav!r}"
    assert "floden_statisk" in matt_del
    assert "floden_2d" in matt_del
    assert re.search(r"\d+\.\d+\s*s", matt_del) is not None
