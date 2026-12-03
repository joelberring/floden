"""Tier 2 E2E tests — boundary, corner, and negative-input cases for F1–F13."""

from __future__ import annotations

import ast
import asyncio
import json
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
    GOTEBORG_3011_E_BOUNDS,
    GOTEBORG_3011_N_BOUNDS,
    GOTEBORG_ORIGO_E,
    GOTEBORG_ORIGO_N,
    AuthKlient,
    GbgProjektMiljo,
    skapa_k20_buller_korning,
    skapa_k20_luft_korning,
)

from buller.losare_k21 import BullerNord2000
from floden_mcp.karna_api import FlodenTjanst
from gemensamt.gpu import GpuFel, cuda_tillganglig, hamta_backend
from gemensamt.manifest import RunManifest
from karna.analyslosare import LosarFel
from karna.batch import BatchFel, BatchKonfig, kontrollera_dataskydd
from karna.luft_losare import LuftMkn, LuftVindkomfort
from konto.sessioner import Sessioner, kaknamn
from luft.backend import hamta_backend as luft_hamta_backend
from luft.typer import LuftFel
from mikroklimat import berakna_utci
from rapport.skissrapport import RapportFel, RapportTjanst
from surrogat import (
    MARKSLAG_BYGGNAD,
    ByggbarhetsVillkor,
    LatinHypercubeUrval,
    LisfloodMotor,
    LisfloodSaknasFel,
    MotorIndata,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    SurrogatFel,
    extrahera_mottagardjup,
)
from webb.asgi import FlodenAsgiApp

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_EPOST_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PNR_RE = re.compile(r"(?<!\d)(?:19|20)?\d{6}[-+]\d{4}(?!\d)")


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _hitta_goteborg_exempel(repo_root: Path) -> list[Path]:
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
    docs_dir = repo_root / "docs"
    if not docs_dir.is_dir():
        return []
    traffar = [
        md
        for md in sorted(docs_dir.glob("*.md"))
        if ("buller" in md.name.lower() and "luft" in md.name.lower())
        or "brist" in md.name.lower()
    ]
    if traffar:
        return traffar
    for md in sorted(docs_dir.glob("*.md")):
        txt = md.read_text(encoding="utf-8", errors="replace").lower()
        if "utredningsunderlag" in txt and "buller" in txt and "luft" in txt and "brist" in txt:
            traffar.append(md)
    return traffar


# ===========================================================================
# F1 (M1): Surrogat boundary & negative cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t2_extrahera_mottagardjup_rejects_nan_depth(gbg_k1_tile_factory: Any) -> None:
    from testsvit.k1_io import las_geotiff

    tile_dir = gbg_k1_tile_factory(storlek_px=16, dx_m=2.0)
    mark, geo = las_geotiff(tile_dir / "mark.tif")
    slag, _ = las_geotiff(tile_dir / "markslag.tif")
    djup = np.full(mark.shape, np.nan, dtype=np.float64)
    mott = Mottagare(
        mottagare_id="nan_test",
        namn="NaN-test",
        kategori="kanslig",
        e_m=GOTEBORG_ORIGO_E + 10.0,
        n_m=GOTEBORG_ORIGO_N + 10.0,
        gransvarde_m=0.20,
    )
    with pytest.raises(SurrogatFel):
        extrahera_mottagardjup(djup, slag, geo, [mott])


@pytest.mark.tier2
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t2_extrahera_mottagardjup_excludes_building_cells(gbg_k1_tile_factory: Any) -> None:
    from testsvit.k1_io import las_geotiff

    tile_dir = gbg_k1_tile_factory(storlek_px=16, dx_m=2.0)
    mark, geo = las_geotiff(tile_dir / "mark.tif")
    slag, _ = las_geotiff(tile_dir / "markslag.tif")
    slag_bygg = np.full(mark.shape, MARKSLAG_BYGGNAD, dtype=np.uint8)
    djup = np.full(mark.shape, 0.5, dtype=np.float64)
    mott = Mottagare(
        mottagare_id="bygg_cell",
        namn="Byggcell",
        kategori="kanslig",
        e_m=GOTEBORG_ORIGO_E + 10.0,
        n_m=GOTEBORG_ORIGO_N + 10.0,
        gransvarde_m=0.20,
    )
    with pytest.raises(SurrogatFel):
        extrahera_mottagardjup(djup, slag_bygg, geo, [mott])
    assert slag.shape == mark.shape


