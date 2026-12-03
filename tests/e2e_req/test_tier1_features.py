"""Tier 1 E2E tests — isolated feature verification for F1–F13 (opaque-box)."""

from __future__ import annotations

import ast
import csv
import gzip
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.e2e_req.conftest import (
    CLOSED_DATA_MARKERS,
    GOTEBORG_ORIGO_E,
    GOTEBORG_ORIGO_N,
    LOCKED_SHA256,
    GbgProjektMiljo,
    las_docx_text,
    las_pdf_text,
    polla_rapportjobb,
    skapa_k20_buller_korning,
    skapa_k20_luft_korning,
    verifiera_lasta_sha256,
)

from buller.losare_k21 import (
    NORD2000_KONFORM,
    BullerNord2000,
)
from buller.nord2000.karna import Nord2000Karna
from floden.cli import main as floden_main
from karna.analyslosare import LosarKontext
from karna.batch import TILLATNA_MODULER
from karna.luft_losare import LuftHalt, LuftVindkomfort
from karna.rutscenario import RutScenario, las_bas
from mikroklimat import berakna_tmrt, berakna_utci
from rapport.fragekatalog import FLODEN_FORMAGA, STANDARD_KATALOG
from rapport.skisskontroll import kontrollera_skissrapport as kontrollera_rapport
from surrogat import (
    FlodenMotor,
    Mottagare,
    extrahera_mottagardjup,
    klassificera_besked,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _hitta_goteborg_exempel(repo_root: Path) -> list[Path]:
    """Discover reproducible multi-domain Gothenburg bundles under `exempel/` or `examples/`."""
    kandidater: list[Path] = []
    for rot_namn in ("exempel", "examples"):
        rot = repo_root / rot_namn
        if not rot.is_dir():
            continue
        for sub in sorted(rot.iterdir()):
            if not sub.is_dir() or sub.name in ("a1", "fragor"):
                continue
            if any(
                (sub / fil).exists()
                for fil in ("README.md", "sammanfattning.json", "sammanfattning.md", "kor.py")
            ) or list(sub.glob("**/run.json")):
                kandidater.append(sub)
    return kandidater


def _hitta_bristdokument(repo_root: Path) -> list[Path]:
    """Find deficiency documentation covering both buller and luft model limitations in `docs/`."""
    docs_dir = repo_root / "docs"
    if not docs_dir.is_dir():
        return []
    traffar: list[Path] = []
    for md in sorted(docs_dir.glob("*.md")):
        namn_low = md.name.lower()
        if ("buller" in namn_low and "luft" in namn_low) or "brist" in namn_low:
            traffar.append(md)
    if traffar:
        return traffar
    # Also scan top-level docs/*.md for an explicit combined buller+luft utredningsunderlag section
    for md in sorted(docs_dir.glob("*.md")):
        txt = md.read_text(encoding="utf-8", errors="replace").lower()
        if "utredningsunderlag" in txt and "buller" in txt and "luft" in txt and "brist" in txt:
            traffar.append(md)
    return traffar


def _spara_scenario(
    miljo: GbgProjektMiljo,
    slug: str,
    namn: str,
    andringar: list[dict[str, Any]],
) -> dict[str, Any]:
    status, data = miljo.anropa(
        "POST",
        f"/api/kartverktyg/{miljo.projekt_id}/scenarier/{slug}",
        {"namn": namn, "beskrivning": f"E2E-req {namn}", "andringar": andringar},
    )
    assert status == 200, f"Kunde inte spara scenario '{slug}': {status} {data}"
    return data


def _kor_buller_k21(tile_dir: Path, utmapp: Path) -> Any:
    e0, n0 = GOTEBORG_ORIGO_E, GOTEBORG_ORIGO_N
    losare = BullerNord2000()
    param = losare.validera_parametrar(
        {
            "vagsegment": [
                {
                    "id": "gbg_gata_1",
                    "koordinater": [[e0 + 4.0, n0 + 8.0], [e0 + 44.0, n0 + 8.0]],
                    "adt_fordon_dygn": 6000,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 8.0,
                }
            ],
            "raster_cell_m": 4.0,
            "fasad_steg_m": 8.0,
            "max_vaningar": 2,
            "reflexordning": 0,
        }
    )
    sc = RutScenario(id="bas", nyckel="bas", rutor=las_bas(tile_dir))
    utmapp.mkdir(parents=True, exist_ok=True)
    return losare.kor(
        LosarKontext(utmapp=utmapp, scenario=sc, parametrar=param, indata={}, beroenden={})
    )


# ===========================================================================
# F1 (M1): feat/surrogat-grundmodul committed & untracked pilot data excluded
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t1_surrogat_commit_and_tracked_package(repo_root: Path) -> None:
    log_res = _git(repo_root, "log", "main", "--grep=surrogat", "--oneline", "-n", "10")
    assert log_res.returncode == 0
    assert "surrogat" in log_res.stdout.lower()
    tracked = _git(repo_root, "ls-files", "src/surrogat", "tools/kor_surrogat_pilot.py")
    assert tracked.returncode == 0
    files = set(tracked.stdout.splitlines())
    assert "src/surrogat/__init__.py" in files
    assert "tools/kor_surrogat_pilot.py" in files


@pytest.mark.tier1
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t1_surrogat_floden_motor_synthetic_gbg(gbg_k1_tile_factory: Any) -> None:
    from testsvit.k1_io import las_geotiff

    tile_dir = gbg_k1_tile_factory(storlek_px=20, dx_m=2.0)
    mark, geo = las_geotiff(tile_dir / "mark.tif")
    slag, _ = las_geotiff(tile_dir / "markslag.tif")
    motor = FlodenMotor(kvalitet="statisk")
    mott = Mottagare(
        mottagare_id="gbg_entrepunkt",
        namn="Göteborg entré",
        kategori="kanslig",
        e_m=GOTEBORG_ORIGO_E + 20.0,
        n_m=GOTEBORG_ORIGO_N + 20.0,
        gransvarde_m=0.20,
    )
    djup = np.full(mark.shape, 0.05, dtype=np.float64)
    vals = extrahera_mottagardjup(djup, slag, geo, [mott])
    val = vals[mott.mottagare_id]
    assert val == pytest.approx(0.05, abs=1e-6)
    assert klassificera_besked(val, val, mott.gransvarde_m) == "under"
    assert motor.namn == "floden_statisk"


@pytest.mark.tier1
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t1_surrogat_pilot_cli_help(repo_root: Path) -> None:
    res = subprocess.run(
        [sys.executable, str(repo_root / "tools" / "kor_surrogat_pilot.py"), "--help"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0
    assert "--ut-mapp" in res.stdout


@pytest.mark.tier1
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t1_surrogat_pilot_data_remains_untracked(repo_root: Path) -> None:
    tracked = _git(repo_root, "ls-files", "data/lokal/surrogat_pilot_guldheden")
    assert tracked.returncode == 0
    assert tracked.stdout.strip() == ""


@pytest.mark.tier1
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t1_surrogat_isolated_from_webb_and_mcp(repo_root: Path) -> None:
    for py_file in sorted((repo_root / "src" / "surrogat").glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(("webb", "floden_mcp"))
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(("webb", "floden_mcp"))


# ===========================================================================
# F2 (M1): All 5 branches merged onto main
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t1_git_head_is_main_and_clean(repo_root: Path) -> None:
    branch = _git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
    assert branch.returncode == 0
    assert branch.stdout.strip() == "main"
    st = _git(repo_root, "status", "--porcelain")
    assert st.returncode == 0
    assert st.stdout.strip() == "", f"Arbetskatalogen är inte ren:\n{st.stdout}"


@pytest.mark.tier1
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t1_all_five_branches_merged_on_main(repo_root: Path) -> None:
    merges = _git(repo_root, "log", "main", "--merges", "--oneline", "-n", "40")
    assert merges.returncode == 0
    text = merges.stdout
    for namn in (
        "feat/klimat-utci-fix",
        "feat/validering-dagsljus-a13",
        "feat/validering-skyfall-a13",
        "feat/validering-mellanskikt",
        "feat/surrogat-grundmodul",
    ):
        assert namn in text, f"Saknar merge-commit för {namn} på main"


@pytest.mark.tier1
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t1_mikroklimat_tmrt_utci_executes() -> None:
    svf = np.full((6, 6), 0.75, dtype=np.float64)
    skugga = np.ones((6, 6), dtype=np.float64)
    tmrt = berakna_tmrt(
        svf=svf,
        skuggmask=skugga,
        solhojd_rad=np.radians(45.0),
        sol_direkt_w_m2=650.0,
        sol_diffus_w_m2=120.0,
        t_luft_c=24.0,
        relativ_fuktighet_pct=50.0,
    )
    utci = berakna_utci(
        t_luft_c=24.0,
        t_mrt_c=tmrt.t_mrt_c,
        vind_10m_m_s=2.0,
        relativ_fuktighet_pct=50.0,
    )
    assert np.all(np.isfinite(utci.utci_c))
    assert float(np.mean(utci.utci_c)) > 20.0


@pytest.mark.tier1
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t1_a13_validation_tools_present_on_main(repo_root: Path) -> None:
    assert (repo_root / "tools" / "validera_radiance.py").is_file()
    assert (repo_root / "tools" / "jamfor_smhi_skyfall.py").is_file()
    gp_readme = (
        repo_root / "docs" / "validering" / "granskningspaket-skyfall-dagsljus" / "README.md"
    )
    assert gp_readme.is_file()


@pytest.mark.tier1
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t1_mellanskikt_docs_present_on_main(repo_root: Path) -> None:
    assert (repo_root / "docs" / "validering" / "intervall-forslag-notat.md").is_file()
    assert (repo_root / "docs" / "VANTAR-PA-JOEL.md").is_file()


# ===========================================================================
# F3 (M1): Worktree cleanup
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t1_no_floden_wt_directories_exist(repo_root: Path) -> None:
    parent = repo_root.parent
    kvarvarande = [p for p in parent.glob("floden-wt-*") if p.exists()]
    assert kvarvarande == [], f"Kvarvarande worktrees: {kvarvarande}"


@pytest.mark.tier1
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t1_single_git_worktree_registered(repo_root: Path) -> None:
    res = _git(repo_root, "worktree", "list", "--porcelain")
    assert res.returncode == 0
    worktrees = [line for line in res.stdout.splitlines() if line.startswith("worktree ")]
    assert len(worktrees) == 1
    assert worktrees[0].endswith("/floden")


@pytest.mark.tier1
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t1_main_webb_node_modules_intact(repo_root: Path) -> None:
    nm = repo_root / "webb" / "node_modules"
    assert nm.is_dir()
    assert not nm.is_symlink()
    assert (nm / ".bin" / "vite").exists()


@pytest.mark.tier1
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t1_git_worktree_prune_clean(repo_root: Path) -> None:
    res = _git(repo_root, "worktree", "prune", "--dry-run")
    assert res.returncode == 0
    assert res.stdout.strip() == ""


@pytest.mark.tier1
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t1_no_broken_symlinks_in_repo(repo_root: Path) -> None:
    for rot in (repo_root / "src", repo_root / "webb" / "src"):
        for p in rot.rglob("*"):
            if p.is_symlink():
                assert p.exists(), f"Trasig symlänk: {p}"


# ===========================================================================
# F4 (M1): Rust binaries, CLI, testsvit & Web/API baseline health
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t1_floden_cli_help_succeeds(repo_root: Path) -> None:
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "floden"), "--help"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0
    for cmd in ("markmodell", "sankgraf", "kor", "testsvit", "fraga", "dagsljus", "luft", "webb"):
        assert cmd in res.stdout


@pytest.mark.tier1
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t1_all_four_rust_release_binaries_exist_and_run(repo_root: Path) -> None:
    binaries = (
        repo_root / "tools" / "lasclip" / "target" / "release" / "lasclip",
        repo_root / "rust" / "tvad_karna" / "target" / "release" / "tvad_karna",
        repo_root / "rust" / "sankgraf_karna" / "target" / "release" / "sankgraf_karna",
        repo_root / "rust" / "buller_karna" / "target" / "release" / "buller_karna",
    )
    for b in binaries:
        assert b.is_file() and os.access(b, os.X_OK), f"Saknar körbar Rust-binär: {b}"
        if b.name in ("lasclip", "tvad_karna"):
            res = subprocess.run([str(b)], capture_output=True, text=True, check=False)
            assert f"Användning: {b.name}" in (res.stdout + res.stderr)
        else:
            res = subprocess.run([str(b), "--version"], capture_output=True, text=True, check=False)
            assert res.returncode == 0, f"{b.name} --version misslyckades: {res.stderr}"


@pytest.mark.tier1
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t1_floden_testsvit_passes(repo_root: Path) -> None:
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "floden"), "testsvit"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "18/18 testfall passerade" in res.stdout or "GODKÄND" in res.stdout


@pytest.mark.tier1
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t1_floden_testsvit_grupp_d_passes(repo_root: Path) -> None:
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "floden"), "testsvit", "--grupp", "D"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert (
        "18/18 testfall passerade" in res.stdout
        or "GODKAND" in res.stdout
        or "GODKÄND" in res.stdout
    )


@pytest.mark.tier1
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t1_webb_api_halsa_and_ts_typecheck(
    gbg_project_app: GbgProjektMiljo, repo_root: Path
) -> None:
    status, data = gbg_project_app.anropa("GET", "/api/halsa")
    assert status == 200
    assert data["status"] == "ok"
    assert data["epsg"] == 3011
    assert data["hojdsystem"] == "RH 2000"
    ts_res = subprocess.run(
        ["npm", "--prefix", str(repo_root / "webb"), "run", "typecheck"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ts_res.returncode == 0, ts_res.stdout + ts_res.stderr


# ===========================================================================
# F5 (M2): Cross-module integration & post-merge coherence
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t1_omraden_and_lager_a1_api(gbg_project_app: GbgProjektMiljo) -> None:
    st_list, data_list = gbg_project_app.anropa("GET", "/api/omraden")
    assert st_list == 200
    assert len(data_list["omraden"]) >= 1
    omrade_id = data_list["omraden"][0]["omrade_id"]
    st_lager, data_lager = gbg_project_app.anropa("GET", f"/api/omraden/{omrade_id}/lager")
    assert st_lager == 200
    assert data_lager["epsg"] == 3011
    assert "bas_max_djup" in data_lager


@pytest.mark.tier1
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t1_gyf_and_varmestress_on_gbg_project(gbg_project_app: GbgProjektMiljo) -> None:
    st_gyf, gyf = gbg_project_app.anropa(
        "POST",
        "/api/analys/gyf",
        {"omrade_id": gbg_project_app.projekt_id, "profil": "goteborg"},
    )
    assert st_gyf == 200, gyf
    assert gyf["fore"]["gyf"] >= 0.0
    st_utci, utci = gbg_project_app.anropa(
        "POST",
        "/api/analys/varmestress",
        {
            "omrade_id": gbg_project_app.projekt_id,
            "t_luft_c": 26.0,
            "vind_10m_m_s": 2.5,
            "relativ_fuktighet_pct": 50.0,
            "sol_direkt_w_m2": 600.0,
            "sol_diffus_w_m2": 120.0,
            "solhojd_grad": 50.0,
        },
    )
    assert st_utci == 200, utci
    assert "utci_medel_c" in utci or "sammanfattning" in utci


@pytest.mark.tier1
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t1_ekologi_get_and_post_consistent(gbg_project_app: GbgProjektMiljo) -> None:
    st_get, d_get = gbg_project_app.anropa(
        "GET",
        f"/api/analys/ekologi?omrade_id={gbg_project_app.projekt_id}",
    )
    assert st_get == 200, d_get
    st_post, d_post = gbg_project_app.anropa(
        "POST",
        "/api/analys/ekologi",
        {"omrade_id": gbg_project_app.projekt_id},
    )
    assert st_post == 200, d_post
    assert d_get["format"] == d_post["format"]


@pytest.mark.tier1
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t1_bifurkation_and_intervall_consistent(gbg_project_app: GbgProjektMiljo) -> None:
    st_bif, d_bif = gbg_project_app.anropa(
        "POST",
        "/api/analys/bifurkationer",
        {"omrade_id": gbg_project_app.projekt_id},
    )
    assert st_bif == 200, d_bif
    st_iv, d_iv = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {"omrade_id": gbg_project_app.projekt_id},
    )
    assert st_iv == 200, d_iv
    assert d_iv["max_volymfel_rel"] < 0.001
    assert d_iv["sammanfattning"]["antal_noder"] >= 1


@pytest.mark.tier1
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t1_rust_backed_testsvit_executes(repo_root: Path) -> None:
    env = dict(os.environ)
    env["FLODEN_SANKGRAF_RUST"] = "1"
    env["FLODEN_KRAV_RUST_SANKGRAF"] = "1"
    env["FLODEN_SANKGRAF_KARNA"] = str(
        repo_root / "rust" / "sankgraf_karna" / "target" / "release" / "sankgraf_karna"
    )
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "floden"), "testsvit", "--grupp", "A"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr


# ===========================================================================
# F6 (M2): Monotone interval analysis on drawn proposals (`efter`)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t1_intervall_scenario_none_bit_identical(gbg_project_app: GbgProjektMiljo) -> None:
    st0, d0 = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {"omrade_id": gbg_project_app.projekt_id},
    )
    st1, d1 = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": None},
    )
    assert st0 == 200 and st1 == 200
    d0.pop("kortid_s", None)
    d1.pop("kortid_s", None)
    assert d0 == d1
    assert d0["format"] == "floden-vatten-intervall/v1"


