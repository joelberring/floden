"""L7: luftskissen via MCP säger varför trafikdata saknas (serverns varning följer med felet)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import webb.cad_buller_api as cad_buller_api
from floden_mcp import analys_verktyg
from floden_mcp.karna_api import FlodenFel

SKAL = (
    "Projektets geografi saknar trafiklager (lager.trafik); rita väg manuellt eller "
    "mappa om geografin med trafikdata."
)


def test_l7_fel_utan_lankar_bar_serverns_skal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def falsk(_pm: Path, geo_rot: Path | None = None) -> dict[str, Any]:
        return {"features": [], "varningar": [SKAL]}

    monkeypatch.setattr(cad_buller_api, "hamta_projekt_trafik", falsk)
    with pytest.raises(FlodenFel) as fel:
        analys_verktyg._bygg_vagsegment_fran_projekt_trafik(tmp_path, None)
    text = str(fel.value)
    assert "0 länkar" in text
    assert SKAL in text


def test_l7_fel_utan_varningar_ar_som_forut(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def falsk(_pm: Path, geo_rot: Path | None = None) -> dict[str, Any]:
        return {"features": [], "varningar": []}

    monkeypatch.setattr(cad_buller_api, "hamta_projekt_trafik", falsk)
    with pytest.raises(FlodenFel) as fel:
        analys_verktyg._bygg_vagsegment_fran_projekt_trafik(tmp_path, None)
    assert "Skäl:" not in str(fel.value)