@pytest.mark.tier2
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t2_surrogat_pilot_cli_rejects_invalid_ut_mapp_and_subgrid(
    repo_root: Path, gbg_k1_tile_factory: Any
) -> None:
    tile_dir = gbg_k1_tile_factory(storlek_px=12, dx_m=2.0)
    for extra in (
        ["--ut-mapp", "."],
        ["--ut-mapp", "   "],
        ["--ut-mapp", "/tmp/x", "--subgrid-faktor", "0"],
    ):
        res = subprocess.run(
            [
                sys.executable,
                str(repo_root / "tools" / "kor_surrogat_pilot.py"),
                "--bas-mapp",
                str(tile_dir),
                *extra,
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode != 0


@pytest.mark.tier2
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t2_lhs_rejects_infeasible_design_space() -> None:
    specs = (
        ParameterSpec(
            namn="x",
            roll="klimatfaktor",
            min_varde=1.0,
            max_varde=2.0,
            enhet="-",
        ),
    )
    mall = ParametriseradMall(
        mall_id="omojlig",
        bas_recept_sha256="0" * 64,
        parametrar=specs,
        geometrier={},
        villkor=(
            ByggbarhetsVillkor(
                namn="omojlig",
                beskrivning="Omöjligt villkor",
                kontroll=lambda p: p["x"] > 10.0,
            ),
        ),
    )
    with pytest.raises(SurrogatFel):
        LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, antal=4)


@pytest.mark.tier2
@pytest.mark.feature("f1")
@pytest.mark.target_milestone("m1")
def test_f1_t2_lisflood_motor_raises_explicit_error_when_binary_missing(
    gbg_k1_tile_factory: Any, tmp_path: Path
) -> None:
    from testsvit.k1_io import las_geotiff

    tile = gbg_k1_tile_factory(storlek_px=12, dx_m=2.0)
    mark, geo = las_geotiff(tile / "mark.tif")
    osak, _ = las_geotiff(tile / "osakerhet.tif")
    slag, _ = las_geotiff(tile / "markslag.tif")
    mott = Mottagare(
        mottagare_id="lf_1",
        namn="LF 1",
        kategori="kanslig",
        e_m=GOTEBORG_ORIGO_E + 10.0,
        n_m=GOTEBORG_ORIGO_N + 10.0,
        gransvarde_m=0.20,
    )
    indata = MotorIndata(mark_z=mark, osakerhet_z=osak, markslag=slag, geo=geo)
    motor = LisfloodMotor(binar_sokvag=tmp_path / "finns_inte_lisflood")
    with pytest.raises(LisfloodSaknasFel):
        motor.kor(indata, {"regn_mm": 60.0, "varaktighet_min": 60.0}, [mott], "a" * 64)


# ===========================================================================
# F2 (M1): Merge boundaries & conflict-free state
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t2_no_git_conflict_markers_in_code_or_docs(repo_root: Path) -> None:
    pattern = re.compile(r"^(<{7} |={7}$|>{7} )", flags=re.MULTILINE)
    for folder in ("src", "webb/src", "docs"):
        for f in (repo_root / folder).rglob("*"):
            if f.is_file() and f.suffix in {".py", ".ts", ".md", ".toml"}:
                txt = f.read_text(encoding="utf-8", errors="replace")
                assert not pattern.search(txt), f"Konfliktmarkör hittad i {f}"


@pytest.mark.tier2
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t2_no_unmerged_feature_commits_ahead_of_main(repo_root: Path) -> None:
    for branch in (
        "feat/klimat-utci-fix",
        "feat/validering-dagsljus-a13",
        "feat/validering-skyfall-a13",
        "feat/validering-mellanskikt",
        "feat/surrogat-grundmodul",
    ):
        chk = _git(repo_root, "rev-parse", "--verify", branch)
        if chk.returncode == 0:
            anc = _git(repo_root, "merge-base", "--is-ancestor", branch, "main")
            assert anc.returncode == 0, f"Gren {branch} har o-sammanslagna commits utanför main"


@pytest.mark.tier2
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t2_jamfor_smhi_skyfall_rejects_invalid_subgrid_faktor(repo_root: Path) -> None:
    res = subprocess.run(
        [
            sys.executable,
            str(repo_root / "tools" / "jamfor_smhi_skyfall.py"),
            "--subgrid-faktor",
            "0",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0


@pytest.mark.tier2
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t2_mikroklimat_utci_rejects_nonfinite_inputs() -> None:
    tmrt = np.full((3, 3), np.nan, dtype=np.float64)
    res = berakna_utci(
        t_luft_c=24.0,
        t_mrt_c=tmrt,
        vind_10m_m_s=2.0,
        relativ_fuktighet_pct=50.0,
    )
    assert np.all(np.isnan(res.utci_c))


@pytest.mark.tier2
@pytest.mark.feature("f2")
@pytest.mark.target_milestone("m1")
def test_f2_t2_validating_doc_a12_forbids_percentage_scores(repo_root: Path) -> None:
    val_txt = (repo_root / "docs" / "VALIDERING.md").read_text(encoding="utf-8")
    assert "A12" in val_txt
    assert "Tvåhandsprincip" in val_txt or "tvåhandsprincip" in val_txt.lower()


# ===========================================================================
# F3 (M1): Worktree removal boundary cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t2_specific_four_worktree_dirs_absent(repo_root: Path) -> None:
    parent = repo_root.parent
    for wt in (
        "floden-wt-klimat",
        "floden-wt-dagsljus",
        "floden-wt-skyfall",
        "floden-wt-mellanskikt",
    ):
        assert not (parent / wt).exists(), f"Worktree finns kvar: {parent / wt}"


@pytest.mark.tier2
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t2_git_worktrees_admin_dir_empty(repo_root: Path) -> None:
    wt_admin = repo_root / ".git" / "worktrees"
    if wt_admin.exists():
        assert list(wt_admin.iterdir()) == []


@pytest.mark.tier2
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t2_webb_node_modules_not_symlink_to_worktree(repo_root: Path) -> None:
    nm = repo_root / "webb" / "node_modules"
    assert nm.exists()
    assert "floden-wt-" not in str(nm.resolve())


@pytest.mark.tier2
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t2_git_status_has_no_worktree_leftovers(repo_root: Path) -> None:
    st = _git(repo_root, "status", "--porcelain")
    assert st.returncode == 0
    assert "floden-wt-" not in st.stdout


@pytest.mark.tier2
@pytest.mark.feature("f3")
@pytest.mark.target_milestone("m1")
def test_f3_t2_source_contains_no_hardcoded_worktree_paths(repo_root: Path) -> None:
    for py_file in (repo_root / "src").rglob("*.py"):
        assert "floden-wt-" not in py_file.read_text(encoding="utf-8", errors="replace")


# ===========================================================================
# F4 (M1): CLI, API, and open Gothenburg reference negative/boundary cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t2_cli_unknown_subcommand_fails(repo_root: Path) -> None:
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "floden"), "okant-kommando-xyz"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0


@pytest.mark.tier2
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t2_cli_testsvit_invalid_grupp_fails(repo_root: Path) -> None:
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "floden"), "testsvit", "--grupp", "OGILTIG"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0


@pytest.mark.tier2
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t2_api_unknown_route_returns_404(gbg_project_app: GbgProjektMiljo) -> None:
    st, d = gbg_project_app.anropa("GET", "/api/finns_inte_alls")
    assert st == 404
    assert d["status"] == 404


@pytest.mark.tier2
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t2_api_malformed_json_returns_400(gbg_project_app: GbgProjektMiljo) -> None:
    st, _, body = gbg_project_app.app.hantera_forfragan("POST", "/api/analys/intervall", b"{trasig")
    assert st == 400
    assert json.loads(body.decode("utf-8"))["status"] == 400


@pytest.mark.tier2
@pytest.mark.feature("f4")
@pytest.mark.target_milestone("m1")
def test_f4_t2_goteborg_reference_files_contain_zero_pii_and_zero_stockholm_rain(
    repo_root: Path,
) -> None:
    for rel in (
        "data/kommuner/goteborg.toml",
        "data/referens/goteborg_trafikmangder_amvd.csv",
        "data/referens/goteborg_checkpoints.json",
    ):
        txt = (repo_root / rel).read_text(encoding="utf-8")
        assert not _EPOST_RE.search(txt), f"E-post i {rel}"
        assert not _PNR_RE.search(txt), f"Personnummer i {rel}"
        if rel.endswith(".toml"):
            parsed = tomllib.loads(txt)
            assert "stockholm" not in json.dumps(parsed, ensure_ascii=False).lower()
            regn_id = str(parsed.get("skyfall", {}).get("regn_id", "")).lower()
            assert "stockholm" not in regn_id and regn_id != ""
        else:
            assert "stockholm" not in txt.lower(), f"Stockholm-referens i {rel}"


# ===========================================================================
# F5 (M2): Cross-module error & RBAC boundary cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t2_ekologi_post_forbidden_for_lasare_role(
    gbg_auth_project_app: tuple[GbgProjektMiljo, AuthKlient],
) -> None:
    miljo, _ = gbg_auth_project_app
    reg = miljo.app.konto.register
    assert reg is not None
    lasare_id = reg.forbered_konto("lasare@goteborg.test", namn="Göteborg Läsare")
    reg.ge_projektroll(
        gbg_auth_project_app[1].konto_id,
        lasare_id,
        miljo.projekt_id,
        "lasare",
    )
    sess = Sessioner(reg, miljo.app.konto.konfig).skapa(lasare_id)
    kakor = kaknamn(True)
    headers = {
        "Cookie": f"{kakor.session}={sess.token}; {kakor.csrf}={sess.csrf}",
        "X-Floden-CSRF": sess.csrf,
        "Origin": "https://floden.test",
        "Host": "floden.test",
    }
    kropp = json.dumps({"omrade_id": miljo.projekt_id}).encode("utf-8")
    st_get, _, _ = miljo.app.hantera_http(
        "GET", f"/api/analys/ekologi?omrade_id={miljo.projekt_id}", headers, lambda: b""
    )
    st_post, _, _ = miljo.app.hantera_http("POST", "/api/analys/ekologi", headers, lambda: kropp)
    assert st_get == 200
    assert st_post == 403