@pytest.mark.tier1
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t1_svf_intervall_scenario_none_bit_identical(gbg_project_app: GbgProjektMiljo) -> None:
    st0, d0 = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": gbg_project_app.projekt_id},
    )
    st1, d1 = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": None},
    )
    assert st0 == 200 and st1 == 200
    assert d0 == d1
    assert d0["format"] == "floden-dagsljus-svf-intervall/v1"


@pytest.mark.tier1
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t1_svf_intervall_nytt_hus_lowers_svf_max_medel(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    _spara_scenario(
        gbg_project_app,
        "nytt-hus",
        "Nytt höghus",
        [
            {
                "typ": "byggnad_ny",
                "andring_id": "ny_hoghus_1",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [e0 + 36.0, n0 + 36.0],
                            [e0 + 56.0, n0 + 36.0],
                            [e0 + 56.0, n0 + 56.0],
                            [e0 + 36.0, n0 + 56.0],
                            [e0 + 36.0, n0 + 36.0],
                        ]
                    ],
                },
                "egenskaper": {"hojd_m": 24.0},
            }
        ],
    )
    st_fore, d_fore = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": gbg_project_app.projekt_id},
    )
    st_efter, d_efter = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": "nytt-hus"},
    )
    assert st_fore == 200 and st_efter == 200, (d_fore, d_efter)
    assert d_efter.get("scenario") == "nytt-hus"
    assert d_efter.get("lage") == "efter"
    assert d_efter["svf_max_medel"] < d_fore["svf_max_medel"]
    gem = d_efter["gemensam_oppen_mark"]
    assert gem["antal_celler"] > 0
    assert gem["antal_nya_byggceller"] > 0
    ms = d_efter["yttre_minkowski_skillnad"]
    assert ms["mask"] == "gemensam_oppen_mark"
    assert ms["ar_yttre_minkowski_grans"] is True
    assert ms["garanterad_snave_monoton"] is False


