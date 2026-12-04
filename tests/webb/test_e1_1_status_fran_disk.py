"""Åtgärdsplan 1.1 (K1, W1, W11): körningens status läses om från disk.

Återskapar den fastnade körningen från 2 december: en körning som en *annan* serverprocess
äger ska följa disken (bli `klar` när den blir klar där), bli `fel` med ett tydligt besked när
ingen process längre äger den, och aldrig återanvändas vid ett nytt klick när den har fastnat.

Den andra processen är en verklig OS-process med exekutorn `process` (som i driften). Den
väntar på en signalfil innan barnprocessen startas, så att testet kan läsa statusen medan
körningen står som `kor`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from webb import fragor as fragor_mod
from webb.fragor import FragaTjanst

REPO = Path(__file__).resolve().parents[2]
FRAGA = "vatten_a1_uppfyllnad"
TIDSFAKTOR = max(1.0, float(os.environ.get("FLODEN_TIDSFAKTOR", "1")))

# Den "andra serverprocessen": startar en körning med exekutorn `process` och väntar på
# signalfilen innan barnprocessen får börja. Skriver körnings-id och slutstatus på stdout.
_ANNAN_PROCESS = r"""
import sys, time
from pathlib import Path
from webb import fragor as fr

rot, tmp, signal = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
ursprunglig = fr.kor_fraga_i_barnprocess

def vanta_och_kor(**kw):
    while not signal.exists():
        time.sleep(0.02)
    return ursprunglig(**kw)

fr.kor_fraga_i_barnprocess = vanta_och_kor
t = fr.FragaTjanst(
    rot=rot,
    fragemappar=[rot / "exempel" / "fragor"],
    cachemapp=tmp / "cache",
    korningsmapp=tmp / "korningar",
    exekutor="process",
    jobb_max_tid_s=120.0,
)
s = t.starta_korning(sys.argv[4])
print(s["korning_id"], flush=True)
while t.korning_status(s["korning_id"])["status"] in ("ko", "kor"):
    time.sleep(0.05)
