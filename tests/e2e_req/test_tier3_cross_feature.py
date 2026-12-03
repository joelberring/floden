"""Tier 3 E2E tests — pairwise cross-feature interactions across F1–F13."""

from __future__ import annotations

import ast
import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from tests.e2e_req.conftest import (
    CLOSED_DATA_MARKERS,
    LOCKED_SHA256,
    GbgProjektMiljo,
    las_docx_text,
    las_pdf_text,
    polla_rapportjobb,
    skapa_k20_buller_korning,
    skapa_k20_luft_korning,
    verifiera_lasta_sha256,
)

from buller.losare_k21 import NORD2000_KONFORM
from gemensamt.manifest import RunManifest
from karna.batch import TILLATNA_MODULER, kontrollera_dataskydd
from karna.luft_losare import LuftVindkomfort
from rapport.skisskontroll import kontrollera_skissrapport as kontrollera_rapport
from surrogat import FlodenMotor
from webb.asgi import FlodenAsgiApp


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


@pytest.mark.tier3
@pytest.mark.feature("f4", "f6")
@pytest.mark.target_milestone("m2")
def test_f4_x_f6_cli_created_project_supports_scenario_intervall_and_svf(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    st_s, _ = gbg_project_app.anropa(
        "POST",
        f"/api/kartverktyg/{gbg_project_app.projekt_id}/scenarier/kors-f4-f6",
        {
            "namn": "Kors F4 F6",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "hus_f4_f6",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [e0 + 36.0, n0 + 36.0],
                                [e0 + 52.0, n0 + 36.0],
                                [e0 + 52.0, n0 + 52.0],
                                [e0 + 36.0, n0 + 52.0],
                                [e0 + 36.0, n0 + 36.0],
                            ]
                        ],
                    },
                    "egenskaper": {"hojd_m": 20.0},
                }
            ],
        },
    )
    assert st_s == 200
    st_v, d_v = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": "kors-f4-f6"},
    )
    st_svf, d_svf = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": gbg_project_app.projekt_id, "scenario": "kors-f4-f6"},
    )
    assert st_v == 200 and d_v.get("scenario") == "kors-f4-f6"
    assert d_v["yttre_minkowski_skillnad"]["ar_yttre_minkowski_grans"] is True
    assert st_svf == 200 and d_svf.get("scenario") == "kors-f4-f6"
    assert d_svf["yttre_minkowski_skillnad"]["mask"] == "gemensam_oppen_mark"


@pytest.mark.tier3
@pytest.mark.feature("f5", "f6")
@pytest.mark.target_milestone("m2")
def test_f5_x_f6_single_scenario_consistent_across_gyf_utci_svf_and_water(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    st_s, _ = gbg_project_app.anropa(
        "POST",
        f"/api/kartverktyg/{gbg_project_app.projekt_id}/scenarier/gemensam-scen",
        {
            "namn": "Gemensamt förslag",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "ny_gem_hus",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [e0 + 40.0, n0 + 40.0],
                                [e0 + 56.0, n0 + 40.0],
                                [e0 + 56.0, n0 + 56.0],
                                [e0 + 40.0, n0 + 56.0],
                                [e0 + 40.0, n0 + 40.0],
                            ]
                        ],
                    },
                    "egenskaper": {"hojd_m": 16.0},
                }
            ],
        },
    )
    assert st_s == 200
    pid = gbg_project_app.projekt_id
    st_gyf, _ = gbg_project_app.anropa(
        "POST",
        "/api/analys/gyf",
        {"omrade_id": pid, "profil": "goteborg", "scenario": "gemensam-scen"},
    )
    st_utci, _ = gbg_project_app.anropa(
        "POST",
        "/api/analys/varmestress",
        {
            "omrade_id": pid,
            "scenario": "gemensam-scen",
            "t_luft_c": 25.0,
            "vind_10m_m_s": 2.0,
            "relativ_fuktighet_pct": 50.0,
            "sol_direkt_w_m2": 600.0,
            "solhojd_grad": 45.0,
        },
    )
    st_svf, d_svf = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": pid, "scenario": "gemensam-scen"},
    )
    st_wat, d_wat = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {"omrade_id": pid, "scenario": "gemensam-scen"},
    )
    assert st_gyf == 200
    assert st_utci == 200
    assert st_svf == 200 and d_svf.get("scenario") == "gemensam-scen"
    assert st_wat == 200 and d_wat.get("scenario") == "gemensam-scen"