@pytest.mark.tier1
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t1_svf_intervall_rivet_hus_raises_svf_min_medel(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    _spara_scenario(
        gbg_project_app,
        "riv-hus",
        "Riv befintligt hus",
        [
            {
                "typ": "byggnad_bort",
                "andring_id": "riv_bef_1",
                "egenskaper": {"byggnads_id": gbg_project_app.byggnad_bef_id},
            }
        ],
    )
    st_fore, d_fore = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": gbg_project_app.projekt_id},
    )
    st_efter, d_efter = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": "riv-hus"},
    )
    assert st_fore == 200 and st_efter == 200, (d_fore, d_efter)
    assert d_efter.get("scenario") == "riv-hus"
    assert d_efter["svf_min_medel"] > d_fore["svf_min_medel"]
    gem = d_efter["gemensam_oppen_mark"]
    assert gem["antal_celler"] > 0
    assert gem["antal_rivna_byggceller"] > 0
    ms = d_efter["yttre_minkowski_skillnad"]
    assert ms["mask"] == "gemensam_oppen_mark"
    assert ms["ar_yttre_minkowski_grans"] is True
    assert ms["garanterad_snave_monoton"] is False


@pytest.mark.tier1
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t1_vatten_intervall_efter_recomputes_graph_and_minkowski_label(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    _spara_scenario(
        gbg_project_app,
        "vatten-forslag",
        "Nytt hus och vall",
        [
            {
                "typ": "byggnad_ny",
                "andring_id": "ny_vatten_hus",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [e0 + 20.0, n0 + 18.0],
                            [e0 + 32.0, n0 + 18.0],
                            [e0 + 32.0, n0 + 30.0],
                            [e0 + 20.0, n0 + 30.0],
                            [e0 + 20.0, n0 + 18.0],
                        ]
                    ],
                },
                "egenskaper": {"hojd_m": 12.0},
            }
        ],
    )
    st, d = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {
            "omrade_id": gbg_project_app.projekt_id,
            "scenario": "vatten-forslag",
            "entreer": [
                {
                    "entre_id": "gbg_entre_1",
                    "e_m": e0 + 24.0,
                    "n_m": n0 + 24.0,
                    "gransdjup_m": 0.10,
                }
            ],
        },
    )
    assert st == 200, d
    assert d.get("scenario") == "vatten-forslag"
    assert d.get("lage") == "efter"
    assert d["max_volymfel_rel"] < 0.001
    assert "fore" in d and "efter" in d
    ms = d["yttre_minkowski_skillnad"]
    assert ms["ar_yttre_minkowski_grans"] is True
    assert ms["garanterad_snave_monoton"] is False
    assert "minkowski" in ms["forklaring"].lower()
    # Trap #2: coordinate-based entré comparison (no raw nod_id matching)
    assert "entreer" in d and len(d["entreer"]) == 1
    ep = d["entreer"][0]
    assert ep["entre_id"] == "gbg_entre_1"
    assert ep["e_m"] == pytest.approx(e0 + 24.0)
    assert ep["n_m"] == pytest.approx(n0 + 24.0)
    assert "fore" in ep
    ep_ms = ep["yttre_minkowski_skillnad"]
    assert ep_ms["ar_yttre_minkowski_grans"] is True
    assert ep_ms["garanterad_snave_monoton"] is False
    assert ep_ms["diff_min_m"] == pytest.approx(ep["min_maxdjup_m"] - ep["fore"]["max_maxdjup_m"])
    assert ep_ms["diff_max_m"] == pytest.approx(ep["max_maxdjup_m"] - ep["fore"]["min_maxdjup_m"])