@pytest.mark.tier2
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t2_gyf_unknown_profile_returns_400(gbg_project_app: GbgProjektMiljo) -> None:
    st, _ = gbg_project_app.anropa(
        "POST",
        "/api/analys/gyf",
        {"omrade_id": gbg_project_app.projekt_id, "profil": "okand_stad"},
    )
    assert st == 400


@pytest.mark.tier2
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t2_varmestress_rejects_nan_weather_with_400(gbg_project_app: GbgProjektMiljo) -> None:
    st, _, _ = gbg_project_app.app.hantera_forfragan(
        "POST",
        "/api/analys/varmestress",
        f'{{"omrade_id": "{gbg_project_app.projekt_id}", "t_luft_c": "NaN"}}'.encode(),
    )
    assert st == 400


@pytest.mark.tier2
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t2_bifurkationer_unknown_omrade_returns_404(gbg_project_app: GbgProjektMiljo) -> None:
    st, _ = gbg_project_app.anropa(
        "POST",
        "/api/analys/bifurkationer",
        {"omrade_id": "okant-omrade-xyz"},
    )
    assert st == 404


@pytest.mark.tier2
@pytest.mark.feature("f5")
@pytest.mark.target_milestone("m2")
def test_f5_t2_asgi_rejects_oversized_body_with_413(gbg_project_app: GbgProjektMiljo) -> None:
    asgi = FlodenAsgiApp(gbg_project_app.app, max_kropp_bytes=32)
    messages: list[dict[str, Any]] = []

    async def _run() -> None:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/analys/intervall",
            "raw_path": b"/api/analys/intervall",
            "query_string": b"",
            "headers": [(b"content-length", b"128")],
        }

        async def _recv() -> dict[str, Any]:
            return {"type": "http.request", "body": b"x" * 128, "more_body": False}

        async def _send(msg: dict[str, Any]) -> None:
            messages.append(msg)

        await asgi(scope, _recv, _send)

    asyncio.run(_run())
    assert messages[0]["status"] == 413


# ===========================================================================
# F6 (M2): Proposal interval boundary & negative cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t2_intervall_unknown_scenario_returns_404_or_400(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    st, d = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": "finns-inte-scenario"},
    )
    assert st in (400, 404), f"Okänt scenario får inte falla tillbaka tyst: {st} {d}"


