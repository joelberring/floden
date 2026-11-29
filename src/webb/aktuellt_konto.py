"""Kontot som gör den pågående HTTP-förfrågan.

Sätts av `webb.api_http.hantera_http` runt anropet till API-lagret och läses av de få ställen
som behöver veta vem som frågar utan att kontot skickas genom varje funktion (AI-skriven löptext
använder kontots egen nyckel, se `webb.rapportjobb`). Värdet skrivs aldrig i svar eller loggar.
"""

from __future__ import annotations

import contextvars

_AKTUELLT_KONTO: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "floden_aktuellt_konto", default=None
)


def aktuellt_konto_id() -> str | None:
    """Kontots id (None utan inloggning eller utanför en förfrågan)."""
    return _AKTUELLT_KONTO.get()


def satt_aktuellt_konto(konto_id: str | None) -> contextvars.Token[str | None]:
    return _AKTUELLT_KONTO.set(konto_id)


def aterstall_aktuellt_konto(marke: contextvars.Token[str | None]) -> None:
    _AKTUELLT_KONTO.reset(marke)