@pytest.mark.tier3
@pytest.mark.feature("f6", "f13")
@pytest.mark.target_milestone("final")
def test_f6_x_f13_scenario_interval_impl_respects_2000_line_and_acyclic_boundaries(
    repo_root: Path,
) -> None:
    for p in sorted((repo_root / "src" / "webb").glob("api*.py")):
        assert len(p.read_text(encoding="utf-8").splitlines()) < 2000
    kartapi = repo_root / "webb" / "src" / "karta" / "kartapi.ts"
    assert len(kartapi.read_text(encoding="utf-8").splitlines()) < 2000
    res = subprocess.run(
        [str(repo_root / ".venv" / "bin" / "pytest"), "-q", "tests/webb/test_e6_modulgranser.py"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0


@pytest.mark.tier3
@pytest.mark.feature("f7", "f13")
@pytest.mark.target_milestone("m3")
def test_f7_x_f13_luft_backend_forwarding_preserves_mit_isolation(repo_root: Path) -> None:
    pv = LuftVindkomfort().validera_parametrar({"backend": "numpy", "metod": "snabbvind"})
    assert pv["backend"] == "numpy"
    assert pv["metod"] == "snabbvind"
    interna_rotar = {
        p.name
        for p in (repo_root / "src").iterdir()
        if p.is_dir() and p.name not in ("luft", "gemensamt", "__pycache__")
    }
    for py_file in (repo_root / "src" / "luft").rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in interna_rotar


@pytest.mark.tier3
@pytest.mark.feature("f7", "f8")
@pytest.mark.target_milestone("m3")
def test_f7_x_f8_local_luft_and_colab_open_data_contract(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "luft" in TILLATNA_MODULER
    colab_txt = (repo_root / "scripts" / "colab_forberakna.py").read_text(encoding="utf-8").lower()
    assert "stockholm.geojson" not in colab_txt
    monkeypatch.setenv("COLAB_GPU", "1")
    kontrollera_dataskydd("oppen")


@pytest.mark.tier3
@pytest.mark.feature("f7", "f9")
@pytest.mark.target_milestone("m3")
def test_f7_x_f9_buller_run_to_report_export_preserves_locks_and_disclaimers(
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
                    "id": "gbg_t3_vag",
                    "koordinater": [[e0 + 8.0, n0 + 10.0], [e0 + 68.0, n0 + 10.0]],
                    "adt_fordon_dygn": 4000,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 5.0,
                }
            ],
        },
    )
    assert st_b == 200 and d_b["nord2000_konform"] is False
    assert d_b["rapport_sparrad"] is False
    skapa_k20_buller_korning(gbg_project_app, korning_id="k20-t3-buller")
    st_r, d_r = gbg_project_app.anropa(
        "POST",
        f"/api/projekt/{gbg_project_app.projekt_id}/rapporter",
        {"amne": "buller"},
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
        assert "nord2000_konform = false" in dok_txt or "inte nord2000-konform" in dok_txt
    assert NORD2000_KONFORM is False
    assert verifiera_lasta_sha256() == LOCKED_SHA256


@pytest.mark.tier3
@pytest.mark.feature("f8", "f12")
@pytest.mark.target_milestone("m5")
def test_f8_x_f12_colab_and_dockerignore_jointly_exclude_closed_data(repo_root: Path) -> None:
    dockerignore = (repo_root / ".dockerignore").read_text(encoding="utf-8")
    colab = (repo_root / "scripts" / "colab_forberakna.py").read_text(encoding="utf-8").lower()
    assert "stockholm.geojson" not in colab
    for closed in ("config.local.toml", "data/lokal", "data/intern", "data/ledningar"):
        assert closed in dockerignore


@pytest.mark.tier3
@pytest.mark.feature("f9", "f10")
@pytest.mark.target_milestone("m3")
def test_f9_x_f10_report_disclaimers_aligned_with_deficiency_doc_and_locks(
    repo_root: Path,
) -> None:
    docs = _hitta_bristdokument(repo_root)
    assert docs
    txt = "\n".join(d.read_text(encoding="utf-8").lower() for d in docs)
    assert "nord2000" in txt and "cedval" in txt
    assert verifiera_lasta_sha256() == LOCKED_SHA256
    assert callable(kontrollera_rapport)


@pytest.mark.tier3
@pytest.mark.feature("f9", "f11")
@pytest.mark.target_milestone("m4")
def test_f9_x_f11_goteborg_examples_include_valid_buller_and_luft_reports(
    repo_root: Path,
) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    r_jsons = [p for ex in exempel for p in ex.rglob("rapport.json")]
    assert r_jsons, "Saknar sparad rapport.json i Göteborgsexemplen"
    samlat = "\n".join(p.read_text(encoding="utf-8", errors="replace").lower() for p in r_jsons)
    assert "skiss" in samlat
    assert "buller" in samlat and "luft" in samlat
    assert "nord2000_konform" in samlat or "nord2000" in samlat


@pytest.mark.tier3
@pytest.mark.feature("f1", "f11")
@pytest.mark.target_milestone("m4")
def test_f1_x_f11_surrogat_domain_artifacts_present_in_goteborg_example(repo_root: Path) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    motor = FlodenMotor(kvalitet="statisk")
    assert motor.kvalitet == "statisk"
    run_manifests = [
        RunManifest.fran_dict(json.loads(p.read_text(encoding="utf-8")))
        for ex in exempel
        for p in ex.rglob("run.json")
    ]
    assert any("surrogat" in m.modul.lower() for m in run_manifests)


@pytest.mark.tier3
@pytest.mark.feature("f4", "f12")
@pytest.mark.target_milestone("m5")
def test_f4_x_f12_rust_binaries_match_dockerfile_and_dockerignore(repo_root: Path) -> None:
    df = (repo_root / "Dockerfile").read_text(encoding="utf-8")
    di = (repo_root / ".dockerignore").read_text(encoding="utf-8")
    for crate_target in (
        "tools/lasclip/target",
        "rust/tvad_karna/target",
        "rust/sankgraf_karna/target",
        "rust/buller_karna/target",
    ):
        assert crate_target in di
        assert crate_target in df


@pytest.mark.tier3
@pytest.mark.feature("f2", "f11")
@pytest.mark.target_milestone("m4")
def test_f2_x_f11_post_merge_utci_and_dagsljus_present_in_goteborg_example(
    repo_root: Path,
) -> None:
    exempel = _hitta_goteborg_exempel(repo_root)
    assert exempel
    texter = "\n".join(
        p.read_text(encoding="utf-8", errors="replace").lower() + "\n" + p.as_posix().lower()
        for ex in exempel
        for p in ex.rglob("*")
        if p.is_file() and p.suffix in {".json", ".toml"}
    )
    assert "utci" in texter
    assert "dagsljus" in texter


@pytest.mark.tier3
@pytest.mark.feature("f3", "f12")
@pytest.mark.target_milestone("m5")
def test_f3_x_f12_clean_node_modules_and_zero_placeholders_in_webb_dist(repo_root: Path) -> None:
    assert not list(repo_root.parent.glob("floden-wt-*"))
    res = subprocess.run(
        [
            str(repo_root / ".venv" / "bin" / "pytest"),
            "-q",
            "tests/webb/test_klient_platshallare.py",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.tier3
@pytest.mark.feature("f5", "f9")
@pytest.mark.target_milestone("m3")
def test_f5_x_f9_samlad_report_with_buller_and_luft_supported(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    st_b, _ = gbg_project_app.anropa(
        "POST",
        "/api/analys/buller",
        {
            "omrade_id": gbg_project_app.projekt_id,
            "vagsegment": [
                {
                    "id": "gbg_samlad_vag",
                    "koordinater": [[e0 + 8.0, n0 + 10.0], [e0 + 68.0, n0 + 10.0]],
                    "adt_fordon_dygn": 4500,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 6.0,
                }
            ],
        },
    )
    assert st_b == 200
    st_l, _ = gbg_project_app.anropa(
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
                    "id": "gbg_samlad_vag",
                    "koordinater": [[e0 + 8.0, n0 + 10.0], [e0 + 68.0, n0 + 10.0]],
                    "adt_fordon_dygn": 4500,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 6.0,
                }
            ],
        },
    )
    assert st_l == 200
    kid_b = skapa_k20_buller_korning(gbg_project_app, korning_id="k20-t3-samlad-buller")
    kid_l = skapa_k20_luft_korning(
        gbg_project_app, losare="luft.mkn", korning_id="k20-t3-samlad-luft"
    )
    st_r, d_r = gbg_project_app.anropa(
        "POST",
        f"/api/projekt/{gbg_project_app.projekt_id}/rapporter",
        {"amne": "samlad", "amnen": ["buller", "luft"], "korningar": [kid_b, kid_l]},
    )
    assert st_r == 202, d_r
    d_j = polla_rapportjobb(gbg_project_app, d_r["jobb_id"])
    assert d_j["status"] == "klar", d_j
    assert d_j["kontroll"]["godkand"] is True, d_j
    assert d_j["kontroll"]["exporterad"] is True, d_j
    rid = d_j["rapport_id"]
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
        assert "nord2000_konform = false" in dok_txt or "inte nord2000-konform" in dok_txt
        assert "inte en statistisk konfidens" in dok_txt


@pytest.mark.tier3
@pytest.mark.feature("f6", "f12")
@pytest.mark.target_milestone("m5")
def test_f6_x_f12_asgi_handles_scenario_svf_intervall_and_halsa_concurrently(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    st_s, _ = gbg_project_app.anropa(
        "POST",
        f"/api/kartverktyg/{gbg_project_app.projekt_id}/scenarier/asgi-scen",
        {
            "namn": "ASGI Scenario",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "asgi_hus",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [e0 + 38.0, n0 + 38.0],
                                [e0 + 50.0, n0 + 38.0],
                                [e0 + 50.0, n0 + 50.0],
                                [e0 + 38.0, n0 + 50.0],
                                [e0 + 38.0, n0 + 38.0],
                            ]
                        ],
                    },
                    "egenskaper": {"hojd_m": 14.0},
                }
            ],
        },
    )
    assert st_s == 200
    asgi = FlodenAsgiApp(gbg_project_app.app, max_samtidiga_berakningar=2)

    async def _call(metod: str, path: str, body: bytes = b"") -> tuple[int, dict[str, Any]]:
        msgs: list[dict[str, Any]] = []
        hdrs = [(b"content-length", str(len(body)).encode("ascii"))] if body else []
        scope = {
            "type": "http",
            "method": metod,
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": hdrs,
        }
        sent = False

        async def _recv() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        async def _send(m: dict[str, Any]) -> None:
            msgs.append(m)

        await asgi(scope, _recv, _send)
        raw = b"".join(m.get("body", b"") for m in msgs[1:])
        return int(msgs[0]["status"]), json.loads(raw.decode("utf-8"))

    async def _both() -> tuple[tuple[int, dict[str, Any]], tuple[int, dict[str, Any]]]:
        kropp = json.dumps(
            {"omrade_id": gbg_project_app.projekt_id, "scenario": "asgi-scen"}
        ).encode("utf-8")
        return await asyncio.gather(
            _call("POST", "/api/analys/svf-intervall", kropp),
            _call("GET", "/api/halsa"),
        )

    (st_svf, d_svf), (st_h, d_h) = asyncio.run(_both())
    assert st_svf == 200 and d_svf.get("scenario") == "asgi-scen"
    assert st_h == 200 and d_h["status"] == "ok"
    for marker in CLOSED_DATA_MARKERS:
        assert marker not in json.dumps(d_svf).lower()
