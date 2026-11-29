# ruff: noqa: E501
"""Tester för Etapp 5 (A11 + A16 + DRIFT.md):
- YAML- och strukturvalidering av `docker-compose.prod.yml` (`floden-arbetare`, opt-in profil,
  CX23-minnesbudget, inga läckta hemligheter till arbetaren).
- `docs/DRIFT.md`: `nbg1` (inte `hel1`), `floden-arbetare`, agent-token `omfang`,
  `verifiera-backup --s3` och `< 8 GB` diskvarning.
- `utv_drift_halsa`: PII- och K38-fri `disk_fordelning_mb` samt automatisk varning i `varningar`
  när `disk_ledig_gb < FLODEN_DISK_VARNING_GB` (standard `8,0 GB`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient
from tests.demovarld.test_demo import (
    Demo,
    _registrera_demo_mall,  # noqa: F401
    demo,  # noqa: F401
    demo_mall,  # noqa: F401
)
from tests.floden_mcp.test_mcp_http import _initiera, anropa_verktyg
from tests.floden_mcp.test_mcp_utvecklingslage import (
    UtvStack,
    _skapa_superadmin,
    _skriv_geografi_manifest,
)
from tests.konto.conftest import (
    Miljo,
    idp,  # noqa: F401
    klocka,  # noqa: F401
    miljo,  # noqa: F401
)

from floden_mcp.utveckling import (
    DISK_VARNING_GB_ENV,
    STANDARD_DISK_VARNING_GB,
    berakna_disk_fordelning_mb,
)

REPO = Path(__file__).resolve().parents[2]
COMPOSE_FIL = REPO / "docker-compose.prod.yml"
DRIFT_DOC = REPO / "docs" / "DRIFT.md"


def _lasa_compose_som_dict() -> dict[str, Any]:
    """Tolkar `docker-compose.prod.yml` med PyYAML, Ruby Psych eller strikt strukturparser."""
    text = COMPOSE_FIL.read_text(encoding="utf-8")
    assert "\t" not in text, "YAML får inte innehålla tabbtecken."

    try:
        import yaml  # type: ignore[import-not-found]

        data = yaml.safe_load(text)
        assert isinstance(data, dict)
        return data
    except ModuleNotFoundError:
        pass

    ruby = shutil.which("ruby")
    if ruby is not None:
        proc = subprocess.run(
            [
                ruby,
                "-ryaml",
                "-rjson",
                "-e",
                "puts JSON.generate(YAML.safe_load(File.read(ARGV[0]), aliases: true))",
                str(COMPOSE_FIL),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Ogiltig YAML enligt Ruby Psych: {proc.stderr}"
        parsed = json.loads(proc.stdout)
        assert isinstance(parsed, dict)
        return parsed

    # Reserv utan både PyYAML och Ruby (t.ex. minimal CI-container): kontrollera med `docker compose config`.
    docker = shutil.which("docker")
    assert docker is not None, "Varken PyYAML, ruby eller docker hittades för YAML-validering."
    env = {**os.environ, "FLODEN_DOMAIN": "floden.test"}
    proc_dc = subprocess.run(
        [docker, "compose", "-f", str(COMPOSE_FIL), "--profile", "arbetare", "config", "--format", "json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_dc.returncode == 0, f"Ogiltig Compose YAML: {proc_dc.stderr}"
    parsed_dc = json.loads(proc_dc.stdout)
    assert isinstance(parsed_dc, dict)
    return parsed_dc


def test_docker_compose_prod_har_giltig_yaml_och_opt_in_floden_arbetare() -> None:
    """Verifierar giltig YAML, `floden-arbetare` med CX23-budget, opt-in-profil och minsta privilegium."""
    compose_text = COMPOSE_FIL.read_text(encoding="utf-8")
    data = _lasa_compose_som_dict()

    services = data["services"]
    assert {"floden", "floden-arbetare", "caddy"} <= set(services)

    arbetare = services["floden-arbetare"]
    # Opt-in via profil så befintlig CX23 (3g) inte OOM:ar vid omedelbar `docker compose up`.
    assert arbetare.get("profiles") == ["arbetare"]
    assert "ghcr.io/joelberring/floden" in str(arbetare.get("image", ""))
    assert arbetare.get("entrypoint") == []
    assert arbetare.get("healthcheck", {}).get("disable") is True

    cmd = arbetare.get("command")
    assert isinstance(cmd, list) and cmd[:3] == ["floden", "drift", "arbetare"]
    assert "--lagring" in cmd and "--enhet" in cmd
    assert "FLODEN_ARBETARE_LAGRING:-s3" in compose_text
    assert "FLODEN_ARBETARE_ENHET:-auto" in compose_text
    assert "mem_limit: ${FLODEN_ARBETARE_MEM_LIMIT:-1536m}" in compose_text
    assert 'cpus: "${FLODEN_ARBETARE_CPUS:-1.0}"' in compose_text
    assert "FLODEN_DISK_VARNING_GB: ${FLODEN_DISK_VARNING_GB:-8.0}" in compose_text

    # Tydlig dokumentation av CX23-minnesbudgeten (2g + 1,5g + 192m <= 4 GB).
    assert "2g" in compose_text and "1536m" in compose_text and "192m" in compose_text
    assert 2048 + 1536 + 192 <= 4096

    # Minsta privilegium: arbetaren får INTE kontodatabasen, nyckelhemligheten eller OAuth-hemligheter.
    arb_env = arbetare.get("environment", {})
    arb_env_nycklar = set(arb_env) if isinstance(arb_env, dict) else set()
    for kanslig in (
        "FLODEN_NYCKELHEMLIGHET",
        "FLODEN_KONTO_GOOGLE_KLIENT_HEMLIGHET",
        "FLODEN_MCP_UTVECKLINGSLAGE",
    ):
        assert kanslig not in arb_env_nycklar
    arb_vol = json.dumps(arbetare.get("volumes", []))
    assert "data/konto" not in arb_vol

    # Om `docker compose` finns i miljön verifieras även faktisk Compose-tolkning (utan/med profil).
    docker = shutil.which("docker")
    if docker is not None:
        env = {**os.environ, "FLODEN_DOMAIN": "floden.test"}
        p_def = subprocess.run(
            [docker, "compose", "-f", str(COMPOSE_FIL), "config", "--services"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if p_def.returncode == 0:
            default_svcs = set(p_def.stdout.splitlines())
            assert "floden" in default_svcs and "caddy" in default_svcs
            assert "floden-arbetare" not in default_svcs
            p_prof = subprocess.run(
                [docker, "compose", "-f", str(COMPOSE_FIL), "--profile", "arbetare", "config", "--services"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            assert p_prof.returncode == 0
            assert "floden-arbetare" in set(p_prof.stdout.splitlines())


def test_drift_md_dokumenterar_nbg1_arbetare_omfang_backup_och_diskvarning() -> None:
    """`docs/DRIFT.md` anger `nbg1`, dokumenterar `floden-arbetare`, `omfang`, `verifiera-backup --s3` och `< 8,0 GB`."""
    drift = DRIFT_DOC.read_text(encoding="utf-8")
    for nyckel in (
        "nbg1",
        "https://nbg1.your-objectstorage.com",
        "floden-arbetare",
        "--profile arbetare",
        "FLODEN_ARBETARE_MEM_LIMIT",
        "floden konto mcp-token skapa",
        "--omfang utredare",
        "--omfang lasare",
        "trippellås",
        "floden konto verifiera-backup --s3",
        "disk_fordelning_mb",
        "FLODEN_DISK_VARNING_GB",
        "8,0 GB",
    ):
        assert nyckel in drift, f"Saknas i docs/DRIFT.md: {nyckel}"
    assert "https://hel1.your-objectstorage.com" not in drift


def test_berakna_disk_fordelning_mb_raknar_ratt_och_ar_pii_och_k38_fri(tmp_path: Path) -> None:
    """`berakna_disk_fordelning_mb` summerar varje katalog i MB utan dubbelräkning och räknar geografiversioner."""
    lokal = tmp_path / "lokal"
    cache = tmp_path / "cache"
    konto = tmp_path / "konto"
    demo_mapp = tmp_path / "demo"
    geo = lokal / "geo"
    for p in (lokal, cache, konto, demo_mapp, geo):
        p.mkdir(parents=True, exist_ok=True)

    (lokal / "fil.bin").write_bytes(b"a" * (2 * 1024 * 1024))  # 2 MiB
    (cache / "c.bin").write_bytes(b"b" * (1 * 1024 * 1024))  # 1 MiB
    (konto / "konto.sqlite").write_bytes(b"c" * (512 * 1024))  # 0.5 MiB
    (demo_mapp / "d.bin").write_bytes(b"d" * (256 * 1024))  # 0.25 MiB

    # Tre geografiversioner (två öppna, en stängd) + en teknisk _lager-mapp (ska inte räknas).
    _skriv_geografi_manifest(geo, "goteborg-test", "v1", kommun="goteborg", oppen=True, byggnadskalla="filpaket")
    _skriv_geografi_manifest(geo, "goteborg-test", "v2", kommun="goteborg", oppen=True, byggnadskalla="filpaket")
    _skriv_geografi_manifest(geo, "stockholm-test", "v1", kommun="stockholm", oppen=False, byggnadskalla="lokal_fil")
    (geo / "_lager" / "abc").mkdir(parents=True)
    (geo / "_lager" / "abc" / "manifest.json").write_text("{}", encoding="utf-8")

    res = berakna_disk_fordelning_mb(
        lokal_mapp=lokal,
        cache_mapp=cache,
        konto_mapp=konto,
        demo_mapp=demo_mapp,
        geomapp=geo,
    )
    assert set(res) == {"lokal_mb", "cache_mb", "konto_mb", "demo_mb", "geografi_versioner"}
    assert res["lokal_mb"] >= 2.0
    assert res["cache_mb"] == pytest.approx(1.0, abs=0.01)
    assert res["konto_mb"] == pytest.approx(0.5, abs=0.01)
    assert res["demo_mb"] == pytest.approx(0.25, abs=0.01)
    assert res["geografi_versioner"] == 3
    assert "stockholm" not in json.dumps(res).lower()
    assert str(tmp_path) not in json.dumps(res)


def test_utv_drift_halsa_exponerar_diskfordelning_och_larmar_under_8gb(
    demo: Demo,  # noqa: F811
    miljo: Miljo,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`utv_drift_halsa` returnerar `disk_fordelning_mb` och lägger automatisk varning i `varningar`
    när `disk_ledig_gb < FLODEN_DISK_VARNING_GB` (standard `8,0 GB`)."""
    _, tok_sup = _skapa_superadmin(miljo, omfang="superadmin")

    # 1. Under standardgränsen 8,0 GB (t.ex. 6,25 GB) -> tydlig diskvarning!
    stack_lag = UtvStack(demo, miljo, tmp_path / "lag", env={"FLODEN_MCP_UTVECKLINGSLAGE": "1"})
    _skriv_geografi_manifest(
        stack_lag.mcp.app.projekt_skapa.geomapp,
        "goteborg-test",
        "v1",
        kommun="goteborg",
        oppen=True,
        byggnadskalla="filpaket",
    )
    _skriv_geografi_manifest(
        stack_lag.mcp.app.projekt_skapa.geomapp,
        "stockholm-hemlig",
        "v1",
        kommun="stockholm",
        oppen=False,
        byggnadskalla="lokal_fil",
    )
    (stack_lag.mcp.app.fragor.cachemapp / "cache_data.bin").write_bytes(b"x" * (512 * 1024))

    orig_halsa = stack_lag.mcp.app.halsa
    disk_gb: dict[str, float] = {"ledig": 6.25}

    def _halsa_med_styrd_disk() -> dict[str, Any]:
        d = dict(orig_halsa())
        d["disk_ledig_gb"] = disk_gb["ledig"]
        return d

    monkeypatch.setattr(stack_lag.mcp.app, "halsa", _halsa_med_styrd_disk)

    with TestClient(stack_lag.skydd, base_url="http://floden.test") as klient:
        sess = _initiera(klient, {"Authorization": f"Bearer {tok_sup}"})
        fel, text, svar = anropa_verktyg(klient, sess, "utv_drift_halsa", {})
        assert not fel, text
        assert svar["disk_varning_gb"] == STANDARD_DISK_VARNING_GB
        ford = svar["disk_fordelning_mb"]
        assert set(ford) == {"lokal_mb", "cache_mb", "konto_mb", "demo_mb", "geografi_versioner"}
        assert ford["cache_mb"] >= 0.5
        assert ford["konto_mb"] > 0.0
        assert ford["geografi_versioner"] == 2
        assert any("6.25 GB" in v and "8.0 GB" in v for v in svar["varningar"]), svar["varningar"]
        # 0 PII och 0 K38-namn i hälsosvaret!
        svar_json = json.dumps(svar, ensure_ascii=False).lower()
        assert "stockholm-hemlig" not in svar_json
        assert "super@example.test" not in svar_json

        # 2. Över standardgränsen (12,50 GB) -> ingen diskvarning!
        disk_gb["ledig"] = 12.50
        fel2, text2, svar2 = anropa_verktyg(klient, sess, "utv_drift_halsa", {})
        assert not fel2, text2
        assert not any("diskutrymme" in v.lower() for v in svar2["varningar"]), svar2["varningar"]

    # 3. Anpassad gräns `FLODEN_DISK_VARNING_GB=15.0` -> 12,50 GB triggar varning!
    stack_custom = UtvStack(
        demo,
        miljo,
        tmp_path / "custom",
        env={"FLODEN_MCP_UTVECKLINGSLAGE": "1", DISK_VARNING_GB_ENV: "15.0"},
    )
    orig_halsa_c = stack_custom.mcp.app.halsa

    def _halsa_12_5() -> dict[str, Any]:
        d = dict(orig_halsa_c())
        d["disk_ledig_gb"] = 12.50
        return d

    monkeypatch.setattr(stack_custom.mcp.app, "halsa", _halsa_12_5)
    with TestClient(stack_custom.skydd, base_url="http://floden.test") as klient:
        sess = _initiera(klient, {"Authorization": f"Bearer {tok_sup}"})
        fel3, text3, svar3 = anropa_verktyg(klient, sess, "utv_drift_halsa", {})
        assert not fel3, text3
        assert svar3["disk_varning_gb"] == 15.0
        assert any("12.50 GB" in v and "15.0 GB" in v for v in svar3["varningar"]), svar3["varningar"]
