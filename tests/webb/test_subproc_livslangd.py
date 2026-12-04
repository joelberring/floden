"""Barnprocessens livslängd, feltext för dödade jobb och framsteg vid fel (åtgärdsplan 1.5).

Fynden från kodgenomlysningen 2026-12-03:

* T4: dödas servern hårt (SIGKILL) lever barnprocessen kvar och räknar klart, fast körningen
  redan står som `fel`. Barnet ska avslutas när föräldern dör.
* T5: varje SIGKILL av barnprocessen rapporterades som minnesbrist (OOM), även när ingen
  minnesbrist registrerats av systemet.
* K6: vid fel skrev barnprocessen `framsteg.json` med `klara=0`, så felvyn visade 0/N fast
  jobben låg klara i cachen.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from webb import subproc_kor
from webb.api import FlodenApiApp
from webb.felforklaring import MINNE_TEXT, forklara_fel
from webb.subproc_kor import SubprocFel, SubprocMinneFel, overvaka_barnprocess

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"

_SJALVMORD_SIGKILL = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"

posix_bara = pytest.mark.skipif(os.name != "posix", reason="Processgrupper och SIGKILL är POSIX.")


def _lever(pid: int) -> bool:
    """Sant om processen finns och inte är en zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    if stat.is_file():
        try:
            tillstand = stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            return False
        return tillstand not in ("Z", "X")
    return True


def _miljo_med_src() -> dict[str, str]:
    env = dict(os.environ)
    delar = [str(SRC), *[d for d in env.get("PYTHONPATH", "").split(os.pathsep) if d]]
    env["PYTHONPATH"] = os.pathsep.join(delar)
    return env


def _vanta_pa_fil(fil: Path, sekunder: float) -> None:
    slut = time.monotonic() + sekunder
    while time.monotonic() < slut:
        if fil.is_file() and fil.read_text(encoding="utf-8").strip():
            return
        time.sleep(0.02)
    raise AssertionError(f"{fil} skrevs inte inom {sekunder} s.")


# ------------------------------------------------------------------ T4: barnet dör med föräldern


@posix_bara
def test_barnprocessen_dor_nar_servern_dodas_hart(tmp_path: Path) -> None:
    """En riktig förälder startar barnet via `overvaka_barnprocess` och dödas med SIGKILL.

    Barnet går in genom samma ingång som i drift (`webb.subproc_kor.main`) och räknar "länge".
    Det ska vara borta inom några sekunder efter att föräldern dött (T4, röktest 4i)."""
    pid_fil = tmp_path / "barn.pid"
    barn_kod = (
        "import os, sys, time\n"
        f"open({str(pid_fil)!r}, 'w').write(str(os.getpid()))\n"
        "import webb.subproc_kor as s\n"
        "s._kor_spec_fil = lambda _spec: (time.sleep(60), 0)[1]\n"
        "sys.exit(s.main(['--spec-fil', 'finns-inte.json']))\n"
    )
    foralder_kod = (
        "import sys\n"
        "from webb.subproc_kor import overvaka_barnprocess\n"
        "overvaka_barnprocess([sys.executable, '-c', sys.argv[1]],"
        " max_ram_mb=4096.0, max_tid_s=120.0)\n"
    )
    foralder = subprocess.Popen(
        [sys.executable, "-c", foralder_kod, barn_kod],
        env=_miljo_med_src(),
        stdin=subprocess.DEVNULL,
    )
    barn_pid: int | None = None
    try:
        _vanta_pa_fil(pid_fil, 20.0)
        barn_pid = int(pid_fil.read_text(encoding="utf-8"))
        time.sleep(0.5)  # barnet har hunnit in i main()
        assert _lever(barn_pid)

        os.kill(foralder.pid, signal.SIGKILL)
        foralder.wait(timeout=10)

        slut = time.monotonic() + 10.0
        while time.monotonic() < slut and _lever(barn_pid):
            time.sleep(0.05)
        assert not _lever(barn_pid), "Barnprocessen lever kvar efter att föräldern dödats (T4)."
    finally:
        if foralder.poll() is None:
            foralder.kill()
            foralder.wait()
        if barn_pid is not None and _lever(barn_pid):
            os.kill(barn_pid, signal.SIGKILL)


