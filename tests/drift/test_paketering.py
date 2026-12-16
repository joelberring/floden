# SPDX-License-Identifier: GPL-3.0-or-later
"""Paketerings-, dataskydds- och byggkedjetester för `floden.berring.se` (M5):
- `.dockerignore`-täckning och byggkontextsimulering (inga `target/`, stängda data, `.local.toml`)
- `git ls-files`-revision av stängda data och hemliga nycklar/tokens
- `data/kommuner/stockholm.toml`-isolering och skydd mot automatisk aktivering i produktion
- Statisk validering av `Dockerfile`, `deploy/*` och `.github/workflows/avbildning.yml`
- CX23-resursbudget i `docker-compose.prod.yml` samt klientpaketbudget för `webb/dist`
"""

from __future__ import annotations

import gzip
import importlib
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

from geografi.planera import bedom_kommun_dataklass
from kommuner.konfig import las_kommun

REPO = Path(__file__).resolve().parents[2]
DOCKERIGNORE_FIL = REPO / ".dockerignore"
DOCKERFILE_FIL = REPO / "Dockerfile"
COMPOSE_FIL = REPO / "docker-compose.prod.yml"
AVBILDNING_YML = REPO / ".github" / "workflows" / "avbildning.yml"
DEPLOY_MAPP = REPO / "deploy"

_FORBJUDNA_BYGG_PREFIX = (
    "data/lokal",
    "data/intern",
    "data/ledningar",
    "data/cache",
    "data/demo",
    "data/konto",
    "testsvit/N_nord2000",
    ".venv",
    "venv",
    "env",
    "webb/node_modules",
    "webb/dist",
    "runs",
    "tmp",
    "resultat",
)

_FORBJUDNA_BYGG_EXAKTA = frozenset(
    {
        "docs/buller/kontroll/testfall_tabeller.md",
        "config.local.toml",
        ".env",
        "deploy/.env",
        "deploy/config.local.toml",
    }
)

_HEMLIGHETSMONSTER = re.compile(
    "|".join(
        [
            r"fl_mcp_[A-Za-z0-9_-]{20,}",
            r"sk-ant-[A-Za-z0-9_-]{20,}",
            r"AIza[A-Za-z0-9_-]{20,}",
            r"AKIA[0-9A-Z]{16}",
            r"ghp_[A-Za-z0-9]{20,}",
            r"BEGIN (RSA|EC|OPENSSH|PRIVATE) KEY",
        ]
    )
)


def _dockerignore_regler() -> list[tuple[bool, str]]:
    """Läser `.dockerignore` som `(negerad, monster)` enligt `moby/patternmatcher`."""
    regler: list[tuple[bool, str]] = []
    for raw in DOCKERIGNORE_FIL.read_text(encoding="utf-8").splitlines():
        rad = raw.strip()
        if not rad or rad.startswith("#"):
            continue
        negerad = rad.startswith("!")
        if negerad:
            rad = rad[1:].strip()
        rad = rad.lstrip("/")
        if rad.startswith("./"):
            rad = rad[2:]
        rad = rad.rstrip("/")
        if rad:
            regler.append((negerad, rad))
    return regler


def _monster_till_regex(monster: str) -> re.Pattern[str]:
    raa_delar = monster.split("/")
    delar = [
        d
        for idx, d in enumerate(raa_delar)
        if not (d == "**" and idx > 0 and raa_delar[idx - 1] == "**")
    ]
    regex_delar: list[str] = ["^"]
    for idx, del_str in enumerate(delar):
        if del_str == "**":
            if idx == 0 and len(delar) == 1:
                regex_delar.append(".*")
            elif idx == 0:
                regex_delar.append("(?:.+/)?")
            elif idx == len(delar) - 1:
                regex_delar.append("(?:/.*)?")
            else:
                regex_delar.append("/(?:.+/)?")
            continue
        seg = ""
        for tkn in del_str:
            if tkn == "*":
                seg += "[^/]*"
            elif tkn == "?":
                seg += "[^/]"
            else:
                seg += re.escape(tkn)
        regex_delar.append(seg)
        if idx < len(delar) - 1 and delar[idx + 1] != "**":
            regex_delar.append("/")
    regex_delar.append("(?:/.*)?$")
    return re.compile("".join(regex_delar))


