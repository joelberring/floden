"""Etapp 4 (granskningen av #274): förhandsgranskningens varningar följer med i startsvaret.

Före: varningar och `skattning_osaker` fanns bara i plansvaret; 202-svaret, MCP:s `kor` och
kartverktyget kastade bort dem, så användaren fick aldrig veta i förväg att en körning kunde
avbrytas av tidsgränsen. Nu: det additiva fältet `forhandsgranskning_varningar`.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from floden_mcp.karna_api import FlodenTjanst
from webb.api import FlodenApiApp

REPO = Path(__file__).resolve().parents[2]
VARNING = "skyfall/bas: körningen kan komma att avbrytas av tidsgränsen: (test)"


def test_202_svaret_har_forhandsgranskningens_varningar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    try:
        ursprunglig = app.fragor.forhandsgranska_fraga

        def med_varning(ref: str, **kw: Any) -> Any:
            return replace(ursprunglig(ref, **kw), varningar=(VARNING,))

        monkeypatch.setattr(app.fragor, "forhandsgranska_fraga", med_varning)
        status, _, kropp = app.hantera_forfragan("POST", "/api/fragor/vatten_a1_uppfyllnad/kor")
        svar = json.loads(kropp.decode("utf-8"))
        assert status == 202, svar
        assert svar["forhandsgranskning_varningar"] == [VARNING]
    finally:
        app.stang()


def test_mcp_startpost_har_varningarna() -> None:
    bas = {"korning_id": "k", "status": "ko", "fraga_id": "f", "jobb_totalt": 1}
    assert "forhandsgranskning_varningar" not in FlodenTjanst._start_post(bas)  # noqa: SLF001
    post = FlodenTjanst._start_post({**bas, "forhandsgranskning_varningar": [VARNING]})  # noqa: SLF001
    assert post["forhandsgranskning_varningar"] == [VARNING]