@posix_bara
def test_foraldervakten_bryter_inte_en_normal_korning() -> None:
    """Med levande förälder går barnet klart i flera vaktintervall och returnerar 0."""
    barn_kod = (
        "import sys, time\n"
        "import webb.subproc_kor as s\n"
        "s._kor_spec_fil = lambda _spec: (time.sleep(1.5), 0)[1]\n"
        "sys.exit(s.main(['--spec-fil', 'finns-inte.json']))\n"
    )
    res = overvaka_barnprocess(
        [sys.executable, "-c", barn_kod],
        max_ram_mb=4096.0,
        max_tid_s=60.0,
        extra_env={"PYTHONPATH": str(SRC)},
    )
    assert res.returkod == 0


# ------------------------------------------------------------------ T5: rätt feltext vid SIGKILL


def _oom_rakning(monkeypatch: pytest.MonkeyPatch, fore: int | None, efter: int | None) -> None:
    anrop: list[int] = []

    def _falsk() -> int | None:
        anrop.append(1)
        return fore if len(anrop) == 1 else efter

    monkeypatch.setattr(subproc_kor, "cgroup_oom_kill_antal", _falsk, raising=False)


@posix_bara
def test_sigkill_utan_registrerad_minnesbrist_kallas_inte_oom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Någon dödar barnet med `kill -9` och cgroupens `oom_kill` står still: ingen minnesbrist."""
    _oom_rakning(monkeypatch, 3, 3)
    with pytest.raises(SubprocFel) as exc:
        overvaka_barnprocess(
            [sys.executable, "-c", _SJALVMORD_SIGKILL], max_ram_mb=512.0, max_tid_s=10.0
        )
    assert not isinstance(exc.value, SubprocMinneFel), str(exc.value)
    text = str(exc.value)
    assert "SIGKILL" in text
    assert "mer minne" not in text
    assert "OOM" not in text
    assert forklara_fel(f"{type(exc.value).__name__}: {text}") != MINNE_TEXT


@posix_bara
def test_sigkill_med_okad_oom_rakning_ar_minnesbrist(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ökar cgroupens `oom_kill` under körningen är det kärnans minnesvakt: SubprocMinneFel."""
    _oom_rakning(monkeypatch, 3, 4)
    with pytest.raises(SubprocMinneFel) as exc:
        overvaka_barnprocess(
            [sys.executable, "-c", _SJALVMORD_SIGKILL], max_ram_mb=512.0, max_tid_s=10.0
        )
    assert "mer minne än serverns gräns" in str(exc.value)
    assert forklara_fel(f"SubprocMinneFel: {exc.value}") == MINNE_TEXT