@pytest.mark.tier1
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t1_webb_kartapi_passes_scenario_and_stays_under_2000_lines(repo_root: Path) -> None:
    kartapi = (repo_root / "webb" / "src" / "karta" / "kartapi.ts").read_text(encoding="utf-8")
    # Both hamtaVattenIntervall and hamtaSvfIntervall must accept `scenario`
    m_vatten = re.search(
        r"hamtaVattenIntervall\s*=\s*\((.*?)\)\s*:", kartapi, flags=re.DOTALL
    )
    m_svf = re.search(
        r"hamtaSvfIntervall\s*=\s*\((.*?)\)\s*:", kartapi, flags=re.DOTALL
    )
    assert m_vatten is not None and "scenario" in m_vatten.group(1)
    assert m_svf is not None and "scenario" in m_svf.group(1)
    api_analys = repo_root / "src" / "webb" / "api_analys.py"
    assert len(api_analys.read_text(encoding="utf-8").splitlines()) < 2000


# ===========================================================================
# F7 (M3): Local GPU execution path for buller and luft
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t1_luft_losare_forwards_backend_and_metod() -> None:
    vind_losare = LuftVindkomfort()
    halt_losare = LuftHalt()
    pv = vind_losare.validera_parametrar({"backend": "numpy", "metod": "snabbvind"})
    ph = halt_losare.validera_parametrar({"backend": "numpy", "metod": "snabbvind"})
    assert pv["backend"] == "numpy"
    assert pv["metod"] == "snabbvind"
    assert ph["backend"] == "numpy"
    assert ph["metod"] == "snabbvind"


@pytest.mark.tier1
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t1_floden_luft_demo_cli_executes(
    gbg_k1_tile_factory: Any, tmp_path: Path
) -> None:
    tile = gbg_k1_tile_factory(storlek_px=12, dx_m=2.0)
    ut = tmp_path / "luft_vind_ut"
    rc = floden_main(
        [
            "luft",
            "vind",
            "--byggnader",
            str(tile / "mark.tif"),
            "--ut",
            str(ut),
            "--riktningar",
            "2",
            "--dx",
            "6.0",
            "--genomstromningar",
            "0.5",
            "--backend",
            "numpy",
        ]
    )
    assert rc == 0
    assert any(ut.iterdir())


@pytest.mark.tier1
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t1_local_gpu_or_hardware_diagnostics_exposed_for_buller_and_luft() -> None:
    from buller.gpu_karna import gpu_buller_tillganglig, valj_buller_enhet
    from buller.gpu_karna import wgpu_tillganglig as buller_wgpu_tillganglig
    from gemensamt.gpu import cuda_tillganglig, gpu_diagnostik
    from luft.backend import valj_backend as luft_valj_backend

    diag = gpu_diagnostik()
    for key in (
        "cuda_tillganglig",
        "wgpu_tillganglig",
        "rekommenderad_berakningsplats",
    ):
        assert key in diag
    plats = str(diag["rekommenderad_berakningsplats"])
    assert plats and any(tok in plats for tok in ("cuda_", "wgpu_", "cpu_"))

    buller_enhet = valj_buller_enhet("auto")
    luft_backend = luft_valj_backend("auto")
    if cuda_tillganglig():
        assert buller_enhet == "cuda"
        assert luft_backend == "cupy"
        assert "cupy" in LuftVindkomfort().validera_parametrar({"backend": "cupy"})["backend"]
    elif diag["wgpu_tillganglig"]:
        assert buller_wgpu_tillganglig() is True
        assert gpu_buller_tillganglig()["wgpu"] is True
        assert buller_enhet == "wgpu"
        assert luft_backend == "wgpu"
        assert plats.startswith("wgpu_")
        adapter = diag.get("wgpu_adapter") or {}
        assert str(adapter.get("device", "")).strip() != ""
    else:
        assert buller_enhet == "cpu"
        assert luft_backend == "numpy"
        assert plats == "cpu_f64"


@pytest.mark.tier1
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t1_buller_k21_executes_with_skiss_metadata(
    gbg_k1_tile_factory: Any, tmp_path: Path
) -> None:
    tile = gbg_k1_tile_factory(storlek_px=24, dx_m=2.0)
    ut = _kor_buller_k21(tile, tmp_path / "buller_ut")
    assert "ekvivalent_ljudniva" in ut.filer
    assert (tmp_path / "buller_ut" / ut.filer["ekvivalent_ljudniva"]).is_file()
    assert NORD2000_KONFORM is False
    assert ut.matvarden.get("nord2000_konform") is False


