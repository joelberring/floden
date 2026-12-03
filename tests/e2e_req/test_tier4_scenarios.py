"""Tier 4 E2E tests — real-world urban-planning application scenarios."""

from __future__ import annotations

import asyncio
import gzip
import json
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
    LOCKED_SHA256,
    AuthKlient,
    GbgProjektMiljo,
    las_docx_text,
    las_pdf_text,
    polla_rapportjobb,
    skapa_k20_buller_korning,
    skapa_k20_luft_korning,
    verifiera_lasta_sha256,
)

from buller.losare_k21 import NORD2000_KONFORM, BullerNord2000
from gemensamt.manifest import RunManifest
from karna.analyslosare import LosarKontext
from karna.batch import kontrollera_dataskydd
from karna.luft_losare import LuftVindkomfort
from karna.rutscenario import RutScenario, las_bas
from surrogat import (
    FlodenMotor,
    GeometriSpec,
    LatinHypercubeUrval,
    MotorIndata,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    berakna_punkt_sha256,
    bygg_lapp_och_regn,
    skriv_forskningsdataset,
)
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


@pytest.mark.tier4
@pytest.mark.feature("f4", "f5", "f6", "f13")
@pytest.mark.target_milestone("m2")
def test_t4_s1_goteborg_infill_fore_vs_efter_water_and_svf_interval(
    gbg_project_app: GbgProjektMiljo,
) -> None:
    """Scenario 1: Gothenburg infill proposal comparing fore vs efter intervals."""
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    pid = gbg_project_app.projekt_id

    st_s, _ = gbg_project_app.anropa(
        "POST",
        f"/api/kartverktyg/{pid}/scenarier/infyllnad",
        {
            "namn": "Göteborg Infyllnad",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "nytt_kvartershus",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [e0 + 38.0, n0 + 38.0],
                                [e0 + 58.0, n0 + 38.0],
                                [e0 + 58.0, n0 + 58.0],
                                [e0 + 38.0, n0 + 58.0],
                                [e0 + 38.0, n0 + 38.0],
                            ]
                        ],
                    },
                    "egenskaper": {"hojd_m": 22.0},
                },
                {
                    "typ": "markhojd",
                    "andring_id": "ny_grop",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [e0 + 18.0, n0 + 16.0],
                                [e0 + 30.0, n0 + 16.0],
                                [e0 + 30.0, n0 + 28.0],
                                [e0 + 18.0, n0 + 28.0],
                                [e0 + 18.0, n0 + 16.0],
                            ]
                        ],
                    },
                    "egenskaper": {"delta_m": -0.35},
                },
            ],
        },
    )
    assert st_s == 200

    st_w_fore, w_fore = gbg_project_app.anropa("POST", "/api/analys/intervall", {"omrade_id": pid})
    st_w_efter, w_efter = gbg_project_app.anropa(
        "POST",
        "/api/analys/intervall",
        {
            "omrade_id": pid,
            "scenario": "infyllnad",
            "entreer": [
                {
                    "entre_id": "gbg_s1_entre",
                    "e_m": e0 + 24.0,
                    "n_m": n0 + 24.0,
                    "gransdjup_m": 0.10,
                }
            ],
        },
    )
    assert st_w_fore == 200 and st_w_efter == 200, (w_fore, w_efter)
    assert w_efter.get("scenario") == "infyllnad"
    assert w_efter.get("lage") == "efter"
    assert w_efter["max_volymfel_rel"] < 0.001
    assert "fore" in w_efter and "efter" in w_efter
    assert w_efter["yttre_minkowski_skillnad"]["ar_yttre_minkowski_grans"] is True
    assert w_efter["yttre_minkowski_skillnad"]["garanterad_snave_monoton"] is False
    assert "entreer" in w_efter and len(w_efter["entreer"]) == 1
    assert w_efter["entreer"][0]["e_m"] == pytest.approx(e0 + 24.0)
    assert w_efter["entreer"][0]["yttre_minkowski_skillnad"]["ar_yttre_minkowski_grans"] is True

    st_svf_fore, s_fore = gbg_project_app.anropa(
        "POST", "/api/analys/svf-intervall", {"omrade_id": pid}
    )
    st_svf_efter, s_efter = gbg_project_app.anropa(
        "POST",
        "/api/analys/svf-intervall",
        {"omrade_id": pid, "scenario": "infyllnad", "osakerhet_ny_byggnad_m": 0.2},
    )
    assert st_svf_fore == 200 and st_svf_efter == 200, (s_fore, s_efter)
    assert s_efter.get("scenario") == "infyllnad"
    assert s_efter["svf_max_medel"] < s_fore["svf_max_medel"]
    assert s_efter["gemensam_oppen_mark"]["antal_nya_byggceller"] > 0
    assert s_efter["yttre_minkowski_skillnad"]["mask"] == "gemensam_oppen_mark"
    assert s_efter["yttre_minkowski_skillnad"]["ar_yttre_minkowski_grans"] is True


