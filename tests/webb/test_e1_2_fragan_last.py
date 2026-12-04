"""Åtgärdsplan 1.2 (K4): frågan låses till körningen när den skapas.

Återskapar K4 med exekutorn `process` (som i driften): körning A beställs med 100 mm regn, och
innan barnprocessen hinner starta skriver en ny begäran om frågefilen till 50 mm (som
`kartverktyg._skriv_lage_fragor` gör vid varje kör- och plananrop). A ska ändå räkna 100 mm.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from webb import fragor as fragor_mod
from webb.fragor import FragaTjanst

REPO = Path(__file__).resolve().parents[2]
TIDSFAKTOR = max(1.0, float(os.environ.get("FLODEN_TIDSFAKTOR", "1")))


def _skriv_fraga(fil: Path, regn_mm: float, indata: Path | None = None) -> None:
    # Relativ sökväg till indata, som i kartverktygets frågor: kopian måste läsa den relativt
    # originalfilens mapp.
    indata = indata or REPO / "testsvit" / "A1_enkel_sanka" / "indata"
    bas = os.path.relpath(indata, fil.parent)
    fraga = {
        "kontrakt": "K20/v1",
        "fraga_id": "k4-last",
        "beskrivning": "K4: frågan ska låsas när körningen skapas.",
        "scenarier": {"fore": {"bas": bas}},
        "analyser": [
            {
                "id": "skyfall",
                "losare": "vatten.statisk_fyllning",
                "parametrar": {"regn_mm": regn_mm},
            }
        ],
        "jamforelser": [],
    }
    fil.write_text(json.dumps(fraga, indent=2) + "\n", encoding="utf-8")


def _vanta(t: FragaTjanst, kid: str, tid_s: float = 120.0) -> dict[str, Any]:
    slut = time.monotonic() + tid_s * TIDSFAKTOR
    while True:
        st = t.korning_status(kid)
        if st["status"] in ("klar", "fel") or time.monotonic() > slut:
            return st
        time.sleep(0.05)


def _regn_i_resultatet(t: FragaTjanst, kid: str) -> float:
    run = t.korningsmapp / kid / "resultat" / "skyfall" / "fore" / "run.json"
    return float(json.loads(run.read_text(encoding="utf-8"))["parametrar"]["regn_mm"])


def test_koad_korning_raknar_den_fraga_som_bestalldes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fragemapp = tmp_path / "fragor"
    fragemapp.mkdir()
    fil = fragemapp / "k4.json"
    _skriv_fraga(fil, 100.0)

    slapp = threading.Event()
    startad = threading.Event()
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess

    def vanta_och_kor(**kw: Any) -> None:
        startad.set()
        assert slapp.wait(60 * TIDSFAKTOR)
        ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", vanta_och_kor)
    t = FragaTjanst(
        rot=tmp_path,
        fragemappar=[fragemapp],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        exekutor="process",
    )
    try:
        a = t.starta_korning("k4")
        assert startad.wait(30 * TIDSFAKTOR)
        _skriv_fraga(fil, 50.0)  # en senare begäran skriver om frågefilen på plats
        b = t.starta_korning("k4")
        assert b["ateranvand"] is False and b["plan_nyckel"] != a["plan_nyckel"]
        slapp.set()
        st_a = _vanta(t, a["korning_id"])
        st_b = _vanta(t, b["korning_id"])
        assert st_a["status"] == "klar", st_a
        assert st_b["status"] == "klar", st_b
        assert _regn_i_resultatet(t, a["korning_id"]) == 100.0
        assert _regn_i_resultatet(t, b["korning_id"]) == 50.0
        # Kopian ligger i körningens mapp och är den fråga som beställdes.
        kopia = json.loads((t.korningsmapp / a["korning_id"] / "fraga.json").read_text("utf-8"))
        assert kopia["analyser"][0]["parametrar"]["regn_mm"] == 100.0
    finally:
        slapp.set()
        t.stang()


def test_barnprocessen_faller_om_underlaget_andrats_sedan_bestallningen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planens nyckel kontrolleras i barnprocessen: ändras markmodellen som frågan pekar på
    mellan beställning och start räknas inte en annan plan i tysthet, utan körningen blir `fel`."""
    import rasterio

    indata = tmp_path / "indata"
    shutil.copytree(REPO / "testsvit" / "A1_enkel_sanka" / "indata", indata)
    fragemapp = tmp_path / "fragor"
    fragemapp.mkdir()
    fil = fragemapp / "k4.json"
    _skriv_fraga(fil, 100.0, indata)
    slapp = threading.Event()
    startad = threading.Event()
    ursprunglig = fragor_mod.kor_fraga_i_barnprocess

    def vanta_och_kor(**kw: Any) -> None:
        startad.set()
        assert slapp.wait(60 * TIDSFAKTOR)
        ursprunglig(**kw)

    monkeypatch.setattr(fragor_mod, "kor_fraga_i_barnprocess", vanta_och_kor)
    t = FragaTjanst(
        rot=tmp_path,
        fragemappar=[fragemapp],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        exekutor="process",
    )
    try:
        a = t.starta_korning("k4")
        assert startad.wait(30 * TIDSFAKTOR)
        with rasterio.open(indata / "mark.tif", "r+") as ds:
            ds.write(ds.read(1) + 0.5, 1)
        slapp.set()
        st = _vanta(t, a["korning_id"])
        assert st["status"] == "fel", st
        assert "ändrats" in (st["fel"] or ""), st["fel"]
    finally:
        slapp.set()
        t.stang()