@posix_bara
def test_sigkill_utan_oom_rakning_sager_troligen_minnesbrist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Går räknaren inte att läsa (cgroup v1, macOS) säger texten 'troligen', inte säkert."""
    _oom_rakning(monkeypatch, None, None)
    with pytest.raises(SubprocMinneFel) as exc:
        overvaka_barnprocess(
            [sys.executable, "-c", _SJALVMORD_SIGKILL], max_ram_mb=512.0, max_tid_s=10.0
        )
    text = str(exc.value)
    assert "SIGKILL" in text
    assert "troligen" in text


def test_oom_kill_raknare_las_ur_memory_events(tmp_path: Path) -> None:
    """`oom_kill` läses ur cgroup v2 `memory.events`; saknad fil ger None."""
    fil = tmp_path / "memory.events"
    fil.write_text("low 0\nhigh 0\nmax 12\noom 2\noom_kill 2\noom_group_kill 0\n", encoding="utf-8")
    assert subproc_kor.cgroup_oom_kill_antal(fil) == 2
    assert subproc_kor.cgroup_oom_kill_antal(tmp_path / "saknas") is None


# ------------------------------------------------------------------ Hela vägen genom FragaTjanst


def _app(tmp_path: Path) -> FlodenApiApp:
    return FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )


def _json_svar(app: FlodenApiApp, metod: str, sokvag: str) -> tuple[int, dict[str, Any]]:
    status, _, kropp = app.hantera_forfragan(metod, sokvag)
    return status, json.loads(kropp.decode("utf-8"))


def _vanta_slut(app: FlodenApiApp, korning_id: str, *, sekunder: float) -> dict[str, Any]:
    slut = time.monotonic() + sekunder
    while time.monotonic() < slut:
        status, data = _json_svar(app, "GET", f"/api/korningar/{korning_id}")
        assert status == 200, data
        if data["status"] in ("klar", "fel"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"Körning {korning_id} avslutades inte inom {sekunder} s.")


@posix_bara
def test_utifran_dodat_jobb_far_inte_oom_text_i_korningen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Röktest 4g: `kill -9` på barnprocessen mitt i en körning. Körningen blir `fel` med en
    text som säger att processen dödades, inte att minnet tog slut (systemet såg ingen OOM)."""
    monkeypatch.setenv("FLODEN_EXEKUTOR", "process")
    monkeypatch.setenv("FLODEN_JOBB_MAX_TID_S", "60")
    monkeypatch.setattr(subproc_kor, "cgroup_oom_kill_antal", lambda: 0, raising=False)
    monkeypatch.setattr(
        subproc_kor,
        "_bygg_barnkommando",
        lambda _spec: [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    app = _app(tmp_path)
    try:
        st, start = _json_svar(app, "POST", "/api/fragor/vatten_a1_uppfyllnad/kor")
        assert st == 202, start
        kid = str(start["korning_id"])

        hanterare = app.fragor._subproc  # noqa: SLF001
        slut_t = time.monotonic() + 20.0
        while time.monotonic() < slut_t and not hanterare.aktiva_pids():
            time.sleep(0.02)
        pids = hanterare.aktiva_pids()
        assert pids, "Barnprocessen startade inte."
        time.sleep(0.2)
        os.kill(pids[0], signal.SIGKILL)

        slut = _vanta_slut(app, kid, sekunder=20.0)
        assert slut["status"] == "fel", slut
        assert "SIGKILL" in slut["fel"]
        assert "SubprocMinneFel" not in slut["fel"]
        assert "mer minne" not in slut["fel"]
        assert slut["fel_forklaring"] != MINNE_TEXT
    finally:
        app.stang()


def test_framsteg_behalls_nar_korningen_faller_efter_klara_jobb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K6/T1: båda jobben räknas och hamnar i cachen, sedan faller efterarbetet. Felvyn ska
    visa 2/2 klara jobb, inte 0/2."""
    monkeypatch.setenv("FLODEN_EXEKUTOR", "process")
    barn_kod = (
        "import sys\n"
        "import karna.korplan as kp\n"
        "_riktig = kp.kor_utredning\n"
        "def _faller_efterat(*a, **k):\n"
        "    _riktig(*a, **k)\n"
        "    raise RuntimeError('Efterarbetet föll efter att jobben var klara.')\n"
        "kp.kor_utredning = _faller_efterat\n"
        "from webb.subproc_kor import main\n"
        "sys.exit(main(['--spec-fil', sys.argv[1]]))\n"
    )
    monkeypatch.setattr(
        subproc_kor,
        "_bygg_barnkommando",
        lambda spec: [sys.executable, "-c", barn_kod, str(spec)],
    )
    app = _app(tmp_path)
    try:
        st, start = _json_svar(app, "POST", "/api/fragor/vatten_a1_uppfyllnad/kor")
        assert st == 202, start
        kid = str(start["korning_id"])

        slut = _vanta_slut(app, kid, sekunder=120.0)
        assert slut["status"] == "fel", slut
        assert "Efterarbetet föll" in slut["fel"]
        assert slut["framsteg"] == {"klara": 2, "totalt": 2}, slut["framsteg"]

        framsteg = json.loads(
            (tmp_path / "korningar" / kid / "framsteg.json").read_text(encoding="utf-8")
        )
        assert framsteg["status"] == "fel"
        assert framsteg["klara"] == 2 and framsteg["totalt"] == 2
    finally:
        app.stang()