@pytest.mark.tier1
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t1_luft_snabbvind_and_buller_rust_cpu_parity(
    gbg_k1_tile_factory: Any, tmp_path: Path
) -> None:
    from buller.akustik.baslinje import BaslinjeKarna
    from buller.gpu_karna import berakna_baslinje_batch_gpu
    from buller.rust_brygga import berakna_p2p_batch_rust, rust_tillganglig
    from buller.scen.profil import Profilbatch
    from buller.typer import Terrangprofil, Vader
    from luft.backend import valj_backend as luft_valj_backend
    from luft.geometri import voxelisera
    from luft.lbm import LbmParametrar, kor_les
    from luft.typer import Inflode

    tile = gbg_k1_tile_factory(storlek_px=20, dx_m=2.0)
    sc = RutScenario(id="bas", nyckel="bas", rutor=las_bas(tile))
    vader = tmp_path / "vader.csv"
    vader.write_text("tid,vindriktning_grad,vindhastighet_m_s\n0,270,5.0\n", encoding="utf-8")
    losare = LuftVindkomfort()
    param = losare.validera_parametrar(
        {
            "dx_m": 6.0,
            "riktningar": 2,
            "backend": "numpy",
            "metod": "snabbvind",
            "genomstromningar": 0.5,
        }
    )
    utmapp = tmp_path / "luft_ut"
    utmapp.mkdir()
    ut = losare.kor(
        LosarKontext(
            utmapp=utmapp,
            scenario=sc,
            parametrar=param,
            indata={"vader": vader},
            beroenden={},
        )
    )
    assert "komfortklass" in ut.filer

    # Luft D3Q19 CPU vs auto GPU parity
    hojd = np.zeros((16, 12), dtype=np.float64)
    hojd[6:10, 4:8] = 12.0
    grid = voxelisera(
        hojd,
        dx_m=4.0,
        hojd_doman_m=28.0,
        raster_dx_m=4.0,
        raster_origo_x_m=0.0,
        raster_origo_y_m=48.0,
        buffert_uppstroms_m=16.0,
        buffert_nedstroms_m=32.0,
        buffert_sidor_m=12.0,
    )
    infl = Inflode(5.0, 10.0, 0.5)
    lbm_p = LbmParametrar(upprampning_genomstromningar=0.5, medel_genomstromningar=0.5)
    res_l_cpu = kor_les(grid, infl, lbm_p, backend="numpy")
    res_l_auto = kor_les(grid, infl, lbm_p, backend=luft_valj_backend("auto"))
    rel_l2 = float(
        np.linalg.norm(res_l_cpu.u_m_s - res_l_auto.u_m_s)
        / max(float(np.linalg.norm(res_l_cpu.u_m_s)), 1e-12)
    )
    assert rel_l2 < 1e-4

    # Buller Rust vs Python/CPU parity + Baslinje GPU vs CPU parity
    assert rust_tillganglig()
    profs = [
        Terrangprofil(
            np.linspace(0.0, 100.0, 11),
            np.zeros(11),
            np.full(10, 200.0),
            np.zeros(10),
            0.5,
            2.0,
        ),
        Terrangprofil(
            np.array([0.0, 20.0, 20.5, 21.0, 80.0]),
            np.array([10.0, 10.0, 15.0, 10.0, 10.0]),
            np.full(4, 200.0),
            np.zeros(4),
            0.5,
            2.0,
        ),
    ]
    v_hom = Vader()
    py_res = np.vstack([Nord2000Karna().overforing_db(p, v_hom) for p in profs])
    rust_res, reserv = berakna_p2p_batch_rust(profs, [v_hom])
    assert reserv == 0
    np.testing.assert_allclose(rust_res[:, 0, :], py_res, atol=1e-6)

    batch = Profilbatch(
        x_m=np.concatenate([p.x_m for p in profs]),
        z_m=np.concatenate([p.z_m for p in profs]),
        flodesresistivitet_kNsm4=np.concatenate([p.flodesresistivitet_kNsm4 for p in profs]),
        rahet_m=np.concatenate([p.rahet_m for p in profs]),
        start=np.array([0, 11, 16], dtype=np.int64),
        kalla_hojd_m=np.array([p.kalla_hojd_m for p in profs]),
        mottagare_hojd_m=np.array([p.mottagare_hojd_m for p in profs]),
        okant_markslag=np.zeros(2, dtype=np.bool_),
    )
    bk_cpu = np.vstack([BaslinjeKarna().overforing_db(p, v_hom) for p in profs])
    bk_auto, _, _ = berakna_baslinje_batch_gpu(batch, v_hom, enhet="auto")
    assert float(np.max(np.abs(bk_cpu - bk_auto))) < 0.05


# ===========================================================================
# F8 (M3): Google Colab CUDA GPU execution path for buller and luft
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t1_colab_forberakna_clean_of_stockholm_and_runs_help(repo_root: Path) -> None:
    colab_py = repo_root / "scripts" / "colab_forberakna.py"
    txt = colab_py.read_text(encoding="utf-8")
    assert "stockholm.geojson" not in txt.lower()
    res = subprocess.run(
        [sys.executable, str(colab_py), "--help"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0


@pytest.mark.tier1
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t1_colab_forberakna_torrkor_open_gothenburg(repo_root: Path, tmp_path: Path) -> None:
    e0, n0 = GOTEBORG_ORIGO_E, GOTEBORG_ORIGO_N
    gbg_geojson = tmp_path / "goteborg_e2e_polygon.geojson"
    gbg_geojson.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3011"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"namn": "gbg_colab_torrkor"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [e0, n0],
                                    [e0 + 200.0, n0],
                                    [e0 + 200.0, n0 + 200.0],
                                    [e0, n0 + 200.0],
                                    [e0, n0],
                                ]
                            ],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    res = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "colab_forberakna.py"),
            "--omrade",
            str(gbg_geojson),
            "--utdata",
            str(tmp_path / "ut"),
            "--torrkor",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "rutor" in res.stdout.lower()


@pytest.mark.tier1
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t1_colab_notebook_exists_valid_nbformat_open_gbg(repo_root: Path) -> None:
    notebooks = list(repo_root.glob("notebooks/*.ipynb")) + list(repo_root.glob("scripts/*.ipynb"))
    assert len(notebooks) >= 1, "Ingen Colab-notebook (.ipynb) hittades i notebooks/ eller scripts/"
    found_buller_luft = False
    for nb_path in notebooks:
        nb = json.loads(nb_path.read_text(encoding="utf-8"))
        assert nb.get("nbformat", 0) >= 4
        cells_txt = "\n".join("".join(c.get("source", [])) for c in nb.get("cells", []))
        for marker in CLOSED_DATA_MARKERS:
            assert marker not in cells_txt.lower()
        if "buller" in cells_txt.lower() and "luft" in cells_txt.lower():
            found_buller_luft = True
    assert found_buller_luft, "Colab-notebooken måste täcka både buller och luft"


@pytest.mark.tier1
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t1_batch_or_colab_supports_buller_and_luft(repo_root: Path) -> None:
    colab_txt = (repo_root / "scripts" / "colab_forberakna.py").read_text(encoding="utf-8").lower()
    assert "luft" in TILLATNA_MODULER
    assert "--buller-luft-benchmark" in colab_txt
    res = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "colab_gpu_benchmark.py"),
            "--enhet",
            "auto",
            "--n-banor",
            "64",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    data = json.loads(res.stdout)
    moduler = data["moduler"]
    assert "luft" in moduler and "buller" in moduler
    assert moduler["luft"]["paritet_rel_l2"] < 1e-4
    assert moduler["buller"]["paritet_max_abs_dh_db"] < 0.05


@pytest.mark.tier1
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t1_colab_live_scope_documented(repo_root: Path) -> None:
    kandidater = [repo_root / "STATUS.md", *sorted((repo_root / "docs").glob("*.md"))]
    hittad = False
    for p in kandidater:
        if not p.is_file():
            continue
        low = p.read_text(encoding="utf-8", errors="replace").lower()
        if (
            "colab" in low
            and "cuda" in low
            and "buller" in low
            and "luft" in low
            and any(tok in low for tok in ("tesla t4", "t4", "l4", "a100", "cuda_f64", "cuda_f32"))
        ):
            hittad = True
            break
    assert hittad, (
        "STATUS.md eller docs/*.md måste dokumentera Google Colab CUDA/GPU-omfattning "
        "för både buller och luft"
    )


# ===========================================================================
# F9 (M3): Unblock buller & luft report export with skiss disclaimers + locks
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t1_locked_files_sha256_and_nord2000_konform_unchanged(repo_root: Path) -> None:
    aktuell = verifiera_lasta_sha256()
    for rel, expected in LOCKED_SHA256.items():
        assert aktuell[rel] == expected, f"Låst fil ändrad: {rel}"
    assert NORD2000_KONFORM is False
    assert Nord2000Karna.nord2000_konform is False
    metod_raw = (repo_root / "data" / "mcp" / "metodstatus.toml").read_text(encoding="utf-8")
    metod = tomllib.loads(metod_raw)
    metoder = {k: v for k, v in metod.items() if k != "defaults" and isinstance(v, dict)}
    assert len(metoder) == 16
    assert all(m.get("status") == "skiss" for m in metoder.values())


