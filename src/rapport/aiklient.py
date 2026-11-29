"""Anrop till en språkmodell hos en extern leverantör, för `rapport.resonemang`.

Det enda stället i rapportkoden som går ut på nätet. Används bara när en användare uttryckligen
har bett om AI-skrivet resonemang och har en egen nyckel sparad (`konto.nycklar`). Nyckeln hålls i
minnet under anropet och skrivs aldrig i loggar, fel, filer eller i rapporten.

I dag finns en leverantör: Anthropic (Messages API). Anropet följer
https://platform.claude.com/docs/en/api/messages/create: `POST /v1/messages` med `x-api-key`,
`anthropic-version` och `output_config.effort`.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any, Final

from rapport.resonemang import ModellFel, Modellsvar

ANTHROPIC_URL: Final = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION: Final = "2026-10-21"
MAX_SVAR_BYTE: Final = 2_000_000
TIDSGRANS_S: Final = 180.0

# Beslut 2026-11-28: högst Opus 5.5 med medelhög ansträngning för Flodens AI-körningar.
STANDARD_SKRIBENT: Final = "claude-opus-5-5"
STANDARD_GRANSKARE: Final = "claude-sonnet-5-5"
ANSTRANGNING: Final = "medium"
MILJO_SKRIBENT: Final = "FLODEN_AI_SKRIBENT"
MILJO_GRANSKARE: Final = "FLODEN_AI_GRANSKARE"
MILJO_MAX_TOKEN: Final = "FLODEN_AI_MAX_TOKEN_PER_RAPPORT"
MILJO_MAX_TOKEN_DAG: Final = "FLODEN_AI_MAX_TOKEN_PER_DAG"
STANDARD_MAX_TOKEN_DAG: Final = 1_500_000
"""Tak per konto och dygn (UTC) för summan av in- och uttoken, räknat i serverns minne."""
MILJO_AV: Final = "FLODEN_AI_RESONEMANG"

LEVERANTORER: Final[tuple[str, ...]] = ("anthropic",)
"""Leverantörer som resonemanget kan skrivas med. `konto.nycklar` kan lagra fler nyckeltyper."""

Skicka = Callable[[str, Mapping[str, str], bytes, float], tuple[int, bytes]]
"""`(url, huvuden, kropp, tidsgräns) -> (status, svarskropp)`. Utbytbar i tester."""


def _skicka_urllib(
    url: str, huvuden: Mapping[str, str], kropp: bytes, tidsgrans_s: float
) -> tuple[int, bytes]:
    if not url.startswith("https://"):
        raise ModellFel("bara https tillåts")
    begaran = urllib.request.Request(url, data=kropp, method="POST", headers=dict(huvuden))
    try:
        with urllib.request.urlopen(begaran, timeout=tidsgrans_s) as svar:  # noqa: S310
            return int(svar.status), svar.read(MAX_SVAR_BYTE + 1)
    except urllib.error.HTTPError as exc:
        # Svarskroppen läses för feltypen men ekas aldrig vidare (den kan upprepa indata).
        try:
            data = exc.read(MAX_SVAR_BYTE)
        except OSError:
            data = b""
        return int(exc.code), data
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ModellFel(f"nätverksfel, {type(exc).__name__}") from None


_STATUSTEXT: Final[dict[int, str]] = {
    400: "leverantören avvisade förfrågan",
    401: "nyckeln godtogs inte",
    403: "nyckeln saknar behörighet",
    404: "modellen finns inte för nyckeln",
    413: "förfrågan är för stor",
    429: "leverantörens gräns för antal anrop eller kostnad är nådd",
    529: "leverantören är överbelastad",
}


def _int(v: Any) -> int:
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


class AnthropicKlient:
    """`rapport.resonemang.Sprakmodell` mot Anthropics Messages API."""

    leverantor = "anthropic"

    def __init__(
        self,
        nyckel: str,
        *,
        skicka: Skicka = _skicka_urllib,
        tidsgrans_s: float = TIDSGRANS_S,
        anstrangning: str = ANSTRANGNING,
    ) -> None:
        if not nyckel or not nyckel.strip():
            raise ModellFel("nyckel saknas")
        self._nyckel = nyckel.strip()
        self._skicka = skicka
        self._tidsgrans_s = tidsgrans_s
        self._anstrangning = anstrangning

    def __repr__(self) -> str:  # nyckeln får aldrig hamna i en logg via repr
        return "AnthropicKlient(nyckel=…)"

    def fraga(self, *, modell: str, system: str, anvandare: str, max_tokens: int) -> Modellsvar:
        kropp = json.dumps(
            {
                "model": modell,
                "max_tokens": int(max_tokens),
                "system": system,
                "messages": [{"role": "user", "content": anvandare}],
                "output_config": {"effort": self._anstrangning},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        huvuden = {
            "x-api-key": self._nyckel,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
            "accept": "application/json",
        }
        status, data = self._skicka(ANTHROPIC_URL, huvuden, kropp, self._tidsgrans_s)
        if len(data) > MAX_SVAR_BYTE:
            raise ModellFel("svaret är för stort")
        try:
            svar = json.loads(data)
        except ValueError:
            svar = None
        if status != 200:
            typ = ""
            if isinstance(svar, dict) and isinstance(svar.get("error"), dict):
                typ = str(svar["error"].get("type") or "")[:60]
            text = _STATUSTEXT.get(status, "leverantören svarade med ett fel")
            raise ModellFel(f"{text} (HTTP {status}{', ' + typ if typ else ''})")
        if not isinstance(svar, dict) or not isinstance(svar.get("content"), list):
            raise ModellFel("svaret har oväntad form")
        if svar.get("stop_reason") == "max_tokens":
            raise ModellFel("svaret avbröts av längdgränsen")
        if svar.get("stop_reason") == "refusal":
            raise ModellFel("modellen avböjde att svara")
        text = "".join(
            str(b.get("text", ""))
            for b in svar["content"]
            if isinstance(b, dict) and b.get("type") == "text"
        )
        if not text.strip():
            raise ModellFel("svaret saknar text")
        anv_ra = svar.get("usage")
        anv: dict[str, Any] = anv_ra if isinstance(anv_ra, dict) else {}
        return Modellsvar(
            text=text,
            tokens_in=_int(anv.get("input_tokens"))
            + _int(anv.get("cache_creation_input_tokens"))
            + _int(anv.get("cache_read_input_tokens")),
            tokens_ut=_int(anv.get("output_tokens")),
            modell=str(svar.get("model") or modell),
        )


def installning(miljo: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Serverns inställningar för AI-skrivet resonemang ur miljövariabler (se `docs/DRIFT.md`)."""
    from rapport.resonemang import STANDARD_MAX_TOKEN

    m = os.environ if miljo is None else miljo
    def tal(namn: str, forval: int) -> int:
        try:
            return int(m.get(namn, "") or forval)
        except ValueError:
            return forval

    tak = tal(MILJO_MAX_TOKEN, STANDARD_MAX_TOKEN)
    return {
        "paslagen": (m.get(MILJO_AV, "1").strip().lower() not in ("0", "av", "nej", "false")),
        "skribent": (m.get(MILJO_SKRIBENT, "") or STANDARD_SKRIBENT).strip(),
        "granskare": (m.get(MILJO_GRANSKARE, "") or STANDARD_GRANSKARE).strip(),
        "max_token": max(10_000, min(tak, 2_000_000)),
        "max_token_dag": max(10_000, tal(MILJO_MAX_TOKEN_DAG, STANDARD_MAX_TOKEN_DAG)),
    }


def klient_for(leverantor: str, nyckel: str, *, skicka: Skicka | None = None) -> AnthropicKlient:
    if leverantor != "anthropic":
        raise ModellFel(
            f"AI-skrivet resonemang finns bara för Anthropic än, inte för {leverantor}"
        )
    return AnthropicKlient(nyckel) if skicka is None else AnthropicKlient(nyckel, skicka=skicka)


__all__ = [
    "ANTHROPIC_URL",
    "LEVERANTORER",
    "STANDARD_GRANSKARE",
    "STANDARD_SKRIBENT",
    "AnthropicKlient",
    "installning",
    "klient_for",
]