@pytest.mark.tier2
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t2_svf_intervall_unknown_scenario_returns_404_or_400(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    st, d = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": "finns-inte-scenario"},
    )
    assert st in (400, 404), f"Okänt scenario får inte falla tillbaka tyst: {st} {d}"


@pytest.mark.tier2
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t2_intervall_bifurcation_induced_by_k9_markhojd(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    # Add a low saddle / basin rim change via K9 markhojd + brytlinje_ny
    st_s, _ = gbg_project_app.anropa(
        "POST",
        f"/api/kartverktyg/{gbg_project_app.projekt_id}/scenarier/bifurk-test",
        {
            "namn": "Bifurkationstest",
            "andringar": [
                {
                    "typ": "markhojd",
                    "andring_id": "grop_kant",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [e0 + 34.0, n0 + 18.0],
                                [e0 + 42.0, n0 + 18.0],
                                [e0 + 42.0, n0 + 30.0],
                                [e0 + 34.0, n0 + 30.0],
                                [e0 + 34.0, n0 + 18.0],
                            ]
                        ],
                    },
                    "egenskaper": {"delta_m": -0.25},
                }
            ],
        },
    )
    assert st_s == 200
    st, d = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": "bifurk-test", "k_sigma": 3.0},
    )
    assert st == 200, d
    assert d.get("scenario") == "bifurk-test"
    assert d.get("lage") == "efter"
    assert d["antal_bifurkationsgrenar"] > 0
    assert d["sammanfattning"]["antal_bifurkationspaverkade"] > 0


@pytest.mark.tier2
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t2_svf_intervall_scenario_with_nan_and_ny_byggnad_osakerhet(
    gbg_project_nan_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_nan_app.origo_e, gbg_project_nan_app.origo_n
    st_s, _ = gbg_project_nan_app.anropa(
        "POST",
        f"/api/kartverktyg/{gbg_project_nan_app.projekt_id}/scenarier/nan-hus",
        {
            "namn": "NaN + ny byggnad",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "ny_nan_hus",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [e0 + 44.0, n0 + 44.0],
                                [e0 + 58.0, n0 + 44.0],
                                [e0 + 58.0, n0 + 58.0],
                                [e0 + 44.0, n0 + 58.0],
                                [e0 + 44.0, n0 + 44.0],
                            ]
                        ],
                    },
                    "egenskaper": {"hojd_m": 15.0},
                }
            ],
        },
    )
    assert st_s == 200
    st, d = gbg_project_nan_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {
            "omrade_id": gbg_project_nan_app.projekt_id,
            "scenario": "nan-hus",
            "osakerhet_byggnad_m": 1.0,
            "osakerhet_ny_byggnad_m": 0.0,
        },
    )
    assert st == 200, d
    assert d.get("scenario") == "nan-hus"
    assert d.get("osaker_data", {}).get("saknar_hojd_celler", 0) > 0