print(t.korning_status(s["korning_id"])["status"], flush=True)
t.stang()
"""


def _tjanst(tmp: Path, **kw: Any) -> FragaTjanst:
    return FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp / "cache",
        korningsmapp=tmp / "korningar",
        exekutor="process",
        **kw,
    )


class AnnanProcess:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.signal = tmp / "starta-barnprocessen"
        self.proc: subprocess.Popen[str] | None = None
        self.korning_id = ""
        self.fil = tmp

    def starta(self) -> None:
        tmp = self.tmp
        miljo = {**os.environ, "PYTHONPATH": str(REPO / "src")}
        self.proc = subprocess.Popen(
            [sys.executable, "-c", _ANNAN_PROCESS, str(REPO), str(tmp), str(self.signal), FRAGA],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=miljo,
        )
        assert self.proc.stdout is not None
        rad = self.proc.stdout.readline().strip()
        assert rad, self.proc.stderr.read() if self.proc.stderr else "ingen utdata"
        self.korning_id = rad
        self.fil = tmp / "korningar" / rad / "korning.json"

    def status_pa_disk(self) -> str:
        return str(json.loads(self.fil.read_text(encoding="utf-8"))["status"])

    def vanta_pa_kor_pa_disk(self) -> None:
        slut = time.monotonic() + 30 * TIDSFAKTOR
        while self.status_pa_disk() != "kor":
            assert time.monotonic() < slut, "den andra processen startade aldrig körningen"
            time.sleep(0.02)

    def slapp_och_vanta(self) -> str:
        assert self.proc is not None
        self.signal.write_text("ja", encoding="utf-8")
        ut, fel = self.proc.communicate(timeout=120 * TIDSFAKTOR)
        assert self.proc.returncode == 0, fel
        return ut.strip().splitlines()[-1]

    def stang(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=30)


@pytest.fixture()
def annan(tmp_path: Path) -> Iterator[AnnanProcess]:
    a = AnnanProcess(tmp_path)
    try:
        yield a
    finally:
        a.stang()


def _vanta_status(t: FragaTjanst, kid: str, onskad: str, tid_s: float = 120.0) -> dict[str, Any]:
    slut = time.monotonic() + tid_s * TIDSFAKTOR
    while True:
        st = t.korning_status(kid)
        if st["status"] == onskad or time.monotonic() > slut:
            return st
        time.sleep(0.05)


def test_korning_som_blir_klar_i_annan_process_blir_klar_har(
    tmp_path: Path, annan: AnnanProcess
) -> None:
    """K1-repro: processen har läst in körningen som `kor`; den andra gör den klar på disk."""
    t = _tjanst(tmp_path)
    try:
        t.lista_korningar()  # första inläsningen, innan den andra processen startar körningen
        annan.starta()
        annan.vanta_pa_kor_pa_disk()
        assert t.korning_status(annan.korning_id)["status"] == "kor"
        assert annan.slapp_och_vanta() == "klar"
        assert annan.status_pa_disk() == "klar"
        st = t.korning_status(annan.korning_id)
        assert st["status"] == "klar", st
        assert st["slut"] is not None
        # Och den listas som klar, inte som pågående.
        lista = {k["korning_id"]: k["status"] for k in t.lista_korningar()["korningar"]}
        assert lista[annan.korning_id] == "klar"
    finally:
        t.stang()


def test_ny_process_markerar_inte_en_levande_korning_som_fel(
    tmp_path: Path, annan: AnnanProcess
) -> None:
    """Överlapp vid omstart: den nya processens första inläsning får inte fälla en körning som
    den gamla processen fortfarande räknar, och när den blir klar på disk ska den bli klar."""
    annan.starta()
    annan.vanta_pa_kor_pa_disk()
    t = _tjanst(tmp_path)  # första inläsningen sker medan körningen pågår i den andra processen
    try:
        assert t.korning_status(annan.korning_id)["status"] == "kor"
        assert annan.status_pa_disk() == "kor"
        assert annan.slapp_och_vanta() == "klar"
        assert t.korning_status(annan.korning_id)["status"] == "klar"
    finally:
        t.stang()


def test_korning_utan_agare_blir_fel_och_ateranvands_inte(
    tmp_path: Path, annan: AnnanProcess
) -> None:
    """Den andra processen dör (SIGKILL) mitt i körningen: körningen blir `fel` med besked,
    och ett nytt klick med samma inställningar startar en ny körning som blir klar."""
    t = _tjanst(tmp_path)
    try:
        t.lista_korningar()  # första inläsningen, innan den andra processen startar körningen
        annan.starta()
        annan.vanta_pa_kor_pa_disk()
        assert t.korning_status(annan.korning_id)["status"] == "kor"
        assert annan.proc is not None
        annan.proc.kill()
        annan.proc.wait(timeout=30)
        st = t.korning_status(annan.korning_id)
        assert st["status"] == "fel", st
        assert "ingen serverprocess" in (st["fel"] or ""), st["fel"]
        assert st["slut"] is not None
        assert annan.status_pa_disk() == "fel"
        ny = t.starta_korning(FRAGA)
        assert ny["ateranvand"] is False
        assert ny["korning_id"] != annan.korning_id
        assert _vanta_status(t, ny["korning_id"], "klar")["status"] == "klar"
    finally:
        t.stang()


def test_korning_over_tidsgransen_blir_fel_och_sedan_klar_om_den_blir_klar(
    tmp_path: Path, annan: AnnanProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tidsgräns för `kor`: en körning som står som pågående längre än jobbgränsen plus
    marginal blir `fel`. Blir den ändå klar på disk senare gäller disken."""
    monkeypatch.setattr(FragaTjanst, "KOR_MARGINAL_S", 0.0, raising=False)
    t = _tjanst(tmp_path, jobb_max_tid_s=1.0)
    try:
        t.lista_korningar()
        annan.starta()
        annan.vanta_pa_kor_pa_disk()
        time.sleep(2.5)  # start har sekundupplösning
        st = t.korning_status(annan.korning_id)
        assert st["status"] == "fel", st
        assert "tidsgräns" in (st["fel"] or ""), st["fel"]
        ny = t.starta_korning(FRAGA)
        assert ny["ateranvand"] is False
        assert annan.slapp_och_vanta() == "klar"
        assert t.korning_status(annan.korning_id)["status"] == "klar"
    finally:
        t.stang()


class _TradenDog(BaseException):
    """Ett undantag som `except Exception` i `_kor` inte fångar (K1, misstanken i W1)."""


