# ruff: noqa: E501
"""Enhetstester för `rapport.aiklient`: retries, felhantering, hemlighetstvätt och API-kontrakt."""

from __future__ import annotations

import json
import urllib.error
from collections.abc import Mapping
from typing import Any

import pytest

from rapport.aiklient import (
    ANSTRANGNING,
    ANTHROPIC_URL,
    ANTHROPIC_VERSION,
    STANDARD_GRANSKARE,
    STANDARD_SKRIBENT,
    AnthropicKlient,
    _rensa_hemlighet,
    klient_for,
)
from rapport.resonemang import ModellFel

NYCKEL = "sk-ant-api03-HEMLIG-NYCKEL-123456"


def _ok_kropp(text: str = '{"stycken": []}', tokens_in: int = 200, tokens_ut: int = 50) -> bytes:
    return json.dumps(
        {
            "model": STANDARD_SKRIBENT,
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": tokens_in, "output_tokens": tokens_ut},
        }
    ).encode("utf-8")


def test_konstanter_och_konstruktorvalidering() -> None:
    assert ANTHROPIC_VERSION == "2026-10-21"
    assert STANDARD_SKRIBENT == "claude-opus-5-5"
    assert STANDARD_GRANSKARE == "claude-sonnet-5-5"
    assert ANSTRANGNING == "medium"

    with pytest.raises(ModellFel, match="nyckel"):
        AnthropicKlient("   ")
    with pytest.raises(ModellFel, match="tidsgräns"):
        AnthropicKlient(NYCKEL, tidsgrans_s=0.0)
    with pytest.raises(ModellFel, match="tidsgräns"):
        AnthropicKlient(NYCKEL, tidsgrans_s=float("nan"))
    with pytest.raises(ModellFel, match="ansträngningsnivå"):
        AnthropicKlient(NYCKEL, anstrangning="extreme")
    with pytest.raises(ModellFel, match="omförsök"):
        AnthropicKlient(NYCKEL, max_omforsok=0)


def test_max_tokens_och_stop_reason_valideras() -> None:
    klient = AnthropicKlient(NYCKEL, skicka=lambda *a: (200, _ok_kropp()))
    for ogiltig in (0, -5, 128_001, True):
        with pytest.raises(ModellFel, match="max_tokens"):
            klient.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=ogiltig)  # type: ignore[arg-type]

    for stopp, matchning in (
        ("max_tokens", "längdgränsen"),
        ("refusal", "avböjde"),
        ("model_context_window_exceeded", "kontextgräns"),
    ):
        kropp = json.dumps(
            {
                "model": STANDARD_SKRIBENT,
                "stop_reason": stopp,
                "content": [{"type": "text", "text": "delvis"}],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }
        ).encode("utf-8")
        k = AnthropicKlient(NYCKEL, skicka=lambda *a, b=kropp: (200, b))
        with pytest.raises(ModellFel, match=matchning):
            k.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=1000)


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504, 529])
def test_tillfalliga_fel_aterforsoks_och_lyckas(status: int) -> None:
    forsok = 0
    sovtider: list[float] = []

    def skicka(url: str, huvuden: Mapping[str, str], kropp: bytes, tidsgrans_s: float) -> tuple[int, bytes]:
        nonlocal forsok
        forsok += 1
        assert url == ANTHROPIC_URL
        assert huvuden["anthropic-version"] == "2026-10-21"
        if forsok < 3:
            return status, json.dumps(
                {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
            ).encode("utf-8")
        return 200, _ok_kropp(tokens_in=300, tokens_ut=75)

    k = AnthropicKlient(NYCKEL, skicka=skicka, sov=sovtider.append, max_omforsok=3)
    svar = k.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=4000)
    assert forsok == 3
    assert len(sovtider) == 2
    assert 0.5 <= sovtider[0] <= 0.8 and 1.0 <= sovtider[1] <= 1.3
    assert (svar.tokens_in, svar.tokens_ut) == (300, 75)