def _ar_ignorerad(rel_posix: str, regler: list[tuple[bool, str]]) -> bool:
    """Utvärderar om `rel_posix` ignoreras av `.dockerignore`-reglerna."""
    rel = rel_posix.removeprefix("./").lstrip("/")
    ignorerad = False
    for negerad, monster in regler:
        if _monster_till_regex(monster).match(rel):
            ignorerad = not negerad
    return ignorerad


def _lasa_yaml(sokvag: Path) -> dict[Any, Any]:
    """Tolkar YAML-fil med PyYAML eller Ruby Psych som reserv."""
    text = sokvag.read_text(encoding="utf-8")
    assert "\t" not in text, f"YAML får inte innehålla tabbtecken: {sokvag}"
    try:
        yaml = importlib.import_module("yaml")
        data = yaml.safe_load(text)
        assert isinstance(data, dict)
        return data
    except ModuleNotFoundError:
        pass

    ruby = shutil.which("ruby")
    assert ruby is not None, "Varken PyYAML eller ruby finns tillgängligt för YAML-tolkning."
    proc = subprocess.run(
        [
            ruby,
            "-ryaml",
            "-rjson",
            "-e",
            "puts JSON.generate(YAML.safe_load(File.read(ARGV[0]), aliases: true))",
            str(sokvag),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Ogiltig YAML i {sokvag}: {proc.stderr}"
    parsed = json.loads(proc.stdout)
    assert isinstance(parsed, dict)
    return parsed


def _ar_forbjuden_byggkontext_sokvag(rel_posix: str) -> bool:
    if rel_posix in _FORBJUDNA_BYGG_EXAKTA:
        return True
    if any(
        rel_posix == pref or rel_posix.startswith(f"{pref}/")
        for pref in _FORBJUDNA_BYGG_PREFIX
    ):
        return True
    if re.match(r"^(rust|tools)/[^/]+/target(?:/|$)", rel_posix):
        return True
    if ".egg-info" in rel_posix.split("/"):
        return True
    if rel_posix.endswith(".local.toml") and not rel_posix.endswith(".example"):
        return True
    return (
        (rel_posix == ".env" or rel_posix.endswith("/.env"))
        and not rel_posix.endswith(".example")
    )


def test_dockerignore_exkluderar_target_stangda_data_och_lokala_filer() -> None:
    """`.dockerignore` blockerar Rust-target, stängda data, lokala konfigs och testfacit."""
    regler = _dockerignore_regler()

    ska_ignoreras = (
        "rust/sankgraf_karna/target/release/sankgraf_karna",
        "rust/tvad_karna/target/debug/tvad_karna",
        "rust/buller_karna/target/release/buller_karna",
        "tools/lasclip/target/release/lasclip",
        "rust/ny_karna/target/x",
        "data/lokal/stockholm/baskarta.zip",
        "data/intern/secret.gpkg",
        "data/ledningar/pipes.dwg",
        "data/cache/karna/x.npz",
        "data/demo/varld/demo.json",
        "data/konto/konto.sqlite",
        "config.local.toml",
        "foo.local.toml",
        "deploy/config.local.toml",
        "sub/extra.local.toml",
        ".env",
        "deploy/.env",
        "sub/.env",
        "testsvit/N_nord2000/fall.xlsx",
        "docs/buller/kontroll/testfall_tabeller.md",
        "src/floden.egg-info/PKG-INFO",
        ".venv/bin/python",
        "webb/node_modules/x",
        "webb/dist/index.html",
    )
    for sokvag in ska_ignoreras:
        assert _ar_ignorerad(sokvag, regler), f"Borde ignoreras av .dockerignore: {sokvag}"

    ska_behallas = (
        "pyproject.toml",
        "config.toml",
        "Dockerfile",
        "deploy/start.sh",
        "deploy/Caddyfile",
        "deploy/prod.env.example",
        "deploy/config.local.toml.example",
        "data/kommuner/goteborg.toml",
        "docs/utredningar-stockholm/fragor.json",
        "src/floden/cli.py",
    )
    for sokvag in ska_behallas:
        assert not _ar_ignorerad(sokvag, regler), f"Får INTE ignoreras av .dockerignore: {sokvag}"


def test_monster_till_regex_hanterar_dubbelstjarna_pa_noll_eller_flera_nivaer() -> None:
    """Gap 6: `a/**/b` matchar både `a/b` och djupare kataloger enligt `moby/patternmatcher`."""
    pat_mitt = _monster_till_regex("a/**/b")
    for ska_matcha in ("a/b", "a/x/b", "a/x/y/b", "a/b/c", "a/x/b/c"):
        assert pat_mitt.match(ska_matcha), f"Borde matcha 'a/**/b': {ska_matcha}"
    for ska_inte in ("ab", "a/xb", "ax/b"):
        assert not pat_mitt.match(ska_inte), f"Får inte matcha 'a/**/b': {ska_inte}"

    pat_led = _monster_till_regex("**/b")
    for ska_matcha in ("b", "x/b", "x/y/b", "b/c"):
        assert pat_led.match(ska_matcha), ska_matcha
    assert not pat_led.match("xb")

    pat_slut = _monster_till_regex("a/**")
    for ska_matcha in ("a", "a/b", "a/b/c"):
        assert pat_slut.match(ska_matcha), ska_matcha
    assert not pat_slut.match("ab")

    pat_flera = _monster_till_regex("a/**/b/**/c")
    for ska_matcha in ("a/b/c", "a/x/b/c", "a/b/y/c", "a/x/b/y/c"):
        assert pat_flera.match(ska_matcha), ska_matcha
    assert not pat_flera.match("a/bc")


def test_dockerignore_simulering_slapper_inga_forbjudna_filer_och_bevarar_kallkod() -> None:
    """Simulering mot arbetskatalogen släpper inga förbjudna filer och behåller all runtimekod."""
    regler = _dockerignore_regler()
    inkluderade: list[str] = []

    for rot, mappar, filer in os.walk(REPO):
        rel_rot = "" if Path(rot) == REPO else Path(rot).relative_to(REPO).as_posix()
        behall_mappar: list[str] = []
        for mapp in sorted(mappar):
            rel_mapp = f"{rel_rot}/{mapp}" if rel_rot else mapp
            if not _ar_ignorerad(rel_mapp, regler):
                behall_mappar.append(mapp)
        mappar[:] = behall_mappar
        for fil in sorted(filer):
            rel_fil = f"{rel_rot}/{fil}" if rel_rot else fil
            if not _ar_ignorerad(rel_fil, regler):
                inkluderade.append(rel_fil)

    forbjudna_i_kontext = [p for p in inkluderade if _ar_forbjuden_byggkontext_sokvag(p)]
    assert not forbjudna_i_kontext, (
        f"Förbjudna filer läcker in i Docker-byggkontexten: {forbjudna_i_kontext[:20]}"
    )

    if (REPO / ".git").exists():
        sparade = subprocess.check_output(
            ["git", "ls-files"], cwd=REPO, text=True
        ).splitlines()
        tappade = [
            p
            for p in sparade
            if _ar_ignorerad(p, regler) and not p.startswith(".github/")
        ]
        assert not tappade, f"Spårade filer exkluderas oavsiktligt av .dockerignore: {tappade[:20]}"


def test_git_saknar_stangda_data_och_hemligheter() -> None:
    """`git ls-files` saknar stängda data, lokala filer, target-kataloger och riktiga nycklar."""
    if not (REPO / ".git").exists():
        pytest.skip(".git saknas")

    sparade = subprocess.check_output(["git", "ls-files"], cwd=REPO, text=True).splitlines()
    forbjudna_sparade = [p for p in sparade if _ar_forbjuden_byggkontext_sokvag(p)]
    assert not forbjudna_sparade, f"Förbjudna spårade filer i git: {forbjudna_sparade[:20]}"

    granskas = [
        p
        for p in sparade
        if p.startswith(("src/", "data/", "deploy/", "scripts/"))
    ]
    traffar: list[tuple[str, str]] = []
    for rel in granskas:
        fil = REPO / rel
        if not fil.is_file():
            continue
        try:
            text = fil.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for match in _HEMLIGHETSMONSTER.finditer(text):
            traffar.append((rel, match.group(0)))
    assert not traffar, f"Möjliga riktiga hemligheter/nycklar i spårade filer: {traffar}"


def test_stockholm_toml_saknar_stangda_sokvagar_och_aktiveras_aldrig_automatiskt() -> None:
    """`stockholm.toml` är låst som `lokal_fil`/`intern` utan stängda sökvägar eller autostart."""
    sthlm_fil = REPO / "data" / "kommuner" / "stockholm.toml"
    raa_text = sthlm_fil.read_text(encoding="utf-8")
    kfg = las_kommun("stockholm", rot=REPO)

    assert kfg.byggnader.kalla == "lokal_fil"
    assert kfg.byggnader.licens == "intern"
    assert kfg.baskarta.licens == "intern"
    assert kfg.hojd.reserv_lantmateriet is False
    assert kfg.filpaket is None
    assert bedom_kommun_dataklass(kfg)[:3] == ("stangd", True, True)

    assert "/Users/" not in raa_text
    assert "C:\\" not in raa_text
    assert not re.search(r"[^\s<>]+\.(dwg|gpkg|zip)\b", raa_text, flags=re.IGNORECASE)
    assert not _HEMLIGHETSMONSTER.search(raa_text)

    for sokvag in (
        DEPLOY_MAPP / "start.sh",
        REPO / "config.toml",
        DEPLOY_MAPP / "config.local.toml.example",
    ):
        text = sokvag.read_text(encoding="utf-8")
        assert "stockholm-test" not in text
        assert 'las_kommun("stockholm")' not in text
        assert "las_kommun('stockholm')" not in text

    for pyfil in (REPO / "src" / "demovarld").glob("*.py"):
        text = pyfil.read_text(encoding="utf-8")
        assert "stockholm-test" not in text
        assert 'las_kommun("stockholm")' not in text
        assert "las_kommun('stockholm')" not in text


def test_dockerfile_och_start_sh_kontrakt() -> None:
    """`Dockerfile` och `deploy/start.sh` uppfyller fyrstegsbygge, binär- och inloggningskrav."""
    dockerfile = DOCKERFILE_FIL.read_text(encoding="utf-8")
    for krav in (
        "AS webb",
        "AS rust",
        "AS libredwg",
        "FROM python:3.12-slim-bookworm",
        "LIBREDWG_SHA256=",
        'pip install -e ".[konto,mcp,rapport,rhino,s3,server]"',
        "FLODEN_LASCLIP=/usr/local/bin/lasclip",
        "FLODEN_TVAD_KARNA=/usr/local/bin/tvad_karna",
        "FLODEN_SANKGRAF_KARNA=/usr/local/bin/sankgraf_karna",
        "FLODEN_BULLER_KARNA=/usr/local/bin/buller_karna",
        "FLODEN_DWGREAD=/usr/local/bin/dwgread",
        "dwgread --version",
        "sankgraf_karna --version",
        "buller_karna --version",
        "test -x /usr/local/bin/lasclip",
        "test -x /usr/local/bin/tvad_karna",
        "from webb.asgi import skapa_asgi_app; assert callable(skapa_asgi_app)",
        "USER floden",
        "EXPOSE 8765",
        "HEALTHCHECK ",
        "http://127.0.0.1:8765/api/halsa",
        'ENTRYPOINT ["/app/deploy/start.sh"]',
        "FLODEN_COMMIT",
    ):
        assert krav in dockerfile, f"Saknas i Dockerfile: {krav}"

    start_sh = DEPLOY_MAPP / "start.sh"
    bash_proc = subprocess.run(
        ["bash", "-n", str(start_sh)], capture_output=True, text=True, check=False
    )
    assert bash_proc.returncode == 0, f"bash -n misslyckades för start.sh: {bash_proc.stderr}"

    start_text = start_sh.read_text(encoding="utf-8")
    assert '"$inloggning" != "pa"' in start_text
    assert '${FLODEN_TILLAT_UTAN_INLOGGNING:-0}' in start_text
    assert "exit 1" in start_text
    assert (
        'exec floden webb --ingen-bygg --server "${FLODEN_SERVER:-asgi}" '
        '--host 0.0.0.0 --port 8765'
    ) in start_text


def test_caddyfile_och_exempelmallar_och_systemd() -> None:
    """`deploy/Caddyfile`, exempelmallar (inkl. `nbg1`) och systemd-enheter håller rätt kontrakt."""
    caddy = (DEPLOY_MAPP / "Caddyfile").read_text(encoding="utf-8")
    for krav in (
        "{$FLODEN_DOMAIN}",
        "Strict-Transport-Security",
        'X-Robots-Tag "noindex, nofollow"',
        "max_size 25MB",
        "@mcp path /mcp /mcp/*",
        "flush_interval -1",
        "reverse_proxy floden:8765",
        "tile.openstreetmap.org",
    ):
        assert krav in caddy, f"Saknas i deploy/Caddyfile: {krav}"

    lokal_exempel = DEPLOY_MAPP / "config.local.toml.example"
    lokal_raw = lokal_exempel.read_text(encoding="utf-8")
    konf = tomllib.loads(lokal_raw)
    assert konf["konto"]["inloggning"] == "pa"
    assert konf["konto"]["offentlig_url"] == "https://floden.berring.se"
    assert konf["konto"]["cookie_secure"] is True
    assert "/api/halsa" in konf["konto"]["oppna_sokvagar"]
    assert "https://nbg1.your-objectstorage.com" in lokal_raw
    assert 'bucket = "floden"' in lokal_raw
    assert 'region = "nbg1"' in lokal_raw
    assert "fsn1" not in lokal_raw
    assert "floden-oppen-eu" not in lokal_raw

    prod_env = (DEPLOY_MAPP / "prod.env.example").read_text(encoding="utf-8")
    for rad in (
        "FLODEN_DOMAIN=floden.berring.se",
        "FLODEN_TAG=main",
        "FLODEN_TILLAT_UTAN_INLOGGNING=0",
        "FLODEN_SERVER=asgi",
        "https://nbg1.your-objectstorage.com",
        "FLODEN_S3_BUCKET=floden",
        "FLODEN_S3_REGION=nbg1",
    ):
        assert rad in prod_env, f"Saknas i deploy/prod.env.example: {rad}"
    assert "fsn1" not in prod_env
    assert "floden-oppen-eu" not in prod_env

    for enhet_namn in (
        "floden-cache-stada.service",
        "floden-cache-stada.timer",
        "floden-konto-backup.service",
        "floden-konto-backup.timer",
    ):
        fil = DEPLOY_MAPP / enhet_namn
        text = fil.read_text(encoding="utf-8")
        assert "[Unit]" in text
        assert not _HEMLIGHETSMONSTER.search(text)
        if enhet_namn.endswith(".service"):
            assert "[Service]" in text
            assert "WorkingDirectory=/srv/floden" in text
            assert "docker compose -f docker-compose.prod.yml exec -T floden" in text
        else:
            assert "[Timer]" in text
            assert "[Install]" in text

    stada_service = (DEPLOY_MAPP / "floden-cache-stada.service").read_text(encoding="utf-8")
    assert "floden lagring stada --alla" in stada_service


def test_avbildning_workflow_kontrakt() -> None:
    """`.github/workflows/avbildning.yml` bygger för `linux/amd64` och kör komplett röktest."""
    wf_text = AVBILDNING_YML.read_text(encoding="utf-8")
    wf = _lasa_yaml(AVBILDNING_YML)
    jobs = wf["jobs"]
    assert "build" in jobs and "publish" in jobs

    for jobb_namn in ("build", "publish"):
        steps = jobs[jobb_namn]["steps"]
        build_steps = [
            s
            for s in steps
            if isinstance(s, dict) and str(s.get("uses", "")).startswith("docker/build-push-action")
        ]
        assert build_steps, f"Saknar docker/build-push-action i jobbet {jobb_namn}"
        assert build_steps[0]["with"]["platforms"] == "linux/amd64"

    for krav in (
        "if docker run --rm floden:prov; then",
        "http://127.0.0.1:8765/api/halsa",
        "'status'",
        "'ok'",
        "floden --help",
        "tvad_karna",
        "sankgraf_karna --version",
        "buller_karna --version",
        "dwgread --version",
        "test -x /usr/local/bin/lasclip",
    ):
        assert krav in wf_text, f"Saknas i avbildning.yml röktest: {krav}"


def test_cx23_resursbudget_i_compose_och_prod_env() -> None:
    """`docker-compose.prod.yml` följer CX23-resursgränserna i `docs/VALIDERING.md`."""
    compose = _lasa_yaml(COMPOSE_FIL)
    floden = compose["services"]["floden"]
    env = floden["environment"]

    assert floden["mem_limit"] == "${FLODEN_MEM_LIMIT:-3g}"
    assert env["FLODEN_MAX_SAMTIDIGA_BERAKNINGAR"] == "${FLODEN_MAX_SAMTIDIGA_BERAKNINGAR:-2}"
    # Tom: gränsen per jobb härleds ur minnesbudgeten (åtgärdsplan 2.2).
    assert env["FLODEN_JOBB_MAX_RAM_MB"] == "${FLODEN_JOBB_MAX_RAM_MB:-}"
    assert env["FLODEN_JOBB_MAX_TID_S"] == "${FLODEN_JOBB_MAX_TID_S:-300}"
    assert env["FLODEN_MIN_LEDIG_DISK_MB"] == "${FLODEN_MIN_LEDIG_DISK_MB:-500}"
    assert env["FLODEN_TILLAT_UTAN_INLOGGNING"] == "${FLODEN_TILLAT_UTAN_INLOGGNING:-0}"
    for blas_var in (
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        assert env[blas_var] == f"${{{blas_var}:-1}}"


def test_cx23_webb_dist_paketbudget() -> None:
    """Byggd `webb/dist` ryms inom CX23-paketbudgeten i `docs/VALIDERING.md`."""
    dist_mapp = REPO / "webb" / "dist"
    if not (dist_mapp / "index.html").is_file():
        pytest.skip("webb/dist ej byggd")

    totalt_bytes = sum(p.stat().st_size for p in dist_mapp.rglob("*") if p.is_file())
    assert totalt_bytes <= int(3.5 * 1024 * 1024), (
        f"webb/dist totalstorlek {totalt_bytes} B > 3.5 MiB"
    )

    assets = dist_mapp / "assets"
    index_js = list(assets.glob("index-*.js"))
    assert len(index_js) == 1, f"Förväntade exakt 1 index-*.js, fann {index_js}"
    index_raw = index_js[0].read_bytes()
    index_gz = gzip.compress(index_raw)
    assert len(index_raw) <= int(1.7 * 1024 * 1024), (
        f"index-*.js råstorlek {len(index_raw)} B > 1.7 MiB"
    )
    assert len(index_gz) <= 500 * 1024, f"index-*.js gzip {len(index_gz)} B > 500 KiB"

    vy3d_js = list(assets.glob("vy3d-*.js"))
    assert len(vy3d_js) == 1, f"Förväntade exakt 1 vy3d-*.js, fann {vy3d_js}"
    vy3d_raw = vy3d_js[0].read_bytes()
    vy3d_gz = gzip.compress(vy3d_raw)
    assert len(vy3d_raw) <= 650 * 1024, f"vy3d-*.js råstorlek {len(vy3d_raw)} B > 650 KiB"
    assert len(vy3d_gz) <= 180 * 1024, f"vy3d-*.js gzip {len(vy3d_gz)} B > 180 KiB"

    index_css = list(assets.glob("index-*.css"))
    assert len(index_css) == 1, f"Förväntade exakt 1 index-*.css, fann {index_css}"
    css_raw = index_css[0].read_bytes()
    assert len(css_raw) <= 220 * 1024, f"index-*.css råstorlek {len(css_raw)} B > 220 KiB"