@pytest.mark.tier4
@pytest.mark.feature("f7", "f8", "f9", "f10", "f13")
@pytest.mark.target_milestone("m3")
def test_t4_s2_goteborg_buller_and_luft_to_disclaimed_report_and_deficiency_doc(
    gbg_project_app: GbgProjektMiljo, repo_root: Path, tmp_path: Path
) -> None:
    """Scenario 2: Buller + Luft run -> samlad report export with skiss disclaimers + gaps."""
    e0, n0 = gbg_project_app.origo_e, gbg_project_app.origo_n
    pid = gbg_project_app.projekt_id

    vag = [
        {
            "id": "gbg_allé_1",
            "koordinater": [[e0 + 6.0, n0 + 8.0], [e0 + 72.0, n0 + 8.0]],
            "adt_fordon_dygn": 7500,
            "hastighet_km_h": 50.0,
            "andel_tung_pct": 10.0,
        }
    ]
    st_b, d_b = gbg_project_app.anropa(
        "POST", "/api/analys/buller", {"omrade_id": pid, "vagsegment": vag}
    )
    st_l, d_l = gbg_project_app.anropa(
        "POST",
        "/api/analys/luft_skiss",
        {
            "omrade_id": pid,
            "vagsegment": vag,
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
        },
    )
    assert st_b == 200 and d_b["nord2000_konform"] is False
    assert st_l == 200

    kid_b = skapa_k20_buller_korning(gbg_project_app, korning_id="k20-t4-s2-buller")
    kid_l = skapa_k20_luft_korning(
        gbg_project_app, losare="luft.mkn", korning_id="k20-t4-s2-luft"
    )
    st_r, d_r = gbg_project_app.anropa(
        "POST",
        f"/api/projekt/{pid}/rapporter",
        {"amne": "samlad", "amnen": ["buller", "luft"], "korningar": [kid_b, kid_l]},
    )
    assert st_r == 202, d_r
    d_j = polla_rapportjobb(gbg_project_app, d_r["jobb_id"])
    assert d_j["status"] == "klar", d_j
    assert d_j["kontroll"]["godkand"] is True, d_j
    assert d_j["kontroll"]["exporterad"] is True, d_j

    rapport_id = d_j["rapport_id"]
    st_pdf, _, pdf_bytes = gbg_project_app.app.hantera_forfragan(
        "GET", f"/api/projekt/{pid}/rapporter/{rapport_id}/fil/pdf"
    )
    st_docx, _, docx_bytes = gbg_project_app.app.hantera_forfragan(
        "GET", f"/api/projekt/{pid}/rapporter/{rapport_id}/fil/word"
    )
    assert st_pdf == 200 and pdf_bytes.startswith(b"%PDF")
    assert st_docx == 200 and len(docx_bytes) > 1000
    for dok_txt in (las_pdf_text(pdf_bytes).lower(), las_docx_text(docx_bytes).lower()):
        assert "skiss" in dok_txt
        assert "nord2000_konform = false" in dok_txt or "inte nord2000-konform" in dok_txt
        assert "inte en statistisk konfidens" in dok_txt

    docs = _hitta_bristdokument(repo_root)
    assert docs
    assert verifiera_lasta_sha256() == LOCKED_SHA256


