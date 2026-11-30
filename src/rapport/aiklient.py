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
import math
import os
import random
import re
import time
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
_TILLATNA_ANSTRANGNINGAR: Final[tuple[str, ...]] = ("low", "medium", "high", "xhigh", "max")
_MAX_OMFORSOK: Final = 3
_RETRY_STATUS: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504, 529})
_MAX_OUTPUT_TOKENS: Final = 128_000
_SK_ANT_RE: Final[re.Pattern[str]] = re.compile(r"sk-ant-[A-Za-z0-9_-]+")
_BEARER_RE: Final[re.Pattern[str]] = re.compile(r"(?i)\bbearer\s+\S+")
_FELTYP_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9_.-]+")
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
    500: "tillfälligt fel hos leverantören",
    502: "tillfälligt kommunikationsfel hos leverantören",
    503: "leverantörens tjänst är tillfälligt otillgänglig",
    504: "leverantören svarade inte i tid",
    529: "leverantören är överbelastad",
}


def _int(v: Any) -> int:
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _rensa_hemlighet(text: str, nyckel: str = "") -> str:
    """Tar bort API-nycklar och Bearer-token ur feltexter så inga hemligheter läcker."""
    ut = str(text or "")
    n = nyckel.strip()
    if len(n) >= 4:
        ut = ut.replace(n, "[redacted]")
    ut = _SK_ANT_RE.sub("[redacted]", ut)
    ut = _BEARER_RE.sub("Bearer [redacted]", ut)
    return ut


def _saker_feltyp(raw_typ: Any, nyckel: str) -> str:
    rensad = _rensa_hemlighet(str(raw_typ or ""), nyckel).replace("[redacted]", "redacted")
    return _FELTYP_RE.sub("", rensad)[:60]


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
        sov: Callable[[float], None] = time.sleep,
        max_omforsok: int = _MAX_OMFORSOK,
    ) -> None:
        if not nyckel or not nyckel.strip():
            raise ModellFel("nyckel saknas")
        if (
            isinstance(tidsgrans_s, bool)
            or not isinstance(tidsgrans_s, int | float)
            or not math.isfinite(float(tidsgrans_s))
            or float(tidsgrans_s) <= 0.0
        ):
            raise ModellFel("ogiltig tidsgräns")
        if anstrangning not in _TILLATNA_ANSTRANGNINGAR:
            raise ModellFel("ogiltig ansträngningsnivå")
        if isinstance(max_omforsok, bool) or not isinstance(max_omforsok, int) or max_omforsok < 1:
            raise ModellFel("ogiltigt antal omförsök")
        self._nyckel = nyckel.strip()
        self._skicka = skicka
        self._tidsgrans_s = float(tidsgrans_s)
        self._anstrangning = anstrangning
        self._sov = sov
        self._max_omforsok = max_omforsok

    def __repr__(self) -> str:  # nyckeln får aldrig hamna i en logg via repr
        return "AnthropicKlient(nyckel=…)"

    def fraga(self, *, modell: str, system: str, anvandare: str, max_tokens: int) -> Modellsvar:
        if (
            isinstance(max_tokens, bool)
            or not isinstance(max_tokens, int)
            or int(max_tokens) < 1
            or int(max_tokens) > _MAX_OUTPUT_TOKENS
        ):
            raise ModellFel("ogiltigt antal max_tokens")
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

        status = 0
        data = b""
        svar: Any = None
        for forsok in range(self._max_omforsok):
            try:
                status, data = self._skicka(ANTHROPIC_URL, huvuden, kropp, self._tidsgrans_s)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                fel = ModellFel(f"nätverksfel, {type(exc).__name__}")
                if forsok + 1 < self._max_omforsok:
                    self._sov(0.5 * (2**forsok) + random.uniform(0.0, 0.25))  # noqa: S311
                    continue
                raise fel from None
            except ModellFel as exc:
                rensat = _rensa_hemlighet(str(exc), self._nyckel)
                if rensat.startswith("nätverksfel") and forsok + 1 < self._max_omforsok:
                    self._sov(0.5 * (2**forsok) + random.uniform(0.0, 0.25))  # noqa: S311
                    continue
                raise ModellFel(rensat) from None

            if len(data) > MAX_SVAR_BYTE:
                raise ModellFel("svaret är för stort")
            try:
                svar = json.loads(data)
            except ValueError:
                svar = None
            if status == 200:
                break

            err_ra = svar.get("error") if isinstance(svar, dict) else None
            err_obj: dict[str, Any] = err_ra if isinstance(err_ra, dict) else {}
            details = err_obj.get("details")
            if (
                status == 429
                and isinstance(details, dict)
                and details.get("error_code") == "enforced_spend_limit_reached"
            ):
                raise ModellFel(
                    "leverantörens utgiftsgräns är nådd (HTTP 429, rate_limit_error)"
                )
            if status in _RETRY_STATUS and forsok + 1 < self._max_omforsok:
                self._sov(0.5 * (2**forsok) + random.uniform(0.0, 0.25))  # noqa: S311
                continue

            typ = _saker_feltyp(err_obj.get("type"), self._nyckel)
            text = _STATUSTEXT.get(status, "leverantören svarade med ett fel")
            raise ModellFel(
                _rensa_hemlighet(f"{text} (HTTP {status}{', ' + typ if typ else ''})", self._nyckel)
            )

        if not isinstance(svar, dict) or not isinstance(svar.get("content"), list):
            raise ModellFel("svaret har oväntad form")
        stopp = svar.get("stop_reason")
        if stopp == "max_tokens":
            raise ModellFel("svaret avbröts av längdgränsen")
        if stopp == "refusal":
            raise ModellFel("modellen avböjde att svara")
        if stopp == "model_context_window_exceeded":
            raise ModellFel("underlaget överskred modellens kontextgräns")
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