def test_uttomda_omforsok_ger_modellfel_utan_nyckellackage() -> None:
    sovtider: list[float] = []
    anrop = 0

    def skicka(*args: Any) -> tuple[int, bytes]:
        nonlocal anrop
        anrop += 1
        return 529, b'{"error": {"type": "overloaded_error"}}'

    k = AnthropicKlient(NYCKEL, skicka=skicka, sov=sovtider.append, max_omforsok=3)
    with pytest.raises(ModellFel, match="HTTP 529"):
        k.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=1000)
    assert anrop == 3 and len(sovtider) == 2


def test_429_enforced_spend_limit_aterforsoks_aldrig() -> None:
    sovtider: list[float] = []
    anrop = 0

    def skicka(*args: Any) -> tuple[int, bytes]:
        nonlocal anrop
        anrop += 1
        return 429, json.dumps(
            {
                "type": "error",
                "error": {
                    "type": "rate_limit_error",
                    "message": "spend cap",
                    "details": {"error_code": "enforced_spend_limit_reached"},
                },
            }
        ).encode("utf-8")

    k = AnthropicKlient(NYCKEL, skicka=skicka, sov=sovtider.append, max_omforsok=3)
    with pytest.raises(ModellFel, match="utgiftsgräns"):
        k.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=1000)
    assert anrop == 1 and sovtider == []


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413])
def test_permanenta_klientfel_aterforsoks_aldrig(status: int) -> None:
    sovtider: list[float] = []
    anrop = 0

    def skicka(*args: Any) -> tuple[int, bytes]:
        nonlocal anrop
        anrop += 1
        return status, b'{"error": {"type": "invalid_request_error", "message": "bad"}}'

    k = AnthropicKlient(NYCKEL, skicka=skicka, sov=sovtider.append, max_omforsok=3)
    with pytest.raises(ModellFel, match=f"HTTP {status}"):
        k.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=1000)
    assert anrop == 1 and sovtider == []


def test_natverksfel_aterforsoks_och_rensas() -> None:
    sovtider: list[float] = []
    anrop = 0

    def skicka_sen_ok(*args: Any) -> tuple[int, bytes]:
        nonlocal anrop
        anrop += 1
        if anrop == 1:
            raise TimeoutError("timed out")
        if anrop == 2:
            raise urllib.error.URLError("dns")
        return 200, _ok_kropp()

    k = AnthropicKlient(NYCKEL, skicka=skicka_sen_ok, sov=sovtider.append, max_omforsok=3)
    svar = k.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=1000)
    assert svar.text == '{"stycken": []}' and anrop == 3 and len(sovtider) == 2

    def skicka_trasig(*args: Any) -> tuple[int, bytes]:
        raise ModellFel(f"nätverksfel med hemlig nyckel {NYCKEL}")

    k2 = AnthropicKlient(NYCKEL, skicka=skicka_trasig, sov=lambda _: None, max_omforsok=2)
    with pytest.raises(ModellFel, match="nätverksfel") as exc:
        k2.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=1000)
    assert NYCKEL not in str(exc.value) and "sk-ant-" not in str(exc.value)


def test_rensa_hemlighet_och_repr_skyddar_nyckel_och_bearer() -> None:
    egen_nyckel = "egen-hemlighet-9999"
    rensad = _rensa_hemlighet(
        f"fel med {egen_nyckel}, sk-ant-api03-ABC_123 och Bearer supersecret.jwt.token",
        egen_nyckel,
    )
    assert egen_nyckel not in rensad
    assert "sk-ant-" not in rensad
    assert "supersecret" not in rensad

    def skicka_lacka(*args: Any) -> tuple[int, bytes]:
        return 401, json.dumps(
            {
                "error": {
                    "type": f"auth_{egen_nyckel}_sk-ant-abc_Bearer_xyz",
                    "message": f"Bearer {egen_nyckel}",
                }
            }
        ).encode("utf-8")

    k = klient_for("anthropic", egen_nyckel, skicka=skicka_lacka)
    assert egen_nyckel not in repr(k)
    with pytest.raises(ModellFel) as exc:
        k.fraga(modell=STANDARD_SKRIBENT, system="S", anvandare="A", max_tokens=1000)
    assert egen_nyckel not in str(exc.value)
    assert "sk-ant-" not in str(exc.value)