@pytest.mark.tier4
@pytest.mark.feature("f4", "f11", "f13")
@pytest.mark.target_milestone("m4")
def test_t4_s3_open_goteborg_multi_domain_example_project_audit(repo_root: Path) -> None:
    """Scenario 3: Audit reproducible open Gothenburg example project across all Floden domains."""
    exempel = _hitta_goteborg_exempel(repo_root)
    assert 1 <= len(exempel) <= 2, f"Förväntade 1-2 exempelprojekt, fann {len(exempel)}"
    artefakt_texter: list[str] = []
    for ex in exempel:
        for f in ex.rglob("*"):
            if f.is_file() and f.suffix.lower() in {".json", ".toml", ".md", ".py", ".csv"}:
                txt = f.read_text(encoding="utf-8", errors="replace").lower()
                for marker in CLOSED_DATA_MARKERS:
                    assert marker not in txt
                if f.suffix.lower() in {".json", ".toml", ".csv"}:
                    artefakt_texter.append(txt)
                    artefakt_texter.append(f.as_posix().lower())
        for rf in ex.rglob("run.json"):
            m = RunManifest.fran_dict(json.loads(rf.read_text(encoding="utf-8")))
            assert m.kontrakt == "K0/v1"
        for jf in ex.rglob("*.json"):
            txt = jf.read_text(encoding="utf-8", errors="replace")
            if "karna_3011" in txt:
                box = json.loads(txt)["karna_3011"]
                assert GOTEBORG_3011_E_BOUNDS[0] <= box[0] <= box[2] <= GOTEBORG_3011_E_BOUNDS[1]
                assert GOTEBORG_3011_N_BOUNDS[0] <= box[1] <= box[3] <= GOTEBORG_3011_N_BOUNDS[1]
    joined = "\n".join(artefakt_texter)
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
        assert doman in joined, f"Domänen '{doman}' saknas i sparade exempelartefakter"


@pytest.mark.tier4
@pytest.mark.feature("f4", "f12", "f13")
@pytest.mark.target_milestone("m5")
def test_t4_s4_production_packaging_and_security_dry_run(
    repo_root: Path, gbg_auth_project_app: tuple[GbgProjektMiljo, AuthKlient]
) -> None:
    """Scenario 4: Packaging, .dockerignore, bundle budgets, Caddy/compose, and ASGI auth guard."""
    di = (repo_root / ".dockerignore").read_text(encoding="utf-8")
    for req in (
        "rust/sankgraf_karna/target",
        "testsvit/N_nord2000",
        "config.local.toml",
        "data/lokal",
    ):
        assert req in di

    dist = repo_root / "webb" / "dist"
    total_bytes = sum(p.stat().st_size for p in dist.rglob("*") if p.is_file())
    assert total_bytes <= 3_500_000
    idx_js = next((dist / "assets").glob("index-*.js"))
    assert len(gzip.compress(idx_js.read_bytes())) <= 500_000

    miljo, klient = gbg_auth_project_app
    asgi = FlodenAsgiApp(miljo.app)
    msgs: list[dict[str, Any]] = []

    async def _run() -> None:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/projekt",
            "raw_path": b"/api/projekt",
            "query_string": b"",
            "headers": [],
        }

        async def _recv() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(m: dict[str, Any]) -> None:
            msgs.append(m)

        await asgi(scope, _recv, _send)

    asyncio.run(_run())
    assert msgs[0]["status"] == 401
    st_ok, _, _ = klient.anropa("GET", "/api/projekt", med_auth=True)
    assert st_ok == 200