def las_anthropic_nyckel(konto: Any, konto_id: str | None) -> str | None:
    """Kontots krypterade nyckel hos Anthropic, eller None (ur miljön utan inloggning)."""
    if not getattr(konto, "aktiv", False):
        return os.environ.get("FLODEN_ANTHROPIC_NYCKEL", "").strip() or None
    nycklar = getattr(konto, "nycklar", None)
    if konto_id is None or nycklar is None or not getattr(nycklar, "paslagen", False):
        return None
    varden = nycklar.las(konto_id, "anthropic")
    return (varden or {}).get("nyckel") or None


def kor_ai_resonemang(
    rt: Any,
    rapport_id: str,
    *,
    konto: Any,
    konto_id: str | None,
    av: str,
    skicka: Skicka | None = None,
    max_token_kvar: int | None = None,
    har_konto_begaran: bool = True,
) -> dict[str, Any]:
    """Låser upp användarens Anthropic-nyckel, kör `rt.skriv_resonemang` och rensar hemligheter."""
    from konto.nycklar import NyckelForradFel
    from rapport.pastaende import PastaendeFel
    from rapport.resonemang import STANDARD_MAX_TOKEN, ResonemangFel

    inst = installning()
    ut: dict[str, Any] = {"begard": True, "status": "mall", "kapitel": [], "orsak": None}
    nyckel_rens = ""
    try:
        if not har_konto_begaran:
            raise ResonemangFel("servern startades om innan texten hann skrivas")
        if not inst["paslagen"]:
            raise ResonemangFel("AI-skriven löptext är avstängd på servern.")
        nyckel = las_anthropic_nyckel(konto, konto_id)
        if nyckel is None:
            raise ResonemangFel("det finns ingen sparad nyckel för Anthropic")
        nyckel_rens = nyckel
        klient = klient_for("anthropic", nyckel, skicka=skicka)
        del nyckel
        if max_token_kvar is not None and max_token_kvar <= 0:
            raise ResonemangFel("dygnets tak för AI-anrop på servern är nått; försök i morgon")
        bas_tak = int(inst["max_token"])
        r_obj = rt.hamta(rapport_id)
        if (
            getattr(r_obj, "amne", None) == "samlad"
            and bas_tak == STANDARD_MAX_TOKEN
            and not os.environ.get(MILJO_MAX_TOKEN, "").strip()
        ):
            bas_tak = STANDARD_MAX_TOKEN * 3
        eff_tak = bas_tak if max_token_kvar is None else min(bas_tak, max_token_kvar)
        svar = rt.skriv_resonemang(
            rapport_id,
            klient,
            skribent=inst["skribent"],
            granskare=inst["granskare"],
            max_token=eff_tak,
            av=av,
        )
    except (ResonemangFel, ModellFel, PastaendeFel) as exc:
        ut["orsak"] = _rensa_hemlighet(str(exc), nyckel_rens)[:300]
        return ut
    except NyckelForradFel as exc:
        ut["orsak"] = _rensa_hemlighet(exc.text, nyckel_rens)[:300]
        return ut
    except Exception as exc:  # noqa: BLE001 - faller tillbaka till mallen utan att läcka hemligheter
        ut["orsak"] = _rensa_hemlighet(
            f"oväntat fel vid AI-skrivning ({type(exc).__name__})", nyckel_rens
        )[:300]
        return ut
    else:
        ut.update(
            status="skrivet" if svar["status"] == "skrivet" else "mall",
            kapitel=list(svar["kapitel"]),
            avvisade={
                k: _rensa_hemlighet(str(v), nyckel_rens)[:300]
                for k, v in svar["avvisade"].items()
            },
            skribent=svar["skribent"],
            granskare=svar["granskare"],
            tokens=svar["tokens"],
        )
        if svar["status"] != "skrivet":
            fel = svar.get("fel") or list(svar["avvisade"].values())
            orsak = "; ".join(_rensa_hemlighet(str(f), nyckel_rens) for f in fel[:3])[:300]
            ut["orsak"] = orsak or "texten klarade inte kontrollen"
        return ut
    finally:
        nyckel_rens = ""


__all__ = [
    "ANTHROPIC_URL",
    "LEVERANTORER",
    "STANDARD_GRANSKARE",
    "STANDARD_SKRIBENT",
    "AnthropicKlient",
    "installning",
    "klient_for",
    "kor_ai_resonemang",
    "las_anthropic_nyckel",
]