def test_egen_korning_vars_trad_dog_blir_fel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dor(**_kw: Any) -> None:
        raise _TradenDog("arbetstråden dog")

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", dor)
    t = _tjanst(tmp_path)
    try:
        s = t.starta_korning(FRAGA)
        slut = time.monotonic() + 30 * TIDSFAKTOR
        while t.ko_status()["pagaende"] or t.ko_status()["koade"]:
            assert time.monotonic() < slut
            time.sleep(0.02)
        time.sleep(0.1)
        st = t.korning_status(s["korning_id"])
        assert st["status"] == "fel", st
        assert "ingen serverprocess" in (st["fel"] or "")
        monkeypatch.undo()
        ny = t.starta_korning(FRAGA)
        assert ny["ateranvand"] is False
    finally:
        t.stang()


def test_statusvagen_visar_forsvunnen_korning_som_fel(demo: Any, tmp_path: Path) -> None:
    """W11: en pekare till en körning som inte går att läsa hoppas inte över tyst (då väntar
    klienten för evigt), utan visas som `fel` med ett besked."""
    from tests.webb.test_kartverktyg import Kv, P

    kv = Kv(demo, tmp_path)
    borta = "lage-idag-demokvarteret-vatten-20261202-134240-ddeb"
    mapp = tmp_path / "kartverktyg" / "demokvarteret"
    mapp.mkdir(parents=True)
    (mapp / "lage-idag.json").write_text(
        json.dumps(
            {
                "lage": "idag",
                "korningar": {
                    "vatten": {
                        "korning_id": borta,
                        "ref": "lage-idag-demokvarteret-vatten",
                        "fraga_id": "lage-idag-demokvarteret-vatten",
                        "analyser": ["skyfall"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    status, st = kv.json("GET", f"{P}/lage-idag/status")
    assert status == 200, st
    (post,) = st["korningar"]
    assert post["mall"] == "vatten"
    assert post["status"]["korning_id"] == borta
    assert post["status"]["status"] == "fel"
    assert post["status"]["fel"]
    assert post["vyer"] == []


def test_levande_korning_i_annan_process_ateranvands_inte(
    tmp_path: Path, annan: AnnanProcess
) -> None:
    """Ett nytt klick med samma inställningar får inte återanvända en körning som en annan
    process äger, levande eller fastnad: den här processen kan inte styra den (K1, W1)."""
    t = _tjanst(tmp_path)
    try:
        t.lista_korningar()
        annan.starta()
        annan.vanta_pa_kor_pa_disk()
        assert t.korning_status(annan.korning_id)["status"] == "kor"  # ägaren lever
        ny = t.starta_korning(FRAGA)
        assert ny["ateranvand"] is False
        assert ny["korning_id"] != annan.korning_id
        assert _vanta_status(t, ny["korning_id"], "klar")["status"] == "klar"
        assert annan.slapp_och_vanta() == "klar"
    finally:
        t.stang()


class _FcntlUtanFlock:
    """Som `fcntl`, men filsystemet stöder inte `flock` (ENOLCK, t.ex. en nätverksmontering)."""

    LOCK_EX = 2
    LOCK_NB = 4
    LOCK_UN = 8

    @staticmethod
    def flock(_fd: int, _op: int) -> None:
        import errno

        raise OSError(errno.ENOLCK, "No locks available")


def test_filsystem_utan_flock_startar_och_doms_inte_till_fel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stöder filsystemet inte `flock` ska körningen ändå starta och bli klar, och en annan
    process ska inte döma den till `fel` för att låset inte går att pröva (bara tidsgränsen
    gäller då)."""
    import threading

    monkeypatch.setattr(fragor_mod, "fcntl", _FcntlUtanFlock)
    slapp = threading.Event()
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess

    def vanta_och_kor(**kw: Any) -> None:
        assert slapp.wait(60 * TIDSFAKTOR)
        ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", vanta_och_kor)
    agare = _tjanst(tmp_path)
    annan_t = _tjanst(tmp_path)
    try:
        annan_t.lista_korningar()
        s = agare.starta_korning(FRAGA)
        kid = s["korning_id"]
        _vanta_status(agare, kid, "kor", tid_s=30)
        assert annan_t.korning_status(kid)["status"] == "kor"
        slapp.set()
        assert _vanta_status(agare, kid, "klar")["status"] == "klar"
        assert _vanta_status(annan_t, kid, "klar", tid_s=10)["status"] == "klar"
    finally:
        slapp.set()
        agare.stang()
        annan_t.stang()