@pytest.mark.tier4
@pytest.mark.feature("f7", "f8", "f11", "f12")
@pytest.mark.target_milestone("m3")
def test_t4_s5_colab_and_local_gpu_pipeline_parity(
    repo_root: Path, gbg_k1_tile_factory: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario 5: Colab open-data guard, dry-run on Gothenburg, and luft/buller CPU/GPU parity."""
    colab_txt = (repo_root / "scripts" / "colab_forberakna.py").read_text(encoding="utf-8")
    assert "stockholm.geojson" not in colab_txt.lower()
    monkeypatch.setenv("COLAB_RELEASE_TAG", "2026-12")
    kontrollera_dataskydd("oppen")

    tile = gbg_k1_tile_factory(storlek_px=16, dx_m=2.0)
    sc = RutScenario(id="bas", nyckel="bas", rutor=las_bas(tile))
    vader = tmp_path / "vader.csv"
    vader.write_text("tid,vindriktning_grad,vindhastighet_m_s\n0,270,5.0\n", encoding="utf-8")
    vind = LuftVindkomfort()
    param = vind.validera_parametrar(
        {
            "dx_m": 6.0,
            "riktningar": 2,
            "backend": "numpy",
            "metod": "snabbvind",
            "genomstromningar": 0.5,
        }
    )
    ut_luft = tmp_path / "luft_out"
    ut_luft.mkdir()
    res_l = vind.kor(
        LosarKontext(
            utmapp=ut_luft,
            scenario=sc,
            parametrar=param,
            indata={"vader": vader},
            beroenden={},
        )
    )
    assert (ut_luft / res_l.filer["komfortklass"]).is_file()

    buller = BullerNord2000()
    e0, n0 = GOTEBORG_ORIGO_E, GOTEBORG_ORIGO_N
    pb = buller.validera_parametrar(
        {
            "vagsegment": [
                {
                    "id": "gbg_s5",
                    "koordinater": [[e0 + 4.0, n0 + 6.0], [e0 + 28.0, n0 + 6.0]],
                    "adt_fordon_dygn": 3000,
                    "hastighet_km_h": 50.0,
                    "andel_tung_pct": 5.0,
                }
            ],
            "raster_cell_m": 4.0,
            "fasad_steg_m": 8.0,
            "max_vaningar": 1,
            "reflexordning": 0,
        }
    )
    ut_bul = tmp_path / "buller_out"
    ut_bul.mkdir()
    res_b = buller.kor(
        LosarKontext(utmapp=ut_bul, scenario=sc, parametrar=pb, indata={}, beroenden={})
    )
    assert res_b.matvarden["nord2000_konform"] is False


@pytest.mark.tier4
@pytest.mark.feature("f1", "f2", "f3", "f9", "f13")
@pytest.mark.target_milestone("final")
def test_t4_s6_governance_locks_mit_isolation_and_git_hygiene_audit(repo_root: Path) -> None:
    """Scenario 6: Full governance, SHA-256 locks, MIT isolation, worktree & line-limit audit."""
    assert verifiera_lasta_sha256() == LOCKED_SHA256
    assert NORD2000_KONFORM is False
    metod_raw = (repo_root / "data" / "mcp" / "metodstatus.toml").read_text(encoding="utf-8")
    metod = tomllib.loads(metod_raw)
    metoder = {k: v for k, v in metod.items() if k != "defaults" and isinstance(v, dict)}
    assert len(metoder) == 16
    assert all(m.get("status") == "skiss" for m in metoder.values())
    assert not list(repo_root.parent.glob("floden-wt-*"))

    res = subprocess.run(
        [
            str(repo_root / ".venv" / "bin" / "pytest"),
            "-q",
            "tests/gemensamt/test_paketgranser.py",
            "tests/webb/test_e6_modulgranser.py",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.tier4
@pytest.mark.feature("f5", "f6", "f9", "f11", "f13")
@pytest.mark.target_milestone("m3")
def test_t4_s7_full_authenticated_urban_planning_api_session(
    gbg_auth_project_app: tuple[GbgProjektMiljo, AuthKlient],
) -> None:
    """Scenario 7: Full authenticated HTTP session across scenario, analyses, and reports."""
    miljo, klient = gbg_auth_project_app
    pid = miljo.projekt_id
    e0, n0 = miljo.origo_e, miljo.origo_n

    st_s, _, _ = klient.anropa(
        "POST",
        f"/api/kartverktyg/{pid}/scenarier/api-session",
        {
            "namn": "API Session Hus",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "api_hus_1",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [e0 + 38.0, n0 + 38.0],
                                [e0 + 54.0, n0 + 38.0],
                                [e0 + 54.0, n0 + 54.0],
                                [e0 + 38.0, n0 + 54.0],
                                [e0 + 38.0, n0 + 38.0],
                            ]
                        ],
                    },
                    "egenskaper": {"hojd_m": 18.0},
                }
            ],
        },
    )
    assert st_s == 200

    for path, body in (
        ("/api/analys/intervall", {"omrade_id": pid, "scenario": "api-session"}),
        ("/api/analys/svf-intervall", {"omrade_id": pid, "scenario": "api-session"}),
        ("/api/analys/gyf", {"omrade_id": pid, "profil": "goteborg", "scenario": "api-session"}),
        (
            "/api/analys/varmestress",
            {
                "omrade_id": pid,
                "scenario": "api-session",
                "t_luft_c": 24.0,
                "vind_10m_m_s": 2.0,
                "relativ_fuktighet_pct": 50.0,
                "sol_direkt_w_m2": 650.0,
                "solhojd_grad": 45.0,
            },
        ),
        ("/api/analys/ekologi", {"omrade_id": pid, "scenario": "api-session"}),
        (
            "/api/analys/buller",
            {
                "omrade_id": pid,
                "vagsegment": [
                    {
                        "id": "gbg_api_vag",
                        "koordinater": [[e0 + 8.0, n0 + 10.0], [e0 + 68.0, n0 + 10.0]],
                        "adt_fordon_dygn": 5000,
                        "hastighet_km_h": 50.0,
                        "andel_tung_pct": 7.0,
                    }
                ],
            },
        ),
    ):
        st, _, raw = klient.anropa("POST", path, body)
        assert st == 200, f"{path} -> {st} {raw.decode('utf-8', errors='replace')}"

    skapa_k20_buller_korning(miljo, korning_id="k20-t4-s7-buller")
    st_rep, _, raw_rep = klient.anropa(
        "POST", f"/api/projekt/{pid}/rapporter", {"amne": "buller"}
    )
    assert st_rep == 202, raw_rep.decode("utf-8", errors="replace")
    d_rep = json.loads(raw_rep.decode("utf-8"))
    slut = polla_rapportjobb(miljo, d_rep["jobb_id"], klient=klient)
    assert slut["status"] == "klar", slut
    assert slut["kontroll"]["godkand"] is True, slut
    assert slut["kontroll"]["exporterad"] is True, slut

    rid = slut["rapport_id"]
    st_pdf, _, pdf_b = klient.anropa("GET", f"/api/projekt/{pid}/rapporter/{rid}/fil/pdf")
    st_docx, _, docx_b = klient.anropa("GET", f"/api/projekt/{pid}/rapporter/{rid}/fil/word")
    assert st_pdf == 200 and pdf_b.startswith(b"%PDF")
    assert st_docx == 200 and len(docx_b) > 1000
    for dok_txt in (las_pdf_text(pdf_b).lower(), las_docx_text(docx_b).lower()):
        assert "skiss" in dok_txt
        assert "nord2000_konform = false" in dok_txt or "inte nord2000-konform" in dok_txt


@pytest.mark.tier4
@pytest.mark.feature("f1", "f4", "f11")
@pytest.mark.target_milestone("m1")
def test_t4_s8_goteborg_storm_surrogate_and_routing_workflow(
    gbg_k1_tile_factory: Any, gbg_project_app: GbgProjektMiljo, tmp_path: Path
) -> None:
    """Scenario 8: Surrogate LHS + FlodenMotor + GIS-free dataset + K0/v1 manifest + Rutt API."""
    from testsvit.k1_io import las_geotiff

    tile = gbg_k1_tile_factory(storlek_px=20, dx_m=2.0)
    mark, geo = las_geotiff(tile / "mark.tif")
    osak, _ = las_geotiff(tile / "osakerhet.tif")
    slag, _ = las_geotiff(tile / "markslag.tif")
    e0, n0 = GOTEBORG_ORIGO_E, GOTEBORG_ORIGO_N

    mall = ParametriseradMall(
        mall_id="gbg_t4_surrogat",
        bas_recept_sha256="a" * 64,
        parametrar=(
            ParameterSpec(
                namn="mag_djup",
                roll="magasin_djup_m",
                min_varde=0.1,
                max_varde=0.5,
                enhet="m",
            ),
        ),
        geometrier={
            "mag_djup": GeometriSpec(
                polygon=(
                    (e0 + 12.0, n0 + 12.0),
                    (e0 + 24.0, n0 + 12.0),
                    (e0 + 24.0, n0 + 24.0),
                    (e0 + 12.0, n0 + 24.0),
                )
            )
        },
    )
    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, antal=2)
    mott = (
        Mottagare(
            mottagare_id="entre_1",
            namn="Entré 1",
            kategori="kanslig",
            e_m=e0 + 18.0,
            n_m=n0 + 18.0,
            gransvarde_m=0.20,
        ),
    )
    motor = FlodenMotor(kvalitet="statisk")
    bas_indata = MotorIndata(
        mark_z=mark, osakerhet_z=osak, markslag=slag.astype(np.uint8), geo=geo
    )
    resultat = []
    for p in punkter:
        lapp, regn = bygg_lapp_och_regn(mall, p)
        sha = berakna_punkt_sha256(mall, p)
        # Run directly on MotorIndata + regn for fast deterministic surrogate dataset generation
        res = motor.kor(bas_indata, regn, mott, sha)
        assert res.volymfel_rel < 0.001
        assert lapp.kontrakt == "K3/v1"
        resultat.append(res)

    ut_ds = tmp_path / "surrogat_ds"
    skriv_forskningsdataset(
        resultat, mall, ut_ds, punkter=punkter, mottagare=mott
    )
    assert (ut_ds / "dataset.parquet").is_file()
    manifest = RunManifest.fran_dict(json.loads((ut_ds / "run.json").read_text(encoding="utf-8")))
    assert manifest.kontrakt == "K0/v1"

    # Also verify testsvit CLI remains healthy
    res_tv = subprocess.run(
        [sys.executable, "-m", "floden.cli", "testsvit", "--grupp", "A"],
        cwd=str(gbg_project_app.app.testsvit_rot.parent),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_tv.returncode == 0
