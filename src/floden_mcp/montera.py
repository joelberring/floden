# ruff: noqa: E501
"""Monterar MCP:s Streamable HTTP på `/mcp` i webbens ASGI-server (`floden webb --server asgi`).

Samma process och samma `FlodenApiApp` som webben: kontodatabasen, körningarna och cachen delas, och
varje förfrågan går genom `KontoSkydd` (bearer-token eller session). **`/mcp` är av när inloggningen
är av och värden inte är loopback** (som `floden mcp --http`): `montera_mcp` kastar då `McpAvstangd`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from floden_mcp.http import ASGIApp, KontoSkydd, ar_loopback
from floden_mcp.utveckling import utvecklingslage_aktivt

_logg = logging.getLogger("floden_mcp")

MCP_SOKVAG = "/mcp"


class McpAvstangd(Exception):
    """`/mcp` monteras inte. Texten säger varför (visas vid start)."""


MCP_KLIENT_ORIGINS: tuple[str, ...] = ("https://claude.ai", "https://claude.com")
"""Origin som MCP-klienter i molnet (Claude-appen) skickar. Släpps igenom av MCP-bibliotekets kontroll."""


@dataclass
class MonteradMcp:
    """Den monterade MCP-appen och dess livscykel (sessionshanteraren måste köras)."""

    app: ASGIApp
    livscykel: Callable[[], AbstractAsyncContextManager[Any]]
    utvecklingslage: bool = False

    @staticmethod
    def ager(sokvag: str) -> bool:
        return sokvag == MCP_SOKVAG or sokvag.startswith(MCP_SOKVAG + "/")


def montera_mcp(webb_app: Any, rot: Path, *, host: str) -> MonteradMcp:
    """Bygger MCP-servern ovanpå `webb_app` (en `FlodenApiApp`) och lindar den i `KontoSkydd`."""
    from floden_mcp.cli import bygg

    konto = webb_app.konto
    if not konto.aktiv and not ar_loopback(host):
        raise McpAvstangd(
            f"/mcp är av: inloggningen är av och värden är {host}, inte loopback. Slå på inloggning "
            "([konto] inloggning = \"pa\", docs/KONTO.md) för att nå /mcp utifrån."
        )
    utv_flagga = utvecklingslage_aktivt()
    if utv_flagga:
        if konto.aktiv:
            _logg.warning(
                "MCP-utvecklingsläge (utv_*) är AKTIVT på /mcp: varje utv_*-anrop kräver trippellås "
                "(FLODEN_MCP_UTVECKLINGSLAGE=1, superadmin-konto och token med omfang='superadmin')."
            )
        else:
            _logg.warning(
                "FLODEN_MCP_UTVECKLINGSLAGE=1 har ingen verkan utan inloggning: utv_*-verktyg nekas när inloggning är av."
            )
    server, _policy, _logg_kor, _app = bygg(rot, app=webb_app)
    transport = None
    if konto.aktiv:
        from mcp.server.transport_security import TransportSecuritySettings

        delar = urlsplit(konto.konfig.offentlig_url)
        vard = delar.netloc
        transport = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[vard, f"{vard}:*", "127.0.0.1:*", "localhost:*"],
            # Claude-appens anrop kommer från Anthropics moln med Origin claude.ai/claude.com. Kakbaserade
            # anrop skyddas ändå av KontoSkydd (CSRF och egen Origin); bearer-anrop behöver inget skydd mot
            # CSRF. Värdkontrollen ovan är det som skyddar mot DNS rebinding.
            allowed_origins=[konto.konfig.origin, *MCP_KLIENT_ORIGINS],
        )
    starlette = server.streamable_http_app(host=host, transport_security=transport)
    return MonteradMcp(
        app=KontoSkydd(starlette, konto),
        livscykel=lambda: starlette.router.lifespan_context(starlette),
        utvecklingslage=bool(utv_flagga and konto.aktiv),
    )
