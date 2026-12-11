# ruff: noqa: E501
"""Paket 3.4 (granskning punkt 4): rapporten går att kontrollera efter en skarp städning i serverns layout.

Serverns layout (`docker-compose.prod.yml`, `webb.api_gemensamt`): K22-cachen i `data/cache/karna/{jobb,scenarier}`,
körningarna i `data/cache/webb/korningar`, rapporterna i `data/lokal/rapporter`, och städaren med
`cache_rot = data/cache`, `projekt_rot = data/lokal`. Allt görs 30 dygn gammalt och budgeten är liten, så
städaren tar allt den får ta: K22-poster, oskyddade körningar. Rapportens körning ska finnas kvar, och
rapporten ska kontrolleras och exporteras (kartornas masker och byggnader materialiseras ur recepten igen).
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

from floden_mcp.karna_api import FlodenTjanst
from gemensamt.lokal_diskstadare import LokalDiskKonfig, stada_lokal_disk
from rapport.referensflode import gardens_mottagare, pastaenden
from rapport.skissrapport import RapportTjanst
from tests.demovarld.test_demo import Demo
from webb.api import FlodenApiApp

REPO = Path(__file__).resolve().parents[2]


def _aldra(rot: Path, ts: float) -> None:
    for d, mappar, filer in os.walk(rot, topdown=False):
        for n in (*filer, *mappar):
            p = Path(d) / n
            if not p.is_symlink():
                os.utime(p, (ts, ts))


@pytest.mark.parametrize("hemlighet", ["serverhemlighet", None])
def test_rapport_kontrolleras_efter_skarp_stadning_i_serverns_layout(
    demo: Demo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hemlighet: str | None
) -> None:
    if hemlighet is None:
        monkeypatch.delenv("FLODEN_NYCKELHEMLIGHET", raising=False)
    else:
        monkeypatch.setenv("FLODEN_NYCKELHEMLIGHET", hemlighet)
    data = tmp_path / "data"
    cache_rot = data / "cache"
    lokal = data / "lokal"
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=cache_rot / "karna",
        korningsmapp=cache_rot / "webb" / "korningar",
        kartverktygsmapp=lokal / "kartverktyg",
        datamappar=[data / "dataextra"],
        rapportmapp=lokal / "rapporter",
    )
    app.fragor.demomapp = demo.varld
    app.fragor.kor_synkront("demo_vatten", "srv-vatten-1")
    app.fragor.kor_synkront("demo_vatten", "srv-vatten-2")
    assert any((cache_rot / "karna" / "jobb").iterdir())
    tjanst = FlodenTjanst(app, rot=REPO, mcp_mapp=data / "mcp")
    rt = RapportTjanst(tjanst, lokala_forval={})
    r = rt.skapa(
        projekt="demokvarteret",
        amne="skyfall",
        korningar=["srv-vatten-1"],
        mottagare=[gardens_mottagare()],
        ai_stod=False,
    )
    for kw in pastaenden():
        rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
    assert rt.kontrollera(r.rapport_id)["godkand"] is True

    _aldra(cache_rot, time.time() - 30 * 86400.0)
    # Nya objekt i en ny tjänst, som efter en omstart: inget i minnet räddar resultatet.
    res = stada_lokal_disk(
        LokalDiskKonfig(
            cache_rot=cache_rot, projekt_rot=lokal, demo_rot=None, max_gb=1e-6, kraver_rapportmapp=True
        ),
        torrkor=False,
    )
    kvar = sorted(p.name for p in (cache_rot / "webb" / "korningar").iterdir())
    assert kvar == ["srv-vatten-1"], (kvar, res.planerade)
    assert "webb/korningar/srv-vatten-2" in res.planerade
    assert any(p.startswith("karna/") for p in res.planerade), res.planerade
    assert res.skyddade_av_rapport == ("srv-vatten-1",)

    app2 = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=cache_rot / "karna",
        korningsmapp=cache_rot / "webb" / "korningar",
        kartverktygsmapp=lokal / "kartverktyg",
        datamappar=[data / "dataextra"],
        rapportmapp=lokal / "rapporter",
    )
    app2.fragor.demomapp = demo.varld
    rt2 = RapportTjanst(FlodenTjanst(app2, rot=REPO, mcp_mapp=data / "mcp2"), lokala_forval={})
    kontroll = rt2.kontrollera(r.rapport_id)
    assert kontroll["godkand"] is True, [p["fel"] for p in kontroll["punkter"] if p["fel"]]
    assert rt2.exportera(r.rapport_id, "pdf").read_bytes().startswith(b"%PDF-")
    shutil.rmtree(data, ignore_errors=True)
