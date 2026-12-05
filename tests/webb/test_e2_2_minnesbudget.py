"""Åtgärdsplan 2.2 (K3): en minnesbudget för containern.

Containerns gräns minus huvudprocessens minne och en marginal är det som tunga jobb får dela på.
Räcker budgeten inte för `FLODEN_MAX_SAMTIDIGA_BERAKNINGAR` jobb körs färre (till sist ett i
taget). Utan `FLODEN_JOBB_MAX_RAM_MB` härleds gränsen per jobb ur budgeten vid varje körning; en
uttrycklig gräns gäller fortfarande, men en kombination som inte går ihop ger en varning vid start
och i `/api/halsa`. Förhandsgranskningens baslinje stämmer med barnprocessens minne vid start.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from karna import korplan
from webb import fragor as fragor_mod
from webb.api import FlodenApiApp
from webb.fragor import FragaTjanst

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> dict[str, float | None]:
    """Som servern den 2 december: container 3 072 MB, huvudprocessen 888 MB."""
    varden: dict[str, float | None] = {"grans": 3072.0, "rss": 888.0}
    monkeypatch.setattr(fragor_mod, "cgroup_minne_grans_mb", lambda: varden["grans"])
    monkeypatch.setattr(fragor_mod, "process_rss_mb", lambda *a, **kw: varden["rss"])
    monkeypatch.delenv("FLODEN_JOBB_MAX_RAM_MB", raising=False)
    monkeypatch.delenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", raising=False)
    return varden


def _tjanst(tmp: Path) -> FragaTjanst:
    return FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp / "cache",
        korningsmapp=tmp / "korningar",
        exekutor="process",
    )


MARGINAL = fragor_mod.MINNESMARGINAL_MB + fragor_mod.LATT_RESERV_MB
"""Marginalen och reserven för den lätta platsen (GYF/UTCI, uppmätt) dras båda av budgeten."""


def test_latta_platsens_reserv_dras_av_budgeten(
    tmp_path: Path, server: dict[str, float | None]
) -> None:
    t = _tjanst(tmp_path)
    try:
        mb = t.minnesbudget()
        assert mb["latt_reserv_mb"] == fragor_mod.LATT_RESERV_MB >= 400.0
        assert mb["budget_mb"] == pytest.approx(
            3072.0 - 888.0 - fragor_mod.MINNESMARGINAL_MB - fragor_mod.LATT_RESERV_MB
        )
        assert t._effektiv_jobb_max_ram_mb() == pytest.approx(mb["budget_mb"])
    finally:
        t.stang()


def test_driftens_varden_ger_ett_jobb_i_taget_och_varning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: dict[str, float | None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """2 × 2 200 MB ryms inte i 3 072 − 888 MB: ett jobb i taget, och en varning vid start."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "2200")
    with caplog.at_level(logging.WARNING, logger="webb.fragor"):
        t = _tjanst(tmp_path)
    try:
        assert t.platser.antal == 1
        mb = t.minnesbudget()
        assert mb["platser"] == 1 and mb["platser_begarda"] == 2
        assert mb["budget_mb"] == pytest.approx(3072.0 - 888.0 - MARGINAL)
        assert mb["jobb_max_ram_mb"] == 2200.0 and mb["jobb_max_ram_kalla"] == "miljo"
        text = " ".join(mb["varningar"])
        assert "FLODEN_JOBB_MAX_RAM_MB" in text and "FLODEN_MAX_SAMTIDIGA_BERAKNINGAR" in text
        assert any("FLODEN_JOBB_MAX_RAM_MB" in r.getMessage() for r in caplog.records)
    finally:
        t.stang()


def test_harledd_grans_per_jobb_foljer_huvudprocessen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: dict[str, float | None]
) -> None:
    """Utan uttrycklig gräns: ett jobb i taget, och gränsen räknas om vid varje körning."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    t = _tjanst(tmp_path)
    try:
        assert t.platser.antal == 1
        assert t._effektiv_jobb_max_ram_mb() == pytest.approx(3072.0 - 888.0 - MARGINAL)
        server["rss"] = 1000.0
        assert t._effektiv_jobb_max_ram_mb() == pytest.approx(3072.0 - 1000.0 - MARGINAL)
        mb = t.minnesbudget()
        assert mb["jobb_max_ram_kalla"] == "harledd" and mb["varningar"] == []
    finally:
        t.stang()


def test_uttrycklig_mindre_grans_ger_tva_platser_utan_varning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: dict[str, float | None]
) -> None:
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    # 2 × 700 MB ryms i 3 072 − 888 MB minus marginalen och reserven för GYF/UTCI (1 468 MB).
    monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "700")
    t = _tjanst(tmp_path)
    try:
        assert t.platser.antal == 2
        assert t._effektiv_jobb_max_ram_mb() == 700.0
        assert t.minnesbudget()["varningar"] == []
    finally:
        t.stang()


def test_storre_container_ger_tva_platser_med_harledd_grans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: dict[str, float | None]
) -> None:
    """CX33-liknande: 6 144 MB räcker till två jobb om 2 200 MB."""
    server["grans"] = 6144.0
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    t = _tjanst(tmp_path)
    try:
        assert t.platser.antal == 2
        assert t._effektiv_jobb_max_ram_mb() == pytest.approx((6144.0 - 888.0 - MARGINAL) / 2)
    finally:
        t.stang()


def test_okand_containergrans_lamnar_allt_som_forut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: dict[str, float | None]
) -> None:
    server["grans"] = None
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    t = _tjanst(tmp_path)
    try:
        assert t.platser.antal == 2
        assert t._effektiv_jobb_max_ram_mb() == fragor_mod.STANDARD_JOBB_MAX_RAM_MB
        mb = t.minnesbudget()
        assert mb["budget_mb"] is None and mb["varningar"] == []
    finally:
        t.stang()


def test_halsan_visar_minnesbudget_och_varning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: dict[str, float | None]
) -> None:
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "2200")
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    try:
        _ = app.fragor
        h = app.halsa()
        assert h["minnesbudget"]["platser"] == 1
        assert h["minnesbudget"]["varningar"]
        assert set(h["ko"]) == {"koade", "pagaende", "max_ko"}
    finally:
        app.fragor.stang()


def test_forhandsgranskningens_baslinje_stammer_med_barnprocessen() -> None:
    """`_BAS_RAM_MB` är barnprocessens minne efter importerna (K3: 24 MB mot uppmätt ~240 MB)."""
    kod = (
        "import re, webb.subproc_kor, karna.inbyggda\n"
        "from karna.korplan import planera, kor_utredning\n"
        "from karna.resultatcache import ResultatCache\n"
        "from karna.utredning import las_fraga\n"
        "t = open('/proc/self/status').read()\n"
        "print(int(re.search(r'VmRSS:\\s+(\\d+)', t).group(1)) / 1024)\n"
    )
    if not Path("/proc/self/status").is_file():
        pytest.skip("kräver /proc")
    miljo = {**os.environ, "PYTHONPATH": str(REPO / "src")}
    ut = subprocess.run(
        [sys.executable, "-c", kod], capture_output=True, text=True, env=miljo, check=True
    )
    uppmatt = float(re.findall(r"[0-9.]+", ut.stdout)[-1])
    assert 0.85 * uppmatt <= korplan._BAS_RAM_MB, (korplan._BAS_RAM_MB, uppmatt)
