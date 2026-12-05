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


MARGINAL = fragor_mod.MINNESMARGINAL_MB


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
    monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "900")
    t = _tjanst(tmp_path)
    try:
        assert t.platser.antal == 2
        assert t._effektiv_jobb_max_ram_mb() == 900.0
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


# ------------------------------------------------------------ för lite minne (granskningen av #268)


def test_for_lite_minne_nekas_med_begriplig_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: dict[str, float | None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Negativ budget gav tidigare gränsen 1,0 MB och "överstiger gränsen 1.0 MB" i
    förhandsgranskningen. Nu nekas tunga jobb med en text om serverns minne, och det loggas vid
    start."""
    server["grans"] = 1100.0
    with caplog.at_level(logging.WARNING, logger="webb.fragor"):
        t = _tjanst(tmp_path)
    try:
        assert any("räcker inte" in r.getMessage() for r in caplog.records)
        with pytest.raises(fragor_mod.FlodenWebbFel) as fel:
            t.forhandsgranska_fraga("vatten_a1_uppfyllnad")
        text = str(fel.value)
        assert "räcker inte" in text
        assert "888 MB av 1100 MB" in text
        assert "1.0 MB" not in text
        with pytest.raises(fragor_mod.FlodenWebbFel) as fel2:
            t.kor_synkront("vatten_a1_uppfyllnad", "for-lite-minne")
        assert "räcker inte" in str(fel2.value)
        mb = t.minnesbudget()
        assert mb["budget_mb"] < 0
        assert any("räcker inte" in v for v in mb["varningar"])
    finally:
        t.stang()


def test_harledd_grans_star_i_forhandsgranskningens_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: dict[str, float | None]
) -> None:
    monkeypatch.setattr(fragor_mod, "MIN_JOBB_RAM_MB", 1.0)
    server["grans"] = 888.0 + MARGINAL + 100.0  # budgeten 100 MB, under jobbets skattning
    t = _tjanst(tmp_path)
    try:
        res = t.forhandsgranska_fraga("vatten_a1_uppfyllnad")
        assert not res.godkand
        ram_hinder = [h for h in res.hinder if "topp-RAM" in h]
        assert ram_hinder and all("härledd ur serverns minnesbudget" in h for h in ram_hinder)
    finally:
        t.stang()


def test_sankta_platser_loggas_vid_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    server: dict[str, float | None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    with caplog.at_level(logging.INFO, logger="webb.fragor"):
        t = _tjanst(tmp_path)
    try:
        assert t.platser.antal == 1
        assert any(
            "platser" in r.getMessage() and "2" in r.getMessage() and "1" in r.getMessage()
            for r in caplog.records
        ), [r.getMessage() for r in caplog.records]
        assert t.minnesbudget()["varningar"] == []  # väntat på CX23, ingen varning i hälsan
    finally:
        t.stang()


def test_minnesvaktens_fel_sager_att_gransen_ar_harledd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: dict[str, float | None]
) -> None:
    def dor(**_kw: object) -> None:
        raise fragor_mod.SubprocMinneFel(
            "Beräkningen krävde mer minne än serverns gräns (1468 MB).",
            ursprunglig_typ="SubprocMinneFel",
        )

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", dor)
    t = _tjanst(tmp_path)
    try:
        with pytest.raises(fragor_mod.FlodenWebbFel) as fel:
            t.kor_synkront("vatten_a1_uppfyllnad", "minnesvakten")
        assert "härledd ur serverns minnesbudget" in str(fel.value)
    finally:
        t.stang()


def test_vilande_barns_minne_raknas_in_i_budgeten(
    tmp_path: Path, server: dict[str, float | None]
) -> None:
    """Ett barn som vilar mellan jobb medan platsen är utlånad behåller sitt minne (uppmätt
    239–364 MB i demokvarterets dagsljus, 318 MB i verklig storlek). Platsen lånas bara ut om
    det ryms, och medan det vilar dras det av budgeten för den som lånar."""
    t = _tjanst(tmp_path)
    try:
        budget = 3072.0 - 888.0 - MARGINAL
        assert t._vilominne_ryms(400.0)
        assert not t._vilominne_ryms(budget - fragor_mod.MIN_JOBB_RAM_MB + 1.0)
        t._vilande_rss_mb["k"] = 400.0
        assert t.minnesbudget()["budget_mb"] == pytest.approx(budget - 400.0)
        assert t._effektiv_jobb_max_ram_mb() == pytest.approx(budget - 400.0)
    finally:
        t.stang()