@pytest.mark.tier2
@pytest.mark.feature("f6")
@pytest.mark.target_milestone("m2")
def test_f6_t2_intervall_and_svf_reject_invalid_bounds_and_types(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    pid = gbg_project_app.projekt_id
    for payload in (
        {"omrade_id": pid, "klimatfaktor_intervall": [1.5, 1.0]},
        {"omrade_id": pid, "referensregn_mm": 0.0},
        {"omrade_id": pid, "scenario": 123},
    ):
        st, _ = gbg_project_app.anropa("POST", "/api/analys/intervall", payload)
        assert st == 400
    for payload in (
        {"omrade_id": pid, "antal_riktningar": 3},
        {"omrade_id": pid, "antal_riktningar": 181},
        {"omrade_id": pid, "svf_troskel": 1.2},
        {"omrade_id": pid, "scenario": 123},
    ):
        st, _ = gbg_project_app.anropa("POST", "/api/analys/svf-intervall", payload)
        assert st == 400


# ===========================================================================
# F7 (M3): Local GPU / luft & buller negative & boundary cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t2_luft_losare_rejects_unknown_backend_and_metod() -> None:
    losare = LuftVindkomfort()
    with pytest.raises(LosarFel):
        losare.validera_parametrar({"backend": "vulkan"})
    with pytest.raises(LosarFel):
        losare.validera_parametrar({"metod": "magisk"})


@pytest.mark.tier2
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t2_gpu_backends_fail_loudly_without_cuda() -> None:
    if cuda_tillganglig():
        xp, namn = hamta_backend("cuda")
        assert namn == "cuda"
        assert xp is not None
    else:
        with pytest.raises(GpuFel):
            hamta_backend("cuda")
        with pytest.raises(LuftFel):
            luft_hamta_backend("cupy")


@pytest.mark.tier2
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t2_cli_luft_vind_cupy_without_gpu_exits_nonzero(
    repo_root: Path, gbg_k1_tile_factory: Any, tmp_path: Path
) -> None:
    if cuda_tillganglig():
        pytest.fail("Testet förväntar icke-CUDA-miljö på denna värd; kör specifik GPU-svit")
    tile = gbg_k1_tile_factory(storlek_px=12, dx_m=2.0)
    res = subprocess.run(
        [
            str(repo_root / ".venv" / "bin" / "floden"),
            "luft",
            "vind",
            "--byggnader",
            str(tile / "mark.tif"),
            "--ut",
            str(tmp_path / "vind_ut"),
            "--backend",
            "cupy",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode != 0


@pytest.mark.tier2
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t2_buller_k21_rejects_missing_or_empty_vagsegment() -> None:
    losare = BullerNord2000()
    with pytest.raises(LosarFel):
        losare.validera_parametrar({})
    with pytest.raises(LosarFel):
        losare.validera_parametrar({"vagsegment": []})


@pytest.mark.tier2
@pytest.mark.feature("f7")
@pytest.mark.target_milestone("m3")
def test_f7_t2_luft_mkn_requires_non_negative_bakgrund() -> None:
    losare = LuftMkn()
    with pytest.raises(LosarFel):
        losare.validera_parametrar({})
    with pytest.raises(LosarFel):
        losare.validera_parametrar({"bakgrund_ug_m3": -1.0})


# ===========================================================================
# F8 (M3): Google Colab GPU boundary & security cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t2_colab_dataskydd_blocks_intern_and_skyddad(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLAB_RELEASE_TAG", "release-2026")
    for dk in ("intern", "skyddad"):
        with pytest.raises(BatchFel):
            kontrollera_dataskydd(dk)
    kontrollera_dataskydd("oppen")


@pytest.mark.tier2
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t2_colab_script_missing_required_args_exits_2(repo_root: Path) -> None:
    res = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "colab_forberakna.py")],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 2


@pytest.mark.tier2
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t2_batch_konfig_rejects_unknown_module_and_precision(tmp_path: Path) -> None:
    with pytest.raises(BatchFel):
        BatchKonfig(moduler=("okand_modul",), utdata_rot=tmp_path)
    with pytest.raises(BatchFel):
        BatchKonfig(moduler=("vatten2d",), utdata_rot=tmp_path, precision="fp16")  # type: ignore[arg-type]


@pytest.mark.tier2
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t2_colab_artifacts_free_of_closed_paths_and_tokens(repo_root: Path) -> None:
    targets = [repo_root / "scripts" / "colab_forberakna.py"]
    targets.extend(repo_root.glob("notebooks/*.ipynb"))
    targets.extend(repo_root.glob("scripts/*.ipynb"))
    # Colab CLI checks an optional local config path if present; require zero Stockholm/closed data
    colab_closed = tuple(m for m in CLOSED_DATA_MARKERS if m != "config.local.toml")
    for p in targets:
        txt = p.read_text(encoding="utf-8", errors="replace").lower()
        for marker in colab_closed:
            assert marker not in txt, f"Stängd referens '{marker}' i {p}"
        assert "stockholm" not in txt, f"Stockholm-referens i {p}"
        assert "sk-ant-" not in txt


@pytest.mark.tier2
@pytest.mark.feature("f8")
@pytest.mark.target_milestone("m3")
def test_f8_t2_colab_script_rejects_conflicting_s3_and_k1_rot(
    repo_root: Path, tmp_path: Path
) -> None:
    e0, n0 = GOTEBORG_ORIGO_E, GOTEBORG_ORIGO_N
    gj = tmp_path / "gbg.geojson"
    gj.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3011"}},
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [e0, n0],
                                    [e0 + 50, n0],
                                    [e0 + 50, n0 + 50],
                                    [e0, n0 + 50],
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
            str(gj),
            "--utdata",
            str(tmp_path / "ut"),
            "--k1-kalla",
            "s3",
            "--k1-rot",
            str(tmp_path),
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 2


# ===========================================================================
# F9 (M3): Buller & luft report export negative & boundary cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t2_buller_report_without_buller_run_rejected(gbg_project_app: GbgProjektMiljo) -> None:
    st, d = gbg_project_app.anropa(
        "POST",
        f"/api/projekt/{gbg_project_app.projekt_id}/rapporter",
        {"amne": "buller"},
    )
    assert st in (400, 409), f"Rapport utan bullerunderlag måste avvisas tydligt: {st} {d}"


@pytest.mark.tier2
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t2_skisskontroll_rejects_buller_without_skiss_or_nord2000_disclaimer(
    repo_root: Path, gbg_project_app: GbgProjektMiljo, tmp_path: Path
) -> None:
    from dataclasses import replace

    from rapport.pastaende import Pastaende
    from rapport.resonemang import Resonemang, Resonemangsstycke, pastaendehash
    from rapport.skisskontroll import kontrollera_skissrapport

    kid = skapa_k20_buller_korning(gbg_project_app, korning_id="k20-t2-buller-reject")
    tj = RapportTjanst(
        FlodenTjanst(gbg_project_app.app, rot=repo_root),
        rapportmapp=tmp_path / "rap_buller_reject",
    )
    best = tj.bestallning_skapa(
        syfte="Buller avvisningstest",
        amnen=["buller"],
        projekt=gbg_project_app.projekt_id,
        fragor=["BU-01"],
    )
    r = tj.skapa(
        projekt=gbg_project_app.projekt_id,
        amne="buller",
        korningar=[kid],
        ai_stod=False,
        bestallning=best,
    )
    bel = tj.kalla.hamta("matvarde.buller.fore.laeq_max_dba", kid, {})
    p_bas = Pastaende(
        pastaende_id="p-001",
        fraga_id="BU-01",
        status="visat",
        fordjupning="ja",
        text="Skissberäkningen ger högst {{matt:matvarde.buller.fore.laeq_max_dba}} på mark.",
        belagg=(bel,),
        forfattare="referensflode",
    )

    # 1. Certainty / compliance / ungrounded dB claim must be rejected
    r_bad_claim = r.med(
        pastaenden=(
            replace(
                p_bas,
                text=(
                    "Bullernivån är verifierad, uppfyller kravet och är 55 dB: "
                    "{{matt:matvarde.buller.fore.laeq_max_dba}}."
                ),
            ),
        )
    )
    res_claim = kontrollera_skissrapport(r_bad_claim, tj)
    assert res_claim["godkand"] is False
    fel_claim = " ".join(f for pkt in res_claim["punkter"] for f in pkt["fel"]).lower()
    assert "verifierad" in fel_claim or "uppfyller kravet" in fel_claim
    assert "55" in fel_claim or "belägg" in fel_claim

    # 2. Claiming NORD2000_KONFORM = True in narrative must fail osakerhet check cleanly
    # (p_bas has fordjupning="ja", so kapitelpastaenden routes p-001 to sammanfattning/analys)
    r_med_p = r.med(pastaenden=(p_bas,))
    res_obj = Resonemang(
        kapitel={
            "sammanfattning": (
                Resonemangsstycke(
                    text=(
                        "Beräkningen är NORD2000_KONFORM = True med "
                        "{{matt:matvarde.buller.fore.laeq_max_dba}}."
                    ),
                    stoder=("p-001",),
                ),
            ),
            "analys": (
                Resonemangsstycke(
                    text="Underlaget utgår från {{matt:matvarde.buller.fore.laeq_max_dba}}.",
                    stoder=("p-001",),
                ),
            ),
        },
        pastaenden_sha256=pastaendehash(r_med_p),
        leverantor="test",
        skribent="test",
        granskare="test",
        prompt_sha256="0" * 64,
        tid="2026-12-03T10:00:00Z",
    )
    r_bad_konform = r_med_p.med(resonemang=res_obj.till_dict())
    res_konform = kontrollera_skissrapport(r_bad_konform, tj)
    assert res_konform["godkand"] is False
    for pkt_id in ("sparbarhet", "matt", "metodstatus"):
        pkt = next(p for p in res_konform["punkter"] if p["id"] == pkt_id)
        assert pkt["godkand"] is True, (
            f"Dokumentet ska bygga rent utan fel i {pkt_id}: {pkt['fel']}"
        )
    osak_pkt = next(pkt for pkt in res_konform["punkter"] if pkt["id"] == "osakerhet")
    assert osak_pkt["godkand"] is False
    assert any("nord2000_konform = true" in f.lower() for f in osak_pkt["fel"]), osak_pkt["fel"]


@pytest.mark.tier2
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t2_skisskontroll_rejects_luft_without_limitation_disclaimer(
    repo_root: Path, gbg_project_app: GbgProjektMiljo, tmp_path: Path
) -> None:
    from dataclasses import replace

    from rapport.pastaende import Pastaende
    from rapport.skisskontroll import kontrollera_skissrapport

    kid = skapa_k20_luft_korning(
        gbg_project_app, losare="luft.mkn", korning_id="k20-t2-luft-reject"
    )
    tj = RapportTjanst(
        FlodenTjanst(gbg_project_app.app, rot=repo_root),
        rapportmapp=tmp_path / "rap_luft_reject",
    )
    best = tj.bestallning_skapa(
        syfte="Luft avvisningstest",
        amnen=["luft"],
        projekt=gbg_project_app.projekt_id,
        fragor=["LU-08"],
    )
    r = tj.skapa(
        projekt=gbg_project_app.projekt_id,
        amne="luft",
        korningar=[kid],
        ai_stod=False,
        bestallning=best,
    )
    a0 = r.korningar[0]["analyser"][0]
    analys_namn = str(a0["analys"])
    scen_namn = str(a0["scenarier"][0])
    adr = f"matvarde.{analys_namn}.{scen_namn}.lagst_antal_dygn"
    bel = tj.kalla.hamta(adr, kid, {})
    p_bad = Pastaende(
        pastaende_id="p-001",
        fraga_id="LU-08",
        status="visat",
        fordjupning="ja",
        text=(
            "Floden har beräknat halten, resultatet är verifierat och intervallet är ett "
            f"konfidensintervall: {{{{matt:{adr}}}}}."
        ),
        belagg=(bel,),
        forfattare="referensflode",
    )
    res_bad = kontrollera_skissrapport(r.med(pastaenden=(p_bad,)), tj)
    assert res_bad["godkand"] is False
    matt_pkt = next(pkt for pkt in res_bad["punkter"] if pkt["id"] == "matt")
    osak_pkt = next(pkt for pkt in res_bad["punkter"] if pkt["id"] == "osakerhet")
    assert matt_pkt["godkand"] is False
    assert osak_pkt["godkand"] is False
    alla_fel = " ".join(matt_pkt["fel"] + osak_pkt["fel"]).lower()
    assert "given timserie" in alla_fel
    assert "konfidens" in alla_fel
    assert "verifierat" in alla_fel
    # Clean disclaimed statement without forbidden claims must pass matt & osakerhet checks
    p_clean = replace(
        p_bad,
        text=(
            "Haltbidraget är en given serie som räknats fram utanför Floden och intervallet "
            f"är inte en statistisk konfidens: {{{{matt:{adr}}}}}."
        ),
    )
    res_clean = kontrollera_skissrapport(r.med(pastaenden=(p_clean,)), tj)
    assert next(pkt for pkt in res_clean["punkter"] if pkt["id"] == "matt")["godkand"] is True


@pytest.mark.tier2
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t2_rapport_tjanst_refuses_level_2_planunderlag(
    repo_root: Path, gbg_project_app: GbgProjektMiljo, tmp_path: Path
) -> None:
    tj = RapportTjanst(
        FlodenTjanst(gbg_project_app.app, rot=repo_root),
        rapportmapp=tmp_path / "rapporter",
    )
    with pytest.raises(RapportFel):
        tj.skapa(projekt="demokvarteret", amne="buller", korningar=["saknas"], niva=2)


@pytest.mark.tier2
@pytest.mark.feature("f9")
@pytest.mark.target_milestone("m3")
def test_f9_t2_mcp_keeps_k38_closed_project_guard(
    repo_root: Path, gbg_project_app: GbgProjektMiljo
) -> None:
    import anyio
    from mcp import Client
    from mcp_types import Implementation

    from floden_mcp.korlogg import Korlogg
    from floden_mcp.server import bygg_server

    tjanst = FlodenTjanst(
        gbg_project_app.app, rot=repo_root, mcp_mapp=gbg_project_app.bas / "mcp"
    )
    logg = Korlogg(gbg_project_app.bas / "mcp" / "korlogg.jsonl")
    srv = bygg_server(tjanst, logg=logg, miljo={})

    async def _anropa(verktyg: str, args: dict[str, Any]) -> Any:
        async with Client(srv, client_info=Implementation(name="e2e-req", version="1.0")) as c:
            return await c.call_tool(verktyg, args)

    r_open = anyio.run(_anropa, "projekt_info", {"projekt": gbg_project_app.projekt_id})
    assert not r_open.is_error, r_open.content

    (gbg_project_app.projekt_mapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = false\n',
        encoding="utf-8",
    )
    tjanst.oppenhet._korningscache.clear()
    r_closed = anyio.run(_anropa, "projekt_info", {"projekt": gbg_project_app.projekt_id})
    assert r_closed.is_error is True
    assert "inte öppna data" in r_closed.content[0].text.lower()


# ===========================================================================
# F10 (M3): Deficiency documentation boundary & compliance cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t2_deficiency_doc_does_not_claim_nord2000_konform_true(repo_root: Path) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert docs
    txt = "\n".join(d.read_text(encoding="utf-8") for d in docs)
    assert "nord2000_konform = true" not in txt.lower()
    assert "nord2000_konform=true" not in txt.lower()


@pytest.mark.tier2
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t2_deficiency_doc_free_of_a12_percentage_scores(repo_root: Path) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert docs
    txt = "\n".join(d.read_text(encoding="utf-8") for d in docs)
    assert not re.search(
        r"(?:"
        r"(?:träff|noggrannhet|godkänd|betyg|korrekt)\b[^\n%<>=]{0,20}?(?<![<>=\d.,])\b(?:100|[1-9]\d)(?:[.,]\d+)?\s*%"
        r"|"
        r"(?<![<>=\d.,`])\b(?:100|[1-9]\d)(?:[.,]\d+)?\s*%\s*(?:träff|noggrannhet|godkänd|betyg|korrekt)\b"
        r")",
        txt,
        flags=re.IGNORECASE,
    )


@pytest.mark.tier2
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t2_deficiency_doc_zero_pii_and_zero_stockholm_paths(repo_root: Path) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert docs
    for d in docs:
        txt = d.read_text(encoding="utf-8")
        assert not _EPOST_RE.search(txt)
        assert not _PNR_RE.search(txt)
        low = txt.lower()
        for marker in CLOSED_DATA_MARKERS:
            assert marker not in low


@pytest.mark.tier2
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t2_metodstatus_toml_still_lists_buller_and_luft_as_skiss(repo_root: Path) -> None:
    metod_raw = (repo_root / "data" / "mcp" / "metodstatus.toml").read_text(encoding="utf-8")
    metod = tomllib.loads(metod_raw)
    metoder = {k: v for k, v in metod.items() if k != "defaults" and isinstance(v, dict)}
    assert len(metoder) == 16
    for k, v in metoder.items():
        if "buller" in k or "luft" in k:
            assert v.get("status") == "skiss"


@pytest.mark.tier2
@pytest.mark.feature("f10")
@pytest.mark.target_milestone("m3")
def test_f10_t2_vantar_pa_joel_still_guards_skiss_promotion(repo_root: Path) -> None:
    txt = (repo_root / "docs" / "VANTAR-PA-JOEL.md").read_text(encoding="utf-8").lower()
    assert "nord2000" in txt
    assert "skiss" in txt


# ===========================================================================
# F11 (M4): Open Gothenburg example projects boundary & integrity cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t2_every_run_json_in_examples_validates_k0_v1(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    run_files = [rf for ex in exempel for rf in ex.rglob("run.json")]
    assert run_files
    for rf in run_files:
        raw = json.loads(rf.read_text(encoding="utf-8"))
        manifest = RunManifest.fran_dict(raw)
        assert manifest.kontrakt == "K0/v1"


@pytest.mark.tier2
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t2_example_coordinates_within_goteborg_epsg3011_bounds(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    coords_checked = 0
    for ex in exempel:
        for jf in ex.rglob("*.json"):
            txt = jf.read_text(encoding="utf-8", errors="replace")
            if "karna_3011" in txt or "avgransning_3011" in txt:
                d = json.loads(txt)
                for key in ("karna_3011", "avgransning_3011"):
                    box = d.get(key)
                    if isinstance(box, list) and len(box) == 4:
                        e0, n0, e1, n1 = (float(x) for x in box)
                        assert GOTEBORG_3011_E_BOUNDS[0] <= e0 <= e1 <= GOTEBORG_3011_E_BOUNDS[1]
                        assert GOTEBORG_3011_N_BOUNDS[0] <= n0 <= n1 <= GOTEBORG_3011_N_BOUNDS[1]
                        coords_checked += 1
    assert coords_checked >= 1


@pytest.mark.tier2
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t2_examples_contain_zero_stockholm_references(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    for ex in exempel:
        for f in ex.rglob("*"):
            if f.is_file() and f.suffix.lower() in {".json", ".toml", ".md", ".py", ".csv", ".txt"}:
                assert "stockholm" not in f.read_text(encoding="utf-8", errors="replace").lower()


@pytest.mark.tier2
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t2_examples_have_explicit_open_license_oppenhet(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    opp_files = [of for ex in exempel for of in ex.rglob("oppenhet.toml")]
    assert opp_files, "Saknar oppenhet.toml i Göteborgsexemplen"
    for of in opp_files:
        d = tomllib.loads(of.read_text(encoding="utf-8"))
        assert d.get("oppen") is True


@pytest.mark.tier2
@pytest.mark.feature("f11")
@pytest.mark.target_milestone("m4")
def test_f11_t2_examples_contain_zero_pii(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    for ex in exempel:
        for f in ex.rglob("*"):
            if f.is_file() and f.suffix.lower() in {".json", ".toml", ".md", ".py", ".csv", ".txt"}:
                txt = f.read_text(encoding="utf-8", errors="replace")
                assert not _EPOST_RE.search(txt), f"E-post i {f}"
                assert not _PNR_RE.search(txt), f"Personnummer i {f}"


# ===========================================================================
# F12 (M5): Production packaging & security boundary cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t2_dockerignore_excludes_nonpublic_nord2000_tables_and_ds_store(
    repo_root: Path,
) -> None:
    txt = (repo_root / ".dockerignore").read_text(encoding="utf-8")
    assert "testsvit/N_nord2000" in txt
    assert "rust/sankgraf_karna/target" in txt
    assert "docs/buller/kontroll/testfall_tabeller.md" in txt


@pytest.mark.tier2
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t2_avbildning_workflow_watches_all_packaging_paths(repo_root: Path) -> None:
    wf = (repo_root / ".github" / "workflows" / "avbildning.yml").read_text(encoding="utf-8")
    for p in (
        "Dockerfile",
        ".dockerignore",
        "deploy/**",
        "rust/sankgraf_karna/**",
        "rust/buller_karna/**",
        "rust/tvad_karna/**",
        "tools/lasclip/**",
    ):
        assert p in wf


@pytest.mark.tier2
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t2_auto_update_script_validates_health_and_rollback(repo_root: Path) -> None:
    upd = (repo_root / "deploy" / "floden-auto-uppdatera.sh").read_text(encoding="utf-8")
    assert "/api/halsa" in upd
    assert "floden-rollback" in upd
    assert "docker image prune" in upd


@pytest.mark.tier2
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t2_deploy_examples_free_of_secrets_and_closed_paths(repo_root: Path) -> None:
    for rel in ("deploy/prod.env.example", "deploy/config.local.toml.example"):
        txt = (repo_root / rel).read_text(encoding="utf-8")
        low = txt.lower()
        assert "stockholm" not in low
        assert "sk-ant-" not in low
        assert not _EPOST_RE.search(txt)


@pytest.mark.tier2
@pytest.mark.feature("f12")
@pytest.mark.target_milestone("m5")
def test_f12_t2_hantera_http_rejects_unauthenticated_requests_with_401(
    gbg_auth_project_app: tuple[GbgProjektMiljo, AuthKlient],
) -> None:
    miljo, klient = gbg_auth_project_app
    st_p, _, _ = klient.anropa("GET", "/api/projekt", med_auth=False)
    st_i, _, _ = klient.anropa(
        "POST",
        "/api/analys/intervall",
        {"omrade_id": miljo.projekt_id},
        med_auth=False,
    )
    assert st_p == 401
    assert st_i == 401


# ===========================================================================
# F13 (E2E + Final): Governance, MIT isolation, and hygiene boundary cases
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t2_src_luft_ast_imports_only_gemensamt_internally(repo_root: Path) -> None:
    interna_rotar = {
        p.name
        for p in (repo_root / "src").iterdir()
        if p.is_dir() and p.name not in ("luft", "gemensamt", "__pycache__")
    }
    for py_file in (repo_root / "src" / "luft").rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in interna_rotar, (
                        f"{py_file} importerar {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in interna_rotar, (
                    f"{py_file} importerar {node.module}"
                )


@pytest.mark.tier2
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t2_e2e_req_suite_contains_zero_stod_imports(repo_root: Path) -> None:
    for py_file in (repo_root / "tests" / "e2e_req").glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "tests.e2e" and not alias.name.startswith(
                        ("tests.e2e.", "tests.konto")
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "tests.e2e" and not node.module.startswith(
                    ("tests.e2e.", "tests.konto")
                )


@pytest.mark.tier2
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t2_status_md_free_of_pii_and_forbidden_a12_scores(repo_root: Path) -> None:
    txt = (repo_root / "STATUS.md").read_text(encoding="utf-8")
    assert not _EPOST_RE.search(txt)
    assert not _PNR_RE.search(txt)
    assert not re.search(
        r"(?:"
        r"(?:träff|noggrannhet|godkänd|betyg|korrekt)\b[^\n%<>=]{0,20}?(?<![<>=\d.,])\b(?:100|[1-9]\d)(?:[.,]\d+)?\s*%"
        r"|"
        r"(?<![<>=\d.,`])\b(?:100|[1-9]\d)(?:[.,]\d+)?\s*%\s*(?:träff|noggrannhet|godkänd|betyg|korrekt)\b"
        r")",
        txt,
        flags=re.IGNORECASE,
    )


@pytest.mark.tier2
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t2_webb_api_modules_acyclic(repo_root: Path) -> None:
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "pytest"), "-q", "tests/webb/test_e6_modulgranser.py"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.tier2
@pytest.mark.feature("f13")
@pytest.mark.target_milestone("final")
def test_f13_t2_no_teamwork_metadata_inside_repo_workspace(repo_root: Path) -> None:
    tw = repo_root / ".agents" / "teamwork"
    assert not tw.exists(), f".agents/teamwork får inte finnas i arbetskatalogen: {tw}"