@pytest.mark.tier1
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t1_api_rapporter_mojligheter_allows_buller_skiss(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    status, data = gbg_project_app.anropa(
        "GET", f"/api/projekt/{gbg_project_app.projekt_id}/rapporter"
    )
    assert status == 200
    amnen_ids = {a["id"]: a for a in data.get("amnen", [])}
    assert "buller" in amnen_ids, f"'buller' saknas i rapportmöjligheter: {list(amnen_ids)}"
    buller_info = data.get("buller_sparrad", {})
    assert buller_info.get("nord2000_konform") is False


@pytest.mark.tier1
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t1_buller_report_export_produces_pdf_and_word_with_disclaimers(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    st_b, d_b = gbg_project_app.anropa(
        "POST",
        "/api/analys/buller",
        {
            "omrade_id": gbg_project_app.projekt_id,
            "vagsegment": [
                {
                    "id": "gbg_vag_1",
                    "koordinater": [[e0 + 8.0, n0 + 10.0], [e0 + 70.0, n0 + 10.0]],
                    "adt_fordon_dygn": 5000,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 8.0,
                }
            ],
        },
    )
    assert st_b == 200, d_b
    assert d_b["nord2000_konform"] is False
    assert d_b["metodstatus"] == "skiss"
    assert d_b["rapport_sparrad"] is False

    # Create genuine K20 buller.nord2000 run required by POST /api/projekt/<id>/rapporter
    skapa_k20_buller_korning(gbg_project_app, korning_id="k20-buller-t1")

    st_rep, d_rep = gbg_project_app.anropa(
        "POST",
        f"/api/projekt/{gbg_project_app.projekt_id}/rapporter",
        {"amne": "buller"},
    )
    assert st_rep == 202, f"Bullerrapport ska kunna skapas i skissläge: {st_rep} {d_rep}"
    slut = polla_rapportjobb(gbg_project_app, d_rep["jobb_id"])
    assert slut["status"] == "klar", slut
    assert slut["kontroll"]["godkand"] is True, slut
    assert slut["kontroll"]["exporterad"] is True, slut

    rid = slut["rapport_id"]
    st_json, rap_json = gbg_project_app.anropa(
        "GET", f"/api/projekt/{gbg_project_app.projekt_id}/rapporter/{rid}"
    )
    assert st_json == 200
    assert rap_json["amne"] == "buller"

    st_pdf, _, pdf_bytes = gbg_project_app.app.hantera_forfragan(
        "GET", f"/api/projekt/{gbg_project_app.projekt_id}/rapporter/{rid}/fil/pdf"
    )
    st_docx, _, docx_bytes = gbg_project_app.app.hantera_forfragan(
        "GET", f"/api/projekt/{gbg_project_app.projekt_id}/rapporter/{rid}/fil/word"
    )
    assert st_pdf == 200 and pdf_bytes.startswith(b"%PDF")
    assert st_docx == 200 and len(docx_bytes) > 1000

    pdf_txt = las_pdf_text(pdf_bytes).lower()
    docx_txt = las_docx_text(docx_bytes).lower()
    for dok_txt in (pdf_txt, docx_txt):
        assert "skiss" in dok_txt
        assert "nord2000_konform = false" in dok_txt or "inte nord2000-konform" in dok_txt


@pytest.mark.tier1
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t1_fragekatalog_has_bu_entries_and_api_buller_keeps_skiss_flags(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    katalog = json.loads(STANDARD_KATALOG.read_text(encoding="utf-8"))
    bu_ids = [f["id"] for f in katalog.get("fragor", []) if str(f.get("id", "")).startswith("BU-")]
    assert len(bu_ids) >= 10
    assert any(k.startswith("BU-") for k in FLODEN_FORMAGA), (
        "FLODEN_FORMAGA saknar BU-frågor för bullerrapport"
    )
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    st_b, d_b = gbg_project_app.anropa(
        "POST",
        "/api/analys/buller",
        {
            "omrade_id": gbg_project_app.projekt_id,
            "vagsegment": [
                {
                    "id": "gbg_bu_flag_vag",
                    "koordinater": [[e0 + 8.0, n0 + 10.0], [e0 + 70.0, n0 + 10.0]],
                    "adt_fordon_dygn": 4000,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 5.0,
                }
            ],
        },
    )
    assert st_b == 200, d_b
    assert d_b["nord2000_konform"] is False
    assert d_b["metodstatus"] == "skiss"
    assert d_b["rapport_sparrad"] is False


@pytest.mark.tier1
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t1_luft_report_supports_skiss_and_halt_vindkomfort(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    st_l, d_l = gbg_project_app.anropa(
        "POST",
        "/api/analys/luft_skiss",
        {
            "omrade_id": gbg_project_app.projekt_id,
            "anvand_skiss_schablon": True,
            "vindros": {
                "station_id": "71420",
                "station_namn": "Göteborg A",
                "medelvind_m_s": 3.8,
                "sektorer": [
                    {"namn": f"S{i}", "andel_pct": 6.25, "medelvind_m_s": 3.8}
                    for i in range(16)
                ],
            },
            "vagsegment": [
                {
                    "id": "gbg_luft_1",
                    "koordinater": [[e0 + 8.0, n0 + 10.0], [e0 + 70.0, n0 + 10.0]],
                    "adt_fordon_dygn": 5000,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 8.0,
                }
            ],
        },
    )
    assert st_l == 200, d_l
    assert d_l.get("metodstatus") == "skiss"

    # 1. K20 luft.vindkomfort run -> formal report export with skiss & CEDVAL disclaimers
    # 2. K20 luft.halt run -> formal report export with skiss & CEDVAL disclaimers
    for losare_namn, kid in (
        ("luft.vindkomfort", "k20-luft-vind-t1"),
        ("luft.halt", "k20-luft-halt-t1"),
    ):
        kid_kord = skapa_k20_luft_korning(
            gbg_project_app, losare=losare_namn, korning_id=kid
        )
        st_r, d_r = gbg_project_app.anropa(
            "POST",
            f"/api/projekt/{gbg_project_app.projekt_id}/rapporter",
            {"amne": "luft", "korningar": [kid_kord]},
        )
        assert st_r == 202, d_r
        slut = polla_rapportjobb(gbg_project_app, d_r["jobb_id"])
        assert slut["status"] == "klar", slut
        assert slut["kontroll"]["godkand"] is True, slut
        assert slut["kontroll"]["exporterad"] is True, slut
        rid = slut["rapport_id"]
        st_pdf, _, pdf_b = gbg_project_app.app.hantera_forfragan(
            "GET", f"/api/projekt/{gbg_project_app.projekt_id}/rapporter/{rid}/fil/pdf"
        )
        st_docx, _, docx_b = gbg_project_app.app.hantera_forfragan(
            "GET", f"/api/projekt/{gbg_project_app.projekt_id}/rapporter/{rid}/fil/word"
        )
        assert st_pdf == 200 and pdf_b.startswith(b"%PDF")
        assert st_docx == 200 and len(docx_b) > 1000
        for dok_txt in (las_pdf_text(pdf_b).lower(), las_docx_text(docx_b).lower()):
            assert "skiss" in dok_txt
            assert "inte en statistisk konfidens" in dok_txt
            assert "cedval" in dok_txt or "vindtunnel" in dok_txt
            assert losare_namn in dok_txt


@pytest.mark.tier1
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t1_skisskontroll_accepts_disclaimed_buller_and_luft(
    gbg_project_app: GbgProjektMiljo, repo_root: Path, tmp_path: Path
) -> None:
    from floden_mcp.karna_api import FlodenTjanst
    from rapport.skissrapport import RapportTjanst
    from rapport.webbflode import pastaenden_for

    kid_b = skapa_k20_buller_korning(gbg_project_app, korning_id="k20-sk-buller")
    kid_l = skapa_k20_luft_korning(
        gbg_project_app, losare="luft.mkn", korning_id="k20-sk-luft"
    )
    tj = RapportTjanst(
        FlodenTjanst(gbg_project_app.app, rot=repo_root),
        rapportmapp=tmp_path / "skisskontroll_rapporter",
    )

    best_b = tj.bestallning_skapa(
        syfte="Buller skisskontroll",
        amnen=["buller"],
        projekt=gbg_project_app.projekt_id,
        fragor=["BU-01"],
    )
    r_b = tj.skapa(
        projekt=gbg_project_app.projekt_id,
        amne="buller",
        korningar=[kid_b],
        ai_stod=False,
        bestallning=best_b,
    )
    tj.lagg_till_pastaende(
        r_b.rapport_id,
        fraga_id="BU-01",
        status="underlag_saknas",
        fordjupning="ja",
        text="Skissberäkningen ger högst {{matt:matvarde.buller.fore.laeq_max_dba}} på mark.",
        belagg=["matvarde.buller.fore.laeq_max_dba"],
        saknat_underlag=["Konform bullerutredning."],
        forfattare="referensflode",
    )
    res_b = kontrollera_rapport(tj.hamta(r_b.rapport_id), tj)
    assert res_b["godkand"] is True, res_b

    best_l = tj.bestallning_skapa(
        syfte="Luft skisskontroll",
        amnen=["luft"],
        projekt=gbg_project_app.projekt_id,
    )
    r_l = tj.skapa(
        projekt=gbg_project_app.projekt_id,
        amne="luft",
        korningar=[kid_l],
        ai_stod=False,
        bestallning=best_l,
    )
    for kw in pastaenden_for(tj, r_l):
        tj.lagg_till_pastaende(r_l.rapport_id, forfattare="referensflode", av="test", **kw)
    res_l = kontrollera_rapport(tj.hamta(r_l.rapport_id), tj)
    assert res_l["godkand"] is True, res_l


# ===========================================================================
# F10 (M3): Concrete written deficiency doc for buller & luft
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t1_deficiency_doc_exists_in_docs(repo_root: Path) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert len(docs) >= 1, (
        "Saknar dokumenterad redogörelse för buller- och luftmodellernas brister i docs/"
    )
    assert any(len(d.read_text(encoding="utf-8").strip()) > 300 for d in docs)


@pytest.mark.tier1
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t1_deficiency_doc_covers_buller_gaps(repo_root: Path) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert docs
    txt = "\n".join(d.read_text(encoding="utf-8").lower() for d in docs)
    assert "nord2000_konform" in txt or "nord2000" in txt
    assert "grupp n" in txt or "vtt-r-02530-06" in txt


@pytest.mark.tier1
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t1_deficiency_doc_covers_luft_gaps(repo_root: Path) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert docs
    txt = "\n".join(d.read_text(encoding="utf-8").lower() for d in docs)
    assert "cedval" in txt
    assert "kemi" in txt or "no2" in txt or "ozon" in txt or "fotostation" in txt
    assert "icke-avgas" in txt or "slitage" in txt or "resuspension" in txt or "pm10" in txt


@pytest.mark.tier1
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t1_deficiency_doc_distinguishes_skiss_vs_utredningsunderlag(repo_root: Path) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert docs
    txt = "\n".join(d.read_text(encoding="utf-8").lower() for d in docs)
    assert "skiss" in txt
    assert "utredningsunderlag" in txt


@pytest.mark.tier1
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t1_deficiency_doc_linked_and_zero_closed_data(repo_root: Path) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert docs
    doc_names = {d.name.lower() for d in docs}
    for d in docs:
        low = d.read_text(encoding="utf-8").lower()
        for marker in CLOSED_DATA_MARKERS:
            assert marker not in low

    kandidat_lankar = [
        repo_root / "STATUS.md",
        repo_root / "PLAN.md",
        repo_root / "README.md",
        *(repo_root / "docs").rglob("*.md"),
    ]
    for rot_ex in ("exempel", "examples"):
        if (repo_root / rot_ex).is_dir():
            kandidat_lankar.extend((repo_root / rot_ex).rglob("*.md"))
    lankad = False
    for p in kandidat_lankar:
        if not p.is_file() or p in docs:
            continue
        txt = p.read_text(encoding="utf-8", errors="replace").lower()
        if any(namn in txt for namn in doc_names):
            lankad = True
            break
    assert lankad, (
        f"Bristdokumentet ({sorted(doc_names)}) måste länkas/refereras "
        "från STATUS.md, docs/ eller exempel/"
    )


# ===========================================================================
# F11 (M4): 1-2 reproducible open Gothenburg example projects (all domains)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t1_goteborg_example_projects_exist(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert 1 <= len(exempel) <= 2, (
        "Kräver exakt 1-2 reproducerbara Göteborgsexempel under exempel/ eller examples/, "
        f"fann {len(exempel)}"
    )


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t1_goteborg_examples_zero_closed_stockholm_data(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    ex_ext = {".json", ".toml", ".md", ".py", ".csv", ".txt", ".yaml", ".yml"}
    for ex_dir in exempel:
        for f in ex_dir.rglob("*"):
            if f.is_file() and f.suffix.lower() in ex_ext:
                txt = f.read_text(encoding="utf-8", errors="replace").lower()
                for marker in CLOSED_DATA_MARKERS:
                    assert marker not in txt, f"Stängd Stockholmsreferens '{marker}' i {f}"


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t1_goteborg_examples_cover_all_floden_domains_and_run_json(repo_root: Path) -> None:
    from gemensamt.manifest import RunManifest

    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    alla_artefakt_texter: list[str] = []
    run_files: list[Path] = []
    for ex_dir in exempel:
        run_files.extend(ex_dir.rglob("run.json"))
        for f in ex_dir.rglob("*"):
            if f.is_file() and f.suffix.lower() in {".json", ".toml", ".csv"}:
                alla_artefakt_texter.append(f.read_text(encoding="utf-8", errors="replace").lower())
                alla_artefakt_texter.append(f.as_posix().lower())
    assert len(run_files) >= 1, "Inga sparade run.json-manifest i Göteborgsexemplen"
    for rf in run_files:
        m = RunManifest.fran_dict(json.loads(rf.read_text(encoding="utf-8")))
        assert m.kontrakt == "K0/v1"
    samlat = "\n".join(alla_artefakt_texter)
    for doman in (
        "skyfall",
        "dagsljus",
        "utci",
        "gyf",
        "ekologi",
        "buller",
        "luft",
        "surrogat",
        "rutt",
        "rapport",
    ):
        assert doman in samlat, (
            f"Domänen '{doman}' saknas i sparade resultat-/manifestartefakter "
            "(.json/.toml/.csv) i Göteborgsexemplen"
        )


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t1_goteborg_examples_include_exported_reports(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    exports = []
    for ex_dir in exempel:
        exports.extend(ex_dir.rglob("*.pdf"))
        exports.extend(ex_dir.rglob("*.docx"))
    assert len(exports) >= 1, "Saknar exporterade rapportfiler (.pdf/.docx) i Göteborgsexemplen"


@pytest.mark.tier1
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t1_goteborg_examples_include_consolidated_summary(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    summaries = []
    for ex_dir in exempel:
        summaries.extend(ex_dir.rglob("*samman*"))
        summaries.extend(ex_dir.rglob("*summary*"))
    assert len(summaries) >= 1, "Saknar samlad sammanställning i Göteborgsexemplen"


# ===========================================================================
# F12 (M5): Production packaging & verification for floden.berring.se
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t1_dockerignore_excludes_targets_nord2000_and_closed_data(repo_root: Path) -> None:
    lines = {
        line.strip()
        for line in (repo_root / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for req in (
        "rust/sankgraf_karna/target",
        "rust/tvad_karna/target",
        "rust/buller_karna/target",
        "tools/lasclip/target",
        "testsvit/N_nord2000",
        "config.local.toml",
        "*.local.toml",
        "data/lokal",
        "data/intern",
        "data/ledningar",
        "data/konto",
    ):
        assert req in lines, f".dockerignore saknar '{req}'"


@pytest.mark.tier1
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t1_dockerfile_multistage_binaries_and_non_root(repo_root: Path) -> None:
    df = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    for binary in ("lasclip", "tvad_karna", "sankgraf_karna", "buller_karna", "dwgread"):
        assert binary in df
    assert "USER floden" in df
    assert "EXPOSE 8765" in df
    assert "HEALTHCHECK" in df
    assert "/api/halsa" in df


@pytest.mark.tier1
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t1_compose_caddy_and_prod_env_configured_for_floden_berring_se(
    repo_root: Path,
) -> None:
    compose = (repo_root / "docker-compose.prod.yml").read_text(encoding="utf-8")
    caddy = (repo_root / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    env_ex = (repo_root / "deploy" / "prod.env.example").read_text(encoding="utf-8")
    assert "floden.berring.se" in env_ex
    assert 'expose:\n      - "8765"' in compose
    assert "FLODEN_MEM_LIMIT:-3g" in compose
    assert "Strict-Transport-Security" in caddy
    assert "X-Frame-Options" in caddy
    assert "flush_interval -1" in caddy


@pytest.mark.tier1
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t1_start_sh_refuses_boot_without_auth_or_override(
    repo_root: Path, tmp_path: Path
) -> None:
    # Verify start.sh auth refusal logic in an isolated temp root
    start_sh = (repo_root / "deploy" / "start.sh").read_text(encoding="utf-8")
    assert 'FLODEN_TILLAT_UTAN_INLOGGNING:-0' in start_sh
    assert 'exit 1' in start_sh
    # Execute the exact Python check embedded in start.sh against default config.toml
    probe = subprocess.run(
        [
            str(repo_root / ".venv" / "bin" / "python"),
            "-c",
            (
                "from pathlib import Path; from gemensamt.konfig import las_konfig; "
                "from konto import las_konto_konfig; "
                "k = las_konto_konfig(las_konfig(Path('config.toml'), Path('saknas.toml'))); "
                "print('pa' if k.aktiv else 'av')"
            ),
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0
    assert probe.stdout.strip() == "av"


@pytest.mark.tier1
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t1_webb_dist_bundle_budget_and_asgi_health(
    repo_root: Path, gbg_project_app: GbgProjektMiljo
) -> None:
    import asyncio

    from webb.asgi import FlodenAsgiApp

    dist = repo_root / "webb" / "dist"
    assert (dist / "index.html").is_file()
    total_bytes = sum(p.stat().st_size for p in dist.rglob("*") if p.is_file())
    assert total_bytes <= 3_500_000, f"webb/dist total {total_bytes} > 3.5 MB"

    idx_js = list((dist / "assets").glob("index-*.js"))
    assert len(idx_js) >= 1
    assert idx_js[0].stat().st_size <= 1_700_000
    assert len(gzip.compress(idx_js[0].read_bytes())) <= 500_000

    vy3d_js = list((dist / "assets").glob("vy3d-*.js"))
    if vy3d_js:
        assert vy3d_js[0].stat().st_size <= 650_000
        assert len(gzip.compress(vy3d_js[0].read_bytes())) <= 180_000

    css_files = list((dist / "assets").glob("index-*.css"))
    if css_files:
        assert css_files[0].stat().st_size <= 220_000

    # ASGI /api/halsa check
    asgi = FlodenAsgiApp(gbg_project_app.app)
    messages: list[dict[str, Any]] = []

    async def _run() -> None:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/halsa",
            "raw_path": b"/api/halsa",
            "query_string": b"",
            "headers": [],
        }

        async def _recv() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(msg: dict[str, Any]) -> None:
            messages.append(msg)

        await asgi(scope, _recv, _send)

    asyncio.run(_run())
    assert messages[0]["status"] == 200
    body = b"".join(m.get("body", b"") for m in messages[1:])
    assert json.loads(body.decode("utf-8"))["status"] == "ok"


# ===========================================================================
# F13 (E2E + Final): Governance, MIT isolation, <2000 lines, STATUS/PLAN
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t1_paketgranser_and_mit_isolation_pass(repo_root: Path) -> None:
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "pytest"), "-q", "tests/gemensamt/test_paketgranser.py"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.tier1
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t1_all_api_and_webb_ts_modules_under_2000_lines(repo_root: Path) -> None:
    for py_file in sorted((repo_root / "src" / "webb").glob("api*.py")):
        rader = len(py_file.read_text(encoding="utf-8").splitlines())
        assert rader < 2000, f"{py_file} har {rader} rader (>= 2000)"
    for ts_file in sorted((repo_root / "webb" / "src").rglob("*.ts")):
        rader = len(ts_file.read_text(encoding="utf-8").splitlines())
        assert rader < 2000, f"{ts_file} har {rader} rader (>= 2000)"


@pytest.mark.tier1
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t1_status_md_and_plan_md_follow_agents_format(repo_root: Path) -> None:
    status_txt = (repo_root / "STATUS.md").read_text(encoding="utf-8")
    assert re.search(r"^## \d{4}-\d{2}-\d{2} – ", status_txt, flags=re.MULTILINE)
    for key in ("Gjort:", "Mätt:", "Öppet:", "Nästa:"):
        assert key in status_txt
    plan_txt = (repo_root / "PLAN.md").read_text(encoding="utf-8")
    assert any(tok in plan_txt for tok in ("klar", "pågår", "blockerad", "väntar"))


@pytest.mark.tier1
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t1_ruff_check_passes_on_src_and_e2e_req(repo_root: Path) -> None:
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "ruff"), "check", "src", "tests/e2e_req"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.tier1
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t1_goteborg_open_reference_data_valid_and_no_pii(repo_root: Path) -> None:
    gbg_raw = (repo_root / "data" / "kommuner" / "goteborg.toml").read_text(encoding="utf-8")
    gbg_toml = tomllib.loads(gbg_raw)
    assert (
        gbg_toml.get("kommun", {}).get("id") == "goteborg"
        or "goteborg" in json.dumps(gbg_toml).lower()
    )
    trafik_csv = repo_root / "data" / "referens" / "goteborg_trafikmangder_amvd.csv"
    with trafik_csv.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) >= 30
    cp_fil = repo_root / "data" / "referens" / "goteborg_checkpoints.json"
    cp = json.loads(cp_fil.read_text(encoding="utf-8"))
    assert len(cp) >= 1
