# SPDX-License-Identifier: GPL-3.0-or-later
"""Arbetare vid behov (S5k): starta och radera en beräkningsserver hos Hetzner Cloud med budget.

Mönstret är O-Tids geo-server (`docs/ARKITEKTUR-DRIFT.md` avsnitt 4–5, beslut 2026-11-22 och
2026-12-04): när jobb av arbetarens klass väntar i jobbkön (`drift.jobbko`) och ingen arbetare finns
startas en server; den raderas efter tomgång, vid högsta livslängd eller när månadstaket är nått.

Säkerhet och kostnad, fail-closed:

- **Token:** Hetzner-token läses bara ur miljön (`FLODEN_HETZNER_TOKEN`). Den lagras privat i
  klienten, skrivs aldrig i loggar, fel, svar eller `repr`, och felmeddelanden tvättas mot den.
- **Budget:** månadstak i euro (`FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD`, förval 10). Pris per timme
  läses ur leverantörens svar (`GET /pricing`, bruttopris inklusive moms, uppåt avrundat till hela
  mikro-euro) och bokförs i kostnadsboken (`JobbKo.bokfor_serverenhet`) per påbörjad
  faktureringsenhet. Start nekas om priset inte går att läsa, eller om månadens bokförda kostnad
  plus körningens värsta fall (högsta livslängd plus en enhet) överskrider taket. Larm vid
  50/80/100 %; vid 100 % startas inget nytt och servern raderas när pågående jobb är klart.
- **Dataklass:** bara jobb vars alla `dataklass`-fält är öppna (`oppet`, eller batchens `oppen`)
  räknas som arbetarjobb, och arbetaren får bara leasa sådana (`far_skickas_till_molnarbetare`).
  Saknad dataklass räknas som stängd. S3-nyckeln lämnar aldrig basservern (cloud-init innehåller
  ingen nyckel).
- **Högst en arbetare per klass:** registret i jobbköns databas har ett unikt index över levande
  servrar, och varje varv tar ett fillås.
- **Omstart:** tillståndet härleds ur leverantörens serverlista (etiketter), registret och kön, inte
  ur processens minne. Märkta servrar utan levande registerrad är föräldralösa och raderas.

Modulen gör inga anrop själv förrän `kor_ett_varv` körs med en riktig klient; den är inte inkopplad
i webbserverns körväg.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any, Final, Literal, Protocol

from drift.jobbko import JobbKo, JobbPost

_logg = logging.getLogger(__name__)

HETZNER_API: Final[str] = "https://api.hetzner.cloud/v1"
TOKEN_ENV: Final[str] = "FLODEN_HETZNER_TOKEN"
MIKRO_PER_EUR: Final[int] = 1_000_000

ETIKETT_ROLL: Final[str] = "floden-roll"
ETIKETT_ROLL_VARDE: Final[str] = "arbetare"
ETIKETT_INSTANS: Final[str] = "floden-instans"
ETIKETT_KLASS: Final[str] = "floden-klass"
ETIKETT_PRIS: Final[str] = "floden-pris-mikroeur"

OPPNA_DATAKLASSER: Final[frozenset[str]] = frozenset({"oppet", "oppen"})
LEVANDE_STATUSAR: Final[tuple[str, ...]] = ("startar", "aktiv")
_STARTAR_TIDSGRANS_S: Final[float] = 900.0
_NYSS_RADERAD_S: Final[float] = 600.0
"""Hetzner raderar asynkront; en server vi just raderat kan synas i listan en stund till."""

_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9\-]{0,40}$")
_AVBILDNING_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@\-]{0,200}$")
_BEARER_RE: Final[re.Pattern[str]] = re.compile(r"(?i)bearer\s+\S+")

BUDGET_NYCKEL: Final[str] = "alla"
"""Taket gäller alla arbetare tillsammans (Joels beslut 2026-12-04); larm och summa använder den."""

LarmNiva = Literal["50%", "80%", "100%"]
_LARMNIVAER: Final[tuple[tuple[int, LarmNiva], ...]] = ((50, "50%"), (80, "80%"), (100, "100%"))


class ArbetarserverFel(Exception):
    """Konfigurations- eller körfel för arbetare vid behov (meddelandet är tvättat från token)."""


class PrisOkantFel(ArbetarserverFel):
    """Priset kunde inte läsas ur leverantörens svar; start nekas (fail-closed)."""


class MolnFel(ArbetarserverFel):
    """Fel från molnleverantörens API (tvättat från token)."""

    def __init__(self, meddelande: str, *, status_kod: int | None = None) -> None:
        super().__init__(meddelande)
        self.status_kod = status_kod


# --------------------------------------------------------------------------------------------
# Token och tvätt av text
# --------------------------------------------------------------------------------------------


def las_token(miljo: Mapping[str, str] | None = None) -> str | None:
    """Läser Hetzner-token ur miljön (`FLODEN_HETZNER_TOKEN`), annars `None`. Loggas aldrig."""
    env = os.environ if miljo is None else miljo
    varde = env.get(TOKEN_ENV, "").strip()
    return varde or None


def tvatta(text: str, *hemligheter: str | None) -> str:
    """Tar bort hemligheter och `Bearer …` ur en text innan den loggas eller visas."""
    ren = str(text)
    for h in hemligheter:
        if h:
            ren = ren.replace(h, "[redakterad]")
    ren = _BEARER_RE.sub("Bearer [redakterad]", ren)
    return " ".join(ren.split())[:500]


def bygg_tidsbegransad_arbetartoken(
    hemlighet: str,
    arbetare_id: str,
    giltig_s: int | float,
    *,
    nu: float | None = None,
) -> str:
    """Skapar en tids- och arbetarbunden HMAC-SHA256-token `v1.<arbetare_id>.<exp_utc>.<hmac>`."""
    if not isinstance(hemlighet, str) or not hemlighet.strip():
        raise ArbetarserverFel("Arbetarhemlighet saknas för token-signering.")
    if not isinstance(arbetare_id, str) or not re.match(
        r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$", arbetare_id
    ):
        raise ArbetarserverFel(f"Ogiltigt arbetare_id för token: {arbetare_id!r}.")
    giltig_f = float(giltig_s)
    if not math.isfinite(giltig_f) or giltig_f <= 0.0:
        raise ArbetarserverFel(f"giltig_s måste vara ändligt och > 0, fick {giltig_s!r}.")
    tid = time.time() if nu is None else float(nu)
    exp_utc = int(math.ceil(tid + giltig_f))
    meddelande = f"v1.{arbetare_id}.{exp_utc}".encode()
    sig = hmac.new(hemlighet.strip().encode("utf-8"), meddelande, hashlib.sha256).hexdigest()
    return f"v1.{arbetare_id}.{exp_utc}.{sig}"


# --------------------------------------------------------------------------------------------
# Dataklass-spärren
# --------------------------------------------------------------------------------------------


def _alla_dataklasser(obj: Any) -> Iterator[Any]:
    if isinstance(obj, Mapping):
        for nyckel, varde in obj.items():
            if nyckel == "dataklass":
                yield varde
            yield from _alla_dataklasser(varde)
    elif isinstance(obj, list | tuple):
        for element in obj:
            yield from _alla_dataklasser(element)


def _har_stangd_markering(obj: Any) -> bool:
    if isinstance(obj, Mapping):
        for nyckel, varde in obj.items():
            if nyckel == "stangd_baskarta" and bool(varde):
                return True
            if _har_stangd_markering(varde):
                return True
    elif isinstance(obj, list | tuple):
        return any(_har_stangd_markering(e) for e in obj)
    return False


def dataklass_sparr_orsak(nyttolast: Mapping[str, Any]) -> str | None:
    """`None` om jobbet får gå till en molnarbetare, annars orsaken till att det spärras.

    Fail-closed: nyttolasten måste ha `dataklass` på toppnivå, och varje `dataklass` i hela
    nyttolasten (t.ex. per underlag) måste vara öppen (`oppet` eller `oppen`). En markering
    `stangd_baskarta` (t.ex. Stockholms 3D-baskarta) spärrar alltid.
    """
    if "dataklass" not in nyttolast:
        return "dataklass saknas (räknas som stängd)"
    for varde in _alla_dataklasser(nyttolast):
        norm = str(varde).strip().lower() if isinstance(varde, str) else None
        if norm not in OPPNA_DATAKLASSER:
            return f"dataklass {varde!r} är inte öppen"
    if _har_stangd_markering(nyttolast):
        return "underlaget är markerat stangd_baskarta"
    return None


def far_skickas_till_molnarbetare(jobb: JobbPost) -> bool:
    """Spärren för molnarbetare: bara jobb med öppna data (se `dataklass_sparr_orsak`)."""
    return dataklass_sparr_orsak(jobb.nyttolast) is None


# --------------------------------------------------------------------------------------------
# Konfiguration
# --------------------------------------------------------------------------------------------


def _env_bool(env: Mapping[str, str], namn: str, forval: bool) -> bool:
    raa = env.get(namn, "").strip().lower()
    if not raa:
        return forval
    if raa in {"1", "ja", "true", "on", "pa"}:
        return True
    if raa in {"0", "nej", "false", "off", "av"}:
        return False
    raise ArbetarserverFel(f"{namn} måste vara 0 eller 1, fick {raa!r}.")


def _env_tal(env: Mapping[str, str], namn: str, forval: float, *, minst: float) -> float:
    raa = env.get(namn, "").strip()
    if not raa:
        return forval
    try:
        varde = float(raa.replace(",", "."))
    except ValueError as exc:
        raise ArbetarserverFel(f"{namn} måste vara ett tal, fick {raa!r}.") from exc
    if not math.isfinite(varde) or varde < minst:
        raise ArbetarserverFel(f"{namn} måste vara ett ändligt tal >= {minst}, fick {raa!r}.")
    return varde


def _env_id(env: Mapping[str, str], namn: str, forval: str) -> str:
    varde = env.get(namn, "").strip() or forval
    if not _ID_RE.match(varde):
        raise ArbetarserverFel(
            f"{namn} får bara innehålla a–z, 0–9 och bindestreck (max 41 tecken), fick {varde!r}."
        )
    return varde


@dataclass(frozen=True)
class ArbetarserverKonfig:
    """Inställningar för arbetare vid behov (alla ur miljön, se `docs/DRIFT.md`)."""

    aktiv: bool = False
    budget_eur_per_manad: float = 10.0
    klass: str = "liten"
    servertyp: str = "cx43"
    plats: str = "nbg1"
    os_avbildning: str = "docker-ce"
    container: str = "ghcr.io/joelberring/floden:main"
    ipv4: bool = True
    ssh_nyckel: str | None = None
    instans: str = "prod"
    tomgang_s: float = 600.0
    max_livslangd_s: float = 3 * 3600.0
    max_starter_per_timme: int = 3
    jobbtyper: tuple[str, ...] = ("2d", "lbm", "batch")
    krav_godkannande: bool = True
    uppstart_s: float = 300.0
    standard_jobbtid_s: float = 1800.0
    forsta_jobb_s: float = 900.0
    sparr_s: float = 24 * 3600.0
    avstangning_marginal_s: float = 900.0
    server_url: str | None = None
    arbetare_api_token_env: str = "FLODEN_ARBETARE_API_TOKEN"

    @property
    def budget_mikroeur(self) -> int:
        return int(round(self.budget_eur_per_manad * MIKRO_PER_EUR))

    def etiketter(self) -> dict[str, str]:
        return {
            ETIKETT_ROLL: ETIKETT_ROLL_VARDE,
            ETIKETT_INSTANS: self.instans,
            ETIKETT_KLASS: self.klass,
        }

    def till_dict(self) -> dict[str, Any]:
        return {
            "aktiv": self.aktiv,
            "budget_eur_per_manad": self.budget_eur_per_manad,
            "klass": self.klass,
            "servertyp": self.servertyp,
            "plats": self.plats,
            "os_avbildning": self.os_avbildning,
            "container": self.container,
            "ipv4": self.ipv4,
            "ssh_nyckel_satt": self.ssh_nyckel is not None,
            "instans": self.instans,
            "tomgang_min": round(self.tomgang_s / 60.0, 2),
            "max_livslangd_h": round(self.max_livslangd_s / 3600.0, 3),
            "max_starter_per_timme": self.max_starter_per_timme,
            "jobbtyper": list(self.jobbtyper),
            "krav_godkannande": self.krav_godkannande,
            "forsta_jobb_min": round(self.forsta_jobb_s / 60.0, 2),
            "sparr_timmar": round(self.sparr_s / 3600.0, 3),
            "server_url": self.server_url,
        }


def ar_var_server(server: MolnServer, konfig: ArbetarserverKonfig) -> bool:
    """Klientsidig kontroll: servern bär alla tre etiketterna med våra värden.

    Görs oavsett vad listanropet returnerar, så en leverantör som ignorerar `label_selector`
    aldrig kan få styrningen att bokföra eller radera en främmande server.
    """
    return all(server.etiketter.get(k) == v for k, v in konfig.etiketter().items())


def tolka_pris_etikett(varde: str | None) -> int | None:
    """Priset i etiketten (mikro-euro per enhet) eller `None`; bara ASCII-siffror godtas."""
    if not varde or len(varde) > 12 or not re.fullmatch(r"[0-9]+", varde, flags=re.ASCII):
        return None
    return int(varde)


def las_arbetarserver_konfig(miljo: Mapping[str, str] | None = None) -> ArbetarserverKonfig:
    """Läser konfigurationen ur miljön. Ogiltiga värden ger fel, inte tysta förval."""
    env = os.environ if miljo is None else miljo
    avbildning = env.get("FLODEN_ARBETARE_CONTAINER", "").strip()
    if not avbildning:
        bild = env.get("FLODEN_IMAGE", "").strip() or "ghcr.io/joelberring/floden"
        tagg = env.get("FLODEN_TAG", "").strip() or "main"
        avbildning = f"{bild}:{tagg}"
    if not _AVBILDNING_RE.match(avbildning):
        raise ArbetarserverFel("FLODEN_ARBETARE_CONTAINER har otillåtna tecken.")
    typer_raa = env.get("FLODEN_ARBETARE_JOBBTYPER", "").strip()
    jobbtyper = (
        tuple(t.strip() for t in typer_raa.split(",") if t.strip()) if typer_raa else None
    )
    if jobbtyper is not None:
        from drift.jobbko import TILLATNA_JOBBTYPER

        for t in jobbtyper:
            if t not in TILLATNA_JOBBTYPER:
                raise ArbetarserverFel(f"Okänd jobbtyp {t!r} i FLODEN_ARBETARE_JOBBTYPER.")
    ssh = env.get("FLODEN_ARBETARE_SSH_NYCKEL", "").strip() or None
    if ssh is not None and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$", ssh):
        raise ArbetarserverFel("FLODEN_ARBETARE_SSH_NYCKEL har otillåtna tecken.")
    starter = _env_tal(env, "FLODEN_ARBETARE_MAX_STARTER_PER_TIMME", 3, minst=0)
    server_url_raw = env.get("FLODEN_ARBETARE_SERVER_URL", "").strip()
    if not server_url_raw:
        domain = env.get("FLODEN_DOMAIN", "").strip()
        if domain and domain not in {"localhost", "127.0.0.1", "::1"}:
            server_url_raw = f"https://{domain}"
    server_url: str | None = None
    if server_url_raw:
        if any(ch.isspace() for ch in server_url_raw):
            raise ArbetarserverFel("FLODEN_ARBETARE_SERVER_URL får inte innehålla blanktecken.")
        parsed = urllib.parse.urlsplit(server_url_raw)
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            raise ArbetarserverFel(
                "FLODEN_ARBETARE_SERVER_URL måste vara en giltig https://-adress."
            )
        server_url = server_url_raw.rstrip("/")
    return ArbetarserverKonfig(
        aktiv=_env_bool(env, "FLODEN_ARBETARE_AKTIV", False),
        budget_eur_per_manad=_env_tal(env, "FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD", 10.0, minst=0),
        klass=_env_id(env, "FLODEN_ARBETARE_KLASS", "liten"),
        servertyp=_env_id(env, "FLODEN_ARBETARE_SERVERTYP", "cx43"),
        plats=_env_id(env, "FLODEN_ARBETARE_PLATS", "nbg1"),
        os_avbildning=_env_id(env, "FLODEN_ARBETARE_AVBILDNING", "docker-ce"),
        container=avbildning,
        ipv4=_env_bool(env, "FLODEN_ARBETARE_IPV4", True),
        ssh_nyckel=ssh,
        instans=_env_id(env, "FLODEN_ARBETARE_INSTANS", "prod"),
        tomgang_s=60.0 * _env_tal(env, "FLODEN_ARBETARE_TOMGANG_MIN", 10.0, minst=1.0),
        max_livslangd_s=3600.0 * _env_tal(env, "FLODEN_ARBETARE_MAX_TIMMAR", 3.0, minst=0.25),
        max_starter_per_timme=int(starter),
        jobbtyper=jobbtyper if jobbtyper else ("2d", "lbm", "batch"),
        krav_godkannande=_env_bool(env, "FLODEN_ARBETARE_KRAV_GODKANNANDE", True),
        forsta_jobb_s=60.0 * _env_tal(env, "FLODEN_ARBETARE_FORSTA_JOBB_MIN", 15.0, minst=1.0),
        sparr_s=3600.0 * _env_tal(env, "FLODEN_ARBETARE_SPARR_TIMMAR", 24.0, minst=0.1),
        server_url=server_url,
    )


# --------------------------------------------------------------------------------------------
# Molnklienten (gränssnitt + Hetzner)
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Pris:
    """Pris per faktureringsenhet ur leverantörens svar (mikro-euro, uppåt avrundat)."""

    mikroeur_per_enhet: int
    enhet_s: int
    server_mikroeur: int
    ipv4_mikroeur: int
    kalla: str

    @property
    def eur_per_enhet(self) -> float:
        return self.mikroeur_per_enhet / MIKRO_PER_EUR


@dataclass(frozen=True)
class MolnServer:
    """En server i leverantörens lista (bara det styrningen behöver)."""

    server_id: int
    namn: str
    skapad_utc: float
    etiketter: Mapping[str, str]
    status: str = "okand"


@dataclass(frozen=True)
class SkapaBegaran:
    namn: str
    servertyp: str
    plats: str
    os_avbildning: str
    etiketter: Mapping[str, str]
    user_data: str
    ipv4: bool
    ssh_nyckel: str | None = None


class MolnKlient(Protocol):
    """Det styrningen behöver av en molnleverantör; bytbar mot en falsk klient i tester."""

    def las_pris(self, servertyp: str, plats: str, *, ipv4: bool) -> Pris: ...

    def lista_servrar(self, etiketter: Mapping[str, str]) -> list[MolnServer]: ...

    def skapa_server(self, begaran: SkapaBegaran) -> MolnServer: ...

    def radera_server(self, server_id: int) -> None: ...


def _decimal_till_mikro(varde: Any) -> int:
    try:
        d = Decimal(str(varde))
    except (InvalidOperation, ValueError) as exc:
        raise PrisOkantFel(f"Priset {varde!r} är inte ett tal.") from exc
    if not d.is_finite() or d < 0:
        raise PrisOkantFel(f"Priset {varde!r} är ogiltigt.")
    return int((d * MIKRO_PER_EUR).to_integral_value(rounding=ROUND_CEILING))


def _pris_for_plats(priser: Any, plats: str, vad: str) -> int:
    if not isinstance(priser, list):
        raise PrisOkantFel(f"Svaret saknar prislista för {vad}.")
    for p in priser:
        if isinstance(p, Mapping) and p.get("location") == plats:
            timpris = p.get("price_hourly")
            if not isinstance(timpris, Mapping) or "gross" not in timpris:
                raise PrisOkantFel(f"Svaret saknar timpris (brutto) för {vad} i {plats}.")
            return _decimal_till_mikro(timpris["gross"])
    raise PrisOkantFel(f"Inget pris för {vad} i {plats}.")


def tolka_hetzner_pris(svar: Mapping[str, Any], servertyp: str, plats: str, *, ipv4: bool) -> Pris:
    """Tolkar `GET /pricing`: bruttotimpris för servertypen (och primär IPv4) på platsen."""
    pricing = svar.get("pricing")
    if not isinstance(pricing, Mapping):
        raise PrisOkantFel("Svaret saknar 'pricing'.")
    if pricing.get("currency") != "EUR":
        raise PrisOkantFel(f"Oväntad valuta {pricing.get('currency')!r} (väntade EUR).")
    server_mikro: int | None = None
    for st in pricing.get("server_types") or []:
        if isinstance(st, Mapping) and st.get("name") == servertyp:
            server_mikro = _pris_for_plats(st.get("prices"), plats, f"servertypen {servertyp}")
            break
    if server_mikro is None:
        raise PrisOkantFel(f"Servertypen {servertyp!r} finns inte i prislistan.")
    ipv4_mikro = 0
    if ipv4:
        hittad = False
        for ip in pricing.get("primary_ips") or []:
            if isinstance(ip, Mapping) and ip.get("type") == "ipv4":
                ipv4_mikro = _pris_for_plats(ip.get("prices"), plats, "primär IPv4")
                hittad = True
                break
        if not hittad:
            raise PrisOkantFel("Prislistan saknar primär IPv4.")
    if server_mikro <= 0:
        raise PrisOkantFel("Timpriset är 0, vilket inte är rimligt; start nekas.")
    return Pris(
        mikroeur_per_enhet=server_mikro + ipv4_mikro,
        enhet_s=3600,
        server_mikroeur=server_mikro,
        ipv4_mikroeur=ipv4_mikro,
        kalla="hetzner GET /pricing (price_hourly.gross)",
    )


def _tolka_tid(varde: Any) -> float:
    if not isinstance(varde, str):
        raise MolnFel("Servern saknar skapad-tid i svaret.")
    try:
        dt = datetime.fromisoformat(varde.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MolnFel(f"Ogiltig skapad-tid {varde!r}.") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _tolka_server(raa: Any) -> MolnServer:
    if not isinstance(raa, Mapping):
        raise MolnFel("Oväntat serverobjekt i svaret.")
    etiketter = raa.get("labels") or {}
    return MolnServer(
        server_id=int(raa["id"]),
        namn=str(raa["name"]),
        skapad_utc=_tolka_tid(raa.get("created")),
        etiketter={str(k): str(v) for k, v in dict(etiketter).items()},
        status=str(raa.get("status", "okand")),
    )


Oppnare = Callable[[urllib.request.Request, float], Any]


def _standard_oppnare(begaran: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(begaran, timeout=timeout)  # noqa: S310 - fast https-adress


class HetznerKlient:
    """Tunn klient mot Hetzner Cloud API v1 (standardbiblioteket, inga beroenden).

    Token hålls privat och skrivs aldrig ut; `repr` visar den inte. Basadressen är fast så att
    token aldrig kan skickas till en annan värd.
    """

    def __init__(
        self,
        token: str,
        *,
        timeout_s: float = 30.0,
        oppnare: Oppnare | None = None,
    ) -> None:
        if not token or not isinstance(token, str):
            raise ArbetarserverFel(f"{TOKEN_ENV} saknas.")
        self.__token = token
        self._timeout_s = float(timeout_s)
        self._oppnare: Oppnare = oppnare if oppnare is not None else _standard_oppnare

    def __repr__(self) -> str:
        return "HetznerKlient(token=[redakterad])"

    def _anropa(
        self,
        metod: str,
        sokvag: str,
        *,
        fraga: Mapping[str, str] | None = None,
        kropp: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{HETZNER_API}{sokvag}"
        if fraga:
            url = f"{url}?{urllib.parse.urlencode(dict(fraga))}"
        data = None if kropp is None else json.dumps(dict(kropp)).encode("utf-8")
        begaran = urllib.request.Request(url, data=data, method=metod)
        begaran.add_header("Authorization", f"Bearer {self.__token}")
        begaran.add_header("Accept", "application/json")
        if data is not None:
            begaran.add_header("Content-Type", "application/json")
        try:
            with self._oppnare(begaran, self._timeout_s) as svar:
                raa = svar.read()
        except urllib.error.HTTPError as exc:
            kod = "okänt"
            meddelande = ""
            with contextlib.suppress(Exception):
                fel = json.loads(exc.read(4096).decode("utf-8", "replace")).get("error", {})
                kod = str(fel.get("code", kod))
                meddelande = str(fel.get("message", ""))
            raise MolnFel(
                tvatta(
                    f"Hetzner svarade {exc.code} på {metod} {sokvag}: {kod} {meddelande}",
                    self.__token,
                ),
                status_kod=int(exc.code),
            ) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            orsak = getattr(exc, "reason", exc)
            raise MolnFel(
                tvatta(f"Kunde inte nå Hetzner ({metod} {sokvag}): {orsak}", self.__token)
            ) from None
        if not raa:
            return {}
        try:
            tolkat = json.loads(raa.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise MolnFel(f"Hetzner gav ogiltig JSON på {metod} {sokvag}.") from None
        if not isinstance(tolkat, dict):
            raise MolnFel(f"Hetzner gav oväntat svar på {metod} {sokvag}.")
        return tolkat

    def las_pris(self, servertyp: str, plats: str, *, ipv4: bool) -> Pris:
        try:
            svar = self._anropa("GET", "/pricing")
        except MolnFel as exc:
            raise PrisOkantFel(f"Priset kunde inte läsas: {exc}") from None
        return tolka_hetzner_pris(svar, servertyp, plats, ipv4=ipv4)

    def lista_servrar(self, etiketter: Mapping[str, str]) -> list[MolnServer]:
        valjare = ",".join(f"{k}=={v}" for k, v in sorted(etiketter.items()))
        servrar: list[MolnServer] = []
        sida: int | None = 1
        while sida is not None:
            svar = self._anropa(
                "GET",
                "/servers",
                fraga={"label_selector": valjare, "page": str(sida), "per_page": "50"},
            )
            for raa in svar.get("servers") or []:
                servrar.append(_tolka_server(raa))
            nasta = ((svar.get("meta") or {}).get("pagination") or {}).get("next_page")
            sida = int(nasta) if isinstance(nasta, int) and nasta > (sida or 0) else None
        return servrar

    def skapa_server(self, begaran: SkapaBegaran) -> MolnServer:
        kropp: dict[str, Any] = {
            "name": begaran.namn,
            "server_type": begaran.servertyp,
            "location": begaran.plats,
            "image": begaran.os_avbildning,
            "labels": dict(begaran.etiketter),
            "user_data": begaran.user_data,
            "start_after_create": True,
            "public_net": {"enable_ipv4": begaran.ipv4, "enable_ipv6": True},
        }
        if begaran.ssh_nyckel:
            kropp["ssh_keys"] = [begaran.ssh_nyckel]
        svar = self._anropa("POST", "/servers", kropp=kropp)
        # Svaret kan innehålla `root_password` (utan SSH-nyckel); det läses aldrig och sparas inte.
        return _tolka_server(svar.get("server"))

    def radera_server(self, server_id: int) -> None:
        try:
            self._anropa("DELETE", f"/servers/{int(server_id)}")
        except MolnFel as exc:
            if exc.status_kod == 404:  # redan raderad: målet är nått
                return
            raise


# --------------------------------------------------------------------------------------------
# Registret (i jobbköns databas, schema v2)
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RegisterRad:
    namn: str
    klass: str
    server_id: int | None
    status: str
    skapad_utc: float
    pris_mikroeur_per_enhet: int | None
    enhet_s: int
    senast_aktiv_utc: float
    avslutad_utc: float | None
    orsak: str | None

    def till_dict(self) -> dict[str, Any]:
        return {
            "namn": self.namn,
            "klass": self.klass,
            "server_id": self.server_id,
            "status": self.status,
            "skapad_utc": _iso(self.skapad_utc),
            "pris_eur_per_enhet": (
                None
                if self.pris_mikroeur_per_enhet is None
                else self.pris_mikroeur_per_enhet / MIKRO_PER_EUR
            ),
            "senast_aktiv_utc": _iso(self.senast_aktiv_utc),
            "avslutad_utc": None if self.avslutad_utc is None else _iso(self.avslutad_utc),
            "orsak": self.orsak,
        }


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _manad(t: float) -> str:
    return datetime.fromtimestamp(t, tz=UTC).strftime("%Y-%m")


def _rad(r: sqlite3.Row) -> RegisterRad:
    return RegisterRad(
        namn=str(r["namn"]),
        klass=str(r["klass"]),
        server_id=None if r["server_id"] is None else int(r["server_id"]),
        status=str(r["status"]),
        skapad_utc=float(r["skapad_utc"]),
        pris_mikroeur_per_enhet=(
            None if r["pris_mikroeur_per_enhet"] is None else int(r["pris_mikroeur_per_enhet"])
        ),
        enhet_s=int(r["enhet_s"]),
        senast_aktiv_utc=float(r["senast_aktiv_utc"]),
        avslutad_utc=None if r["avslutad_utc"] is None else float(r["avslutad_utc"]),
        orsak=None if r["orsak"] is None else str(r["orsak"]),
    )


class StartUpptagenFel(ArbetarserverFel):
    """En annan arbetare av samma klass är redan levande (dubbelstart förhindrad)."""


class ArbetarRegister:
    """Registret över arbetarservrar, larm och godkännanden i jobbköns SQLite-databas."""

    def __init__(self, ko: JobbKo) -> None:
        self.ko = ko

    def lista(self, *, klass: str | None = None, bara_levande: bool = False) -> list[RegisterRad]:
        villkor: list[str] = []
        param: list[Any] = []
        if klass is not None:
            villkor.append("klass = ?")
            param.append(klass)
        if bara_levande:
            villkor.append("status IN ('startar', 'aktiv')")
        where = f"WHERE {' AND '.join(villkor)}" if villkor else ""
        with self.ko._lasning() as conn:
            rader = conn.execute(
                f"SELECT * FROM arbetarserver {where} ORDER BY skapad_utc ASC", param
            ).fetchall()
        return [_rad(r) for r in rader]

    def hamta(self, namn: str) -> RegisterRad | None:
        with self.ko._lasning() as conn:
            r = conn.execute("SELECT * FROM arbetarserver WHERE namn = ?", (namn,)).fetchone()
        return None if r is None else _rad(r)

    def starter_sedan(self, klass: str, sedan_utc: float) -> int:
        with self.ko._lasning() as conn:
            r = conn.execute(
                "SELECT COUNT(*) FROM arbetarserver WHERE klass = ? AND skapad_utc >= ?",
                (klass, sedan_utc),
            ).fetchone()
        return int(r[0])

    def reservera_start(
        self,
        namn: str,
        klass: str,
        pris: Pris,
        nu: float,
        *,
        godkannande_id: str | None,
    ) -> None:
        """Skriver raden `startar` före API-anropet; unikt index stoppar en andra levande server."""
        try:
            with self.ko._transaktion() as conn:
                conn.execute(
                    """
                    INSERT INTO arbetarserver (
                        namn, klass, server_id, status, skapad_utc, pris_mikroeur_per_enhet,
                        enhet_s, senast_aktiv_utc, avslutad_utc, orsak
                    ) VALUES (?, ?, NULL, 'startar', ?, ?, ?, ?, NULL, NULL)
                    """,
                    (namn, klass, nu, pris.mikroeur_per_enhet, pris.enhet_s, nu),
                )
                if godkannande_id is not None:
                    cur = conn.execute(
                        """
                        UPDATE arbetargodkannande SET forbrukad_utc = ?, server_namn = ?
                        WHERE id = ? AND forbrukad_utc IS NULL AND giltig_till_utc > ?
                        """,
                        (nu, namn, godkannande_id, nu),
                    )
                    if cur.rowcount != 1:
                        raise ArbetarserverFel("Godkännandet är förbrukat eller har gått ut.")
        except sqlite3.IntegrityError as exc:
            raise StartUpptagenFel(
                f"En arbetare av klassen {klass!r} är redan levande; ingen dubbelstart."
            ) from exc

    def satt_aktiv(self, namn: str, server: MolnServer) -> None:
        with self.ko._transaktion() as conn:
            conn.execute(
                """
                UPDATE arbetarserver SET status = 'aktiv', server_id = ?, skapad_utc = ?
                WHERE namn = ? AND status = 'startar'
                """,
                (server.server_id, server.skapad_utc, namn),
            )

    def markera_aktivitet(self, namn: str, nu: float) -> None:
        with self.ko._transaktion() as conn:
            conn.execute(
                "UPDATE arbetarserver SET senast_aktiv_utc = MAX(senast_aktiv_utc, ?) "
                "WHERE namn = ?",
                (nu, namn),
            )

    def avsluta(self, namn: str, status: str, orsak: str, nu: float) -> None:
        if status not in ("raderad", "misslyckad"):
            raise ArbetarserverFel(f"Ogiltig slutstatus {status!r}.")
        with self.ko._transaktion() as conn:
            conn.execute(
                """
                UPDATE arbetarserver SET status = ?, orsak = ?, avslutad_utc = ?
                WHERE namn = ? AND status IN ('startar', 'aktiv')
                """,
                (status, orsak[:300], nu, namn),
            )

    def senaste_jobbaktivitet(self, arbetare_id: str) -> float | None:
        with self.ko._lasning() as conn:
            r = conn.execute(
                """
                SELECT MAX(COALESCE(avslutad_utc, startad_utc)) FROM jobb WHERE arbetare_id = ?
                """,
                (arbetare_id,),
            ).fetchone()
        return None if r is None or r[0] is None else float(r[0])

    def utlosta_larm(self, ar_manad: str, klass: str) -> set[str]:
        with self.ko._lasning() as conn:
            rader = conn.execute(
                "SELECT niva FROM arbetarlarm WHERE ar_manad = ? AND klass = ?",
                (ar_manad, klass),
            ).fetchall()
        return {str(r[0]) for r in rader}

    def utlos_larm(self, ar_manad: str, klass: str, niva: str, nu: float) -> bool:
        with self.ko._transaktion() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO arbetarlarm (ar_manad, klass, niva, utlost_utc)
                VALUES (?, ?, ?, ?)
                """,
                (ar_manad, klass, niva, nu),
            )
            return cur.rowcount == 1

    def sparr(self, klass: str, nu: float) -> tuple[float, str, float] | None:
        """Gällande spärr mot nya starter: (satt, orsak, släpper), eller `None` (även utgången)."""
        with self.ko._lasning() as conn:
            r = conn.execute(
                "SELECT satt_utc, orsak, slapper_utc FROM arbetarsparr WHERE klass = ?", (klass,)
            ).fetchone()
        if r is None or float(r[2]) <= nu:
            return None
        return float(r[0]), str(r[1]), float(r[2])

    def satt_sparr(self, klass: str, orsak: str, nu: float, slapper_utc: float) -> None:
        """Sätter spärren (en utgången spärr ersätts; en gällande lämnas orörd)."""
        with self.ko._transaktion() as conn:
            conn.execute(
                """
                INSERT INTO arbetarsparr (klass, satt_utc, slapper_utc, orsak) VALUES (?, ?, ?, ?)
                ON CONFLICT (klass) DO UPDATE SET
                    satt_utc = excluded.satt_utc,
                    slapper_utc = excluded.slapper_utc,
                    orsak = excluded.orsak
                WHERE arbetarsparr.slapper_utc <= excluded.satt_utc
                """,
                (klass, nu, slapper_utc, orsak[:300]),
            )

    def aterstall_sparr(self, klass: str, nu: float) -> bool:
        with self.ko._transaktion() as conn:
            cur = conn.execute("DELETE FROM arbetarsparr WHERE klass = ?", (klass,))
            fanns = cur.rowcount == 1
        if fanns:
            self.logga_handelse(klass, "sparr_aterstalld", "-", "spärren återställd", nu)
        return fanns

    def logga_handelse(self, klass: str, typ: str, namn: str, text: str, nu: float) -> None:
        with self.ko._transaktion() as conn:
            conn.execute(
                "INSERT INTO arbetarhandelse (utc, klass, typ, namn, text) VALUES (?, ?, ?, ?, ?)",
                (nu, klass, typ, namn, text[:500]),
            )

    def senaste_handelser(self, klass: str, antal: int = 20) -> list[dict[str, Any]]:
        with self.ko._lasning() as conn:
            rader = conn.execute(
                """
                SELECT utc, typ, namn, text FROM arbetarhandelse
                WHERE klass = ? ORDER BY utc DESC, id DESC LIMIT ?
                """,
                (klass, antal),
            ).fetchall()
        return [
            {"utc": _iso(float(r[0])), "typ": str(r[1]), "namn": str(r[2]), "text": str(r[3])}
            for r in rader
        ]

    def giltigt_godkannande(self, klass: str, nu: float) -> tuple[str, int] | None:
        """Det största giltiga, oförbrukade godkännandet för klassen: (id, max mikro-euro)."""
        with self.ko._lasning() as conn:
            r = conn.execute(
                """
                SELECT id, max_mikroeur FROM arbetargodkannande
                WHERE klass = ? AND forbrukad_utc IS NULL AND giltig_till_utc > ?
                ORDER BY max_mikroeur DESC, skapad_utc ASC LIMIT 1
                """,
                (klass, nu),
            ).fetchone()
        return None if r is None else (str(r["id"]), int(r["max_mikroeur"]))

    def lagg_till_godkannande(
        self,
        klass: str,
        max_mikroeur: int,
        nu: float,
        giltig_s: float,
        godkand_av: str | None,
    ) -> str:
        gid = f"g-{secrets.token_hex(8)}"
        with self.ko._transaktion() as conn:
            conn.execute(
                """
                INSERT INTO arbetargodkannande (
                    id, klass, max_mikroeur, skapad_utc, giltig_till_utc, godkand_av,
                    forbrukad_utc, server_namn
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)
                """,
                (gid, klass, int(max_mikroeur), nu, nu + giltig_s, godkand_av),
            )
        return gid


# --------------------------------------------------------------------------------------------
# Läge, uppskattning, plan
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Uppskattning:
    """Kostnadsuppskattning för en körning (start av en arbetare). Märkt som uppskattning."""

    klass: str
    pris_mikroeur_per_enhet: int | None
    enhet_s: int
    forvantad_tid_s: float
    forvantade_enheter: int
    varsta_fall_enheter: int
    bokfort_mikroeur: int
    tak_mikroeur: int
    orsak_nekad: str | None

    @property
    def forvantad_mikroeur(self) -> int | None:
        if self.pris_mikroeur_per_enhet is None:
            return None
        return self.forvantade_enheter * self.pris_mikroeur_per_enhet

    @property
    def varsta_fall_mikroeur(self) -> int | None:
        if self.pris_mikroeur_per_enhet is None:
            return None
        return self.varsta_fall_enheter * self.pris_mikroeur_per_enhet

    @property
    def tillats(self) -> bool:
        return self.orsak_nekad is None

    def till_dict(self) -> dict[str, Any]:
        def eur(m: int | None) -> float | None:
            return None if m is None else round(m / MIKRO_PER_EUR, 6)

        return {
            "uppskattning": True,
            "klass": self.klass,
            "pris_eur_per_enhet": eur(self.pris_mikroeur_per_enhet),
            "enhet_s": self.enhet_s,
            "forvantad_tid_min": round(self.forvantad_tid_s / 60.0, 1),
            "forvantade_enheter": self.forvantade_enheter,
            "forvantad_kostnad_eur": eur(self.forvantad_mikroeur),
            "varsta_fall_enheter": self.varsta_fall_enheter,
            "varsta_fall_eur": eur(self.varsta_fall_mikroeur),
            "bokfort_denna_manad_eur": eur(self.bokfort_mikroeur),
            "tak_eur": eur(self.tak_mikroeur),
            "tillats": self.tillats,
            "orsak_nekad": self.orsak_nekad,
        }


def ar_arbetarjobb(jobb: JobbPost, konfig: ArbetarserverKonfig) -> bool:
    """Ett väntande jobb av arbetarens klass och typ (före dataklass-spärren)."""
    return (
        jobb.status == "ko"
        and jobb.typ in konfig.jobbtyper
        and str(jobb.nyttolast.get("klass", "")).strip() == konfig.klass
    )


def _jobbtid_s(jobb: JobbPost, konfig: ArbetarserverKonfig) -> float:
    raa = jobb.nyttolast.get("uppskattad_tid_s")
    if isinstance(raa, bool) or not isinstance(raa, int | float):
        return konfig.standard_jobbtid_s
    if math.isfinite(raa) and raa > 0:
        return float(raa)
    return konfig.standard_jobbtid_s


def uppskatta_korning(
    konfig: ArbetarserverKonfig,
    pris: Pris | None,
    jobb: Sequence[JobbPost],
    bokfort_mikroeur: int,
    *,
    pris_fel: str | None = None,
) -> Uppskattning:
    """Uppskattar kostnaden för att starta en arbetare för `jobb` och avgör om budgeten räcker.

    Förväntad tid = uppstart + jobbens `uppskattad_tid_s` (annars förval) + tomgång, högst
    högsta livslängd. Budgetkontrollen använder **värsta fallet**: högsta livslängd i påbörjade
    enheter plus en enhet för radering som hinner in i nästa timme.
    """
    enhet_s = pris.enhet_s if pris is not None else 3600
    tid = konfig.uppstart_s + sum(_jobbtid_s(j, konfig) for j in jobb) + konfig.tomgang_s
    tid = min(tid, konfig.max_livslangd_s)
    forvantade = max(1, math.ceil(tid / enhet_s))
    varsta = math.ceil(konfig.max_livslangd_s / enhet_s) + 1
    orsak: str | None = None
    if pris is None:
        orsak = f"pris okänt ({pris_fel or 'inte läst'}); start nekas"
    elif bokfort_mikroeur >= konfig.budget_mikroeur:
        orsak = "månadstaket är nått (100 %)"
    elif bokfort_mikroeur + varsta * pris.mikroeur_per_enhet > konfig.budget_mikroeur:
        orsak = "körningens värsta fall plus månadens bokförda kostnad överskrider taket"
    return Uppskattning(
        klass=konfig.klass,
        pris_mikroeur_per_enhet=None if pris is None else pris.mikroeur_per_enhet,
        enhet_s=enhet_s,
        forvantad_tid_s=tid,
        forvantade_enheter=forvantade,
        varsta_fall_enheter=varsta,
        bokfort_mikroeur=bokfort_mikroeur,
        tak_mikroeur=konfig.budget_mikroeur,
        orsak_nekad=orsak,
    )


@dataclass(frozen=True)
class Lage:
    """Allt styrningen vet i ett varv, härlett ur leverantören, registret och kön."""

    nu: float
    servrar: tuple[MolnServer, ...]
    servrar_fran_leverantor: bool
    register_levande: tuple[RegisterRad, ...]
    vantande: tuple[JobbPost, ...]
    sparrade: tuple[tuple[str, str], ...]
    pagaende_per_arbetare: Mapping[str, int]
    senaste_jobbaktivitet: Mapping[str, float]
    bokforda_enheter: Mapping[str, int]
    bokfort_manad_mikroeur: int
    utlosta_larm: frozenset[str]
    starter_senaste_timmen: int
    godkannande: tuple[str, int] | None
    sparr: tuple[float, str, float] | None
    nyss_raderade: Mapping[str, float]
    pris: Pris | None
    pris_fel: str | None
    token_finns: bool


@dataclass(frozen=True)
class Atgard:
    typ: Literal["bokfor", "larm", "aktivitet", "markera", "radera", "sparr", "skapa"]
    namn: str
    orsak: str
    server_id: int | None = None
    enhet_nr: int | None = None
    enhet_start_utc: float | None = None
    belopp_mikroeur: int | None = None
    status: str | None = None

    def till_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"typ": self.typ, "namn": self.namn, "orsak": self.orsak}
        if self.server_id is not None:
            d["server_id"] = self.server_id
        if self.enhet_nr is not None:
            d["enhet_nr"] = self.enhet_nr
        if self.belopp_mikroeur is not None:
            d["belopp_eur"] = round(self.belopp_mikroeur / MIKRO_PER_EUR, 6)
        if self.status is not None:
            d["status"] = self.status
        return d


@dataclass(frozen=True)
class Plan:
    atgarder: tuple[Atgard, ...]
    uppskattning: Uppskattning | None
    start_nekad: str | None
    budget: Mapping[str, Any]
    vantande_jobb: tuple[str, ...]
    sparrade_jobb: tuple[tuple[str, str], ...]
    okand_kostnad: tuple[str, ...] = field(default_factory=tuple)

    def till_dict(self) -> dict[str, Any]:
        return {
            "atgarder": [a.till_dict() for a in self.atgarder],
            "uppskattning": None if self.uppskattning is None else self.uppskattning.till_dict(),
            "start_nekad": self.start_nekad,
            "budget": dict(self.budget),
            "vantande_jobb": list(self.vantande_jobb),
            "sparrade_jobb": [{"jobb_id": j, "orsak": o} for j, o in self.sparrade_jobb],
            "okand_kostnad": list(self.okand_kostnad),
        }


def _larmniva(total: int, tak: int) -> tuple[float, list[LarmNiva]]:
    if tak <= 0:
        return (100.0 if total > 0 else 0.0), (["50%", "80%", "100%"] if total > 0 else [])
    pct = round(100.0 * total / tak, 2)
    return pct, [n for grans, n in _LARMNIVAER if total * 100 >= tak * grans]


def nytt_servernamn(klass: str, nu: float) -> str:
    stampel = datetime.fromtimestamp(nu, tz=UTC).strftime("%Y%m%d%H%M")
    return f"floden-arbetare-{klass}-{stampel}-{secrets.token_hex(2)}"


def planera(lage: Lage, konfig: ArbetarserverKonfig) -> Plan:
    """Ren planering: vad ska bokföras, raderas och startas? Gör inga anrop och skriver inget.

    Bara servrar som bär alla tre etiketterna med våra värden räknas (`ar_var_server`). Så länge
    någon sådan server finns i listan, även en som ska raderas i detta varv, startas ingen ny:
    först när raderingen syns i listan (nästa varv) kan en ny start bli aktuell.
    """
    nu = lage.nu
    atgarder: list[Atgard] = []
    manad = _manad(nu)
    levande = {r.namn: r for r in lage.register_levande}
    okand: list[str] = []
    vara = [s for s in lage.servrar if ar_var_server(s, konfig)]

    # 1. Bokför påbörjade enheter för alla våra servrar (även föräldralösa).
    ny_bokforing_manad = 0
    for s in vara:
        rad = levande.get(s.namn)
        pris_mikro = rad.pris_mikroeur_per_enhet if rad is not None else None
        enhet_s = rad.enhet_s if rad is not None else 3600
        if pris_mikro is None:
            pris_mikro = tolka_pris_etikett(s.etiketter.get(ETIKETT_PRIS))
        if pris_mikro is None:
            okand.append(s.namn)
            continue
        enheter = max(1, math.ceil(max(0.0, nu - s.skapad_utc) / enhet_s))
        for n in range(lage.bokforda_enheter.get(s.namn, 0) + 1, enheter + 1):
            start = s.skapad_utc + (n - 1) * enhet_s
            atgarder.append(
                Atgard(
                    typ="bokfor",
                    namn=s.namn,
                    orsak="påbörjad faktureringsenhet",
                    server_id=s.server_id,
                    enhet_nr=n,
                    enhet_start_utc=start,
                    belopp_mikroeur=pris_mikro,
                )
            )
            if _manad(start) == manad:
                ny_bokforing_manad += pris_mikro

    total = lage.bokfort_manad_mikroeur + ny_bokforing_manad
    tak = konfig.budget_mikroeur
    pct, nivaer = _larmniva(total, tak)
    for niva in nivaer:
        if niva not in lage.utlosta_larm:
            atgarder.append(Atgard(typ="larm", namn=niva, orsak=f"{pct} % av månadstaket"))
    sparr_100 = "100%" in nivaer
    budget = {
        "ar_manad": manad,
        "galler": "alla arbetare tillsammans",
        "bokfort_eur": round(total / MIKRO_PER_EUR, 6),
        "tak_eur": round(tak / MIKRO_PER_EUR, 6),
        "utnyttjande_pct": pct,
        "larmniva": nivaer[-1] if nivaer else "ok",
        "okand_kostnad": bool(okand),
    }

    # 2. Registerrader vars server inte finns i listan (bara när listan kommer från leverantören).
    namn_i_listan = {s.namn for s in vara}
    if lage.servrar_fran_leverantor:
        for r in lage.register_levande:
            if r.namn in namn_i_listan:
                continue
            if r.status == "aktiv":
                atgarder.append(
                    Atgard(typ="markera", namn=r.namn, orsak="servern finns inte längre hos "
                           "leverantören", status="raderad")
                )
            elif nu - r.skapad_utc > _STARTAR_TIDSGRANS_S:
                atgarder.append(
                    Atgard(typ="markera", namn=r.namn, orsak="starten blev aldrig klar",
                           status="misslyckad")
                )

    # 3. Varje server: föräldralös, livslängd, inget jobb hämtat, budget, avstängd, tomgång.
    vantande = lage.vantande
    ny_sparr = False
    for s in vara:
        rad = levande.get(s.namn)
        if rad is None:
            raderad = lage.nyss_raderade.get(s.namn)
            if raderad is not None and nu - raderad < _NYSS_RADERAD_S:
                # Raderad av oss nyss; Hetzner har inte hunnit ta bort den ur listan. Inget nytt
                # DELETE (och inget falskt larm), men den blockerar fortfarande en ny start.
                continue
            atgarder.append(
                Atgard(typ="radera", namn=s.namn, orsak="föräldralös (ingen levande registerrad)",
                       server_id=s.server_id)
            )
            continue
        pagaende = lage.pagaende_per_arbetare.get(s.namn, 0)
        aktivitet = lage.senaste_jobbaktivitet.get(s.namn)
        senast = max(rad.senast_aktiv_utc, rad.skapad_utc, s.skapad_utc, aktivitet or 0.0)
        alder = nu - s.skapad_utc
        if alder >= konfig.max_livslangd_s:
            orsak: str | None = "högsta livslängd nådd"
        elif vantande and aktivitet is None and pagaende == 0 and alder >= konfig.forsta_jobb_s:
            # Bara när arbetarjobb fortfarande väntar: annars har någon annan (t.ex. en lokal
            # arbetare) tagit dem och tomgångsregeln nedan raderar servern utan spärr.
            orsak = (
                f"inget jobb hämtat på {round(alder / 60.0, 1)} min trots väntande jobb; nya "
                f"starter spärras i {round(konfig.sparr_s / 3600.0, 1)} h eller tills spärren "
                "återställs"
            )
            ny_sparr = True
            atgarder.append(Atgard(typ="sparr", namn=s.namn, orsak=orsak))
        elif sparr_100 and pagaende == 0:
            orsak = "månadstaket nått (100 %), inget pågående jobb"
        elif not konfig.aktiv and pagaende == 0:
            orsak = "arbetare vid behov är avstängt (FLODEN_ARBETARE_AKTIV=0)"
        elif pagaende == 0 and not vantande and nu - senast >= konfig.tomgang_s:
            orsak = f"tomgång i {round((nu - senast) / 60.0, 1)} min"
        else:
            orsak = None
        if orsak is not None:
            atgarder.append(Atgard(typ="radera", namn=s.namn, orsak=orsak, server_id=s.server_id))
            continue
        if pagaende > 0 or vantande:
            atgarder.append(Atgard(typ="aktivitet", namn=s.namn, orsak="jobb pågår eller väntar"))

    # 4. Start?
    uppskattning: Uppskattning | None = None
    nekad: str | None = None
    if vantande:
        uppskattning = uppskatta_korning(
            konfig, lage.pris, vantande, total, pris_fel=lage.pris_fel
        )
        if vara or any(r.namn not in namn_i_listan for r in lage.register_levande):
            nekad = "en arbetare finns redan eller raderas (högst en åt gången)"
        elif lage.sparr is not None or ny_sparr:
            orsak_sparr = lage.sparr[1] if lage.sparr is not None else "inget jobb hämtat"
            nekad = (
                f"spärrad ({orsak_sparr}); återställ med "
                "floden drift arbetarserver aterstall-sparr"
            )
        elif not konfig.aktiv:
            nekad = "avstängt (FLODEN_ARBETARE_AKTIV=0)"
        elif not lage.token_finns:
            nekad = f"{TOKEN_ENV} saknas"
        elif okand:
            nekad = "kostnaden för en befintlig server är okänd; start nekas"
        elif not uppskattning.tillats:
            nekad = uppskattning.orsak_nekad
        elif lage.starter_senaste_timmen >= konfig.max_starter_per_timme:
            nekad = f"högst {konfig.max_starter_per_timme} starter per timme"
        elif konfig.krav_godkannande and (
            lage.godkannande is None
            or uppskattning.varsta_fall_mikroeur is None
            or lage.godkannande[1] < uppskattning.varsta_fall_mikroeur
        ):
            nekad = "väntar på godkännande av körningen (värsta fallet)"
        else:
            atgarder.append(
                Atgard(typ="skapa", namn=nytt_servernamn(konfig.klass, nu),
                       orsak=f"{len(vantande)} arbetarjobb väntar")
            )

    return Plan(
        atgarder=tuple(atgarder),
        uppskattning=uppskattning,
        start_nekad=nekad,
        budget=budget,
        vantande_jobb=tuple(j.jobb_id for j in vantande),
        sparrade_jobb=lage.sparrade,
        okand_kostnad=tuple(okand),
    )


# --------------------------------------------------------------------------------------------
# Samla läget och utföra planen
# --------------------------------------------------------------------------------------------


def samla_lage(
    konfig: ArbetarserverKonfig,
    ko: JobbKo,
    klient: MolnKlient | None,
    *,
    nu: float | None = None,
    token_finns: bool = True,
) -> Lage:
    """Läser läget. Med `klient=None` (torrkörning) görs inga anrop: servrarna tas ur registret."""
    tid = time.time() if nu is None else float(nu)
    register = ArbetarRegister(ko)
    levande = tuple(register.lista(klass=konfig.klass, bara_levande=True))

    pris: Pris | None = None
    pris_fel: str | None = None
    if klient is None:
        servrar = tuple(
            MolnServer(
                server_id=r.server_id or 0,
                namn=r.namn,
                skapad_utc=r.skapad_utc,
                etiketter=konfig.etiketter(),
            )
            for r in levande
            if r.status == "aktiv"
        )
        pris_fel = "torrkörning läser inte leverantören"
    else:
        # Klientsidig etikettkontroll oavsett vad leverantören returnerade.
        servrar = tuple(
            s for s in klient.lista_servrar(konfig.etiketter()) if ar_var_server(s, konfig)
        )

    vantande: list[JobbPost] = []
    sparrade: list[tuple[str, str]] = []
    for j in ko.lista_jobb(status="ko", begransning=10_000):
        if not ar_arbetarjobb(j, konfig):
            continue
        orsak = dataklass_sparr_orsak(j.nyttolast)
        if orsak is None:
            vantande.append(j)
        else:
            sparrade.append((j.jobb_id, orsak))

    if vantande and klient is not None:
        try:
            pris = klient.las_pris(konfig.servertyp, konfig.plats, ipv4=konfig.ipv4)
        except PrisOkantFel as exc:
            pris_fel = str(exc)

    pagaende: dict[str, int] = {}
    for j in ko.lista_jobb(status="pagaende", begransning=10_000):
        if j.arbetare_id:
            pagaende[j.arbetare_id] = pagaende.get(j.arbetare_id, 0) + 1

    aktivitet: dict[str, float] = {}
    bokforda: dict[str, int] = {}
    for s in servrar:
        a = register.senaste_jobbaktivitet(s.namn)
        if a is not None:
            aktivitet[s.namn] = a
        bokforda[s.namn] = ko.bokforda_serverenheter(s.namn)

    manad = _manad(tid)
    return Lage(
        nu=tid,
        servrar=servrar,
        servrar_fran_leverantor=klient is not None,
        register_levande=levande,
        vantande=tuple(vantande),
        sparrade=tuple(sparrade),
        pagaende_per_arbetare=pagaende,
        senaste_jobbaktivitet=aktivitet,
        bokforda_enheter=bokforda,
        bokfort_manad_mikroeur=ko.serverkostnad_manad_mikroeur(manad),
        utlosta_larm=frozenset(register.utlosta_larm(manad, BUDGET_NYCKEL)),
        starter_senaste_timmen=register.starter_sedan(konfig.klass, tid - 3600.0),
        godkannande=register.giltigt_godkannande(konfig.klass, tid),
        sparr=register.sparr(konfig.klass, tid),
        nyss_raderade={
            r.namn: r.avslutad_utc
            for r in register.lista(klass=konfig.klass)
            if r.status == "raderad" and r.avslutad_utc is not None
            and tid - r.avslutad_utc < _NYSS_RADERAD_S
        },
        pris=pris,
        pris_fel=pris_fel,
        token_finns=token_finns,
    )


def bygg_user_data(
    konfig: ArbetarserverKonfig,
    namn: str,
    *,
    api_token: str | None = None,
) -> str:
    """Cloud-init för arbetaren. Aldrig S3-nycklar och aldrig Hetzner-token.

    Arbetaren körs med `FLODEN_MOLNARBETARE=1` och, när `konfig.server_url` är satt,
    `--lagring https --server-url <url>` med en kortlivad arbetarbunden HMAC-token.
    """
    if not re.match(r"^[a-z0-9][a-z0-9\-]{0,62}$", namn):
        raise ArbetarserverFel("Ogiltigt servernamn.")
    if konfig.server_url is not None and any(ch.isspace() for ch in konfig.server_url):
        raise ArbetarserverFel("Ogiltig server_url i arbetarkonfigurationen.")
    if api_token is not None and any(ch.isspace() for ch in api_token):
        raise ArbetarserverFel("Ogiltig api_token (innehåller blanktecken).")

    avstangning_min = math.ceil((konfig.max_livslangd_s + konfig.avstangning_marginal_s) / 60.0)
    env_rader = [
        "      FLODEN_MOLNARBETARE=1",
        f"      FLODEN_ARBETARE_KLASS={konfig.klass}",
        "      OMP_NUM_THREADS=1",
    ]
    if konfig.server_url:
        env_rader.append(f"      FLODEN_ARBETARE_SERVER_URL={konfig.server_url}")
    if api_token:
        env_rader.append(f"      FLODEN_ARBETARE_API_TOKEN={api_token}")

    extra_cmd = (
        f" --lagring https --server-url {konfig.server_url}" if konfig.server_url else ""
    )
    rader = [
        "#cloud-config",
        "write_files:",
        "  - path: /etc/floden-arbetare.env",
        "    permissions: '0600'",
        "    content: |",
        *env_rader,
        "runcmd:",
        # Avstängning efter högsta livslängd plus marginal, utan Hetzner-token. OBS: Hetzner
        # debiterar en avstängd server tills den raderas; detta stoppar arbetet, inte kostnaden.
        f"  - shutdown -h +{avstangning_min}",
        f"  - docker pull {konfig.container}",
        (
            "  - docker run -d --name floden-arbetare --restart unless-stopped "
            "--env-file /etc/floden-arbetare.env --entrypoint floden "
            f"{konfig.container} drift arbetare --arbetare-id {namn} --enhet cpu "
            f"--typer {','.join(konfig.jobbtyper)}{extra_cmd}"
        ),
    ]
    return "\n".join(rader) + "\n"


@dataclass
class VarvResultat:
    plan: Plan
    torrkor: bool
    utforda: list[dict[str, Any]] = field(default_factory=list)
    fel: list[str] = field(default_factory=list)

    def till_dict(self) -> dict[str, Any]:
        return {
            "torrkor": self.torrkor,
            **self.plan.till_dict(),
            "utforda": list(self.utforda),
            "fel": list(self.fel),
        }


def utfor(
    plan: Plan,
    konfig: ArbetarserverKonfig,
    ko: JobbKo,
    klient: MolnKlient,
    *,
    nu: float,
    godkannande_id: str | None = None,
    token: str | None = None,
) -> VarvResultat:
    """Utför planen i ordning: bokföring, larm, markeringar, raderingar, sist start."""
    register = ArbetarRegister(ko)
    res = VarvResultat(plan=plan, torrkor=False)
    manad = _manad(nu)
    for a in plan.atgarder:
        if a.typ == "skapa" and res.fel:
            # Försvar på djupet: efter ett fel i samma varv (t.ex. misslyckad radering) startas
            # inget.
            res.fel.append(f"skapa {a.namn}: hoppas över efter tidigare fel i varvet")
            continue
        try:
            if a.typ == "bokfor":
                assert a.enhet_nr is not None and a.enhet_start_utc is not None
                assert a.belopp_mikroeur is not None
                ko.bokfor_serverenhet(
                    a.namn, konfig.klass, a.enhet_nr, a.enhet_start_utc, a.belopp_mikroeur
                )
            elif a.typ == "larm":
                if register.utlos_larm(manad, BUDGET_NYCKEL, a.namn, nu):
                    register.logga_handelse(konfig.klass, "larm", a.namn, a.orsak, nu)
                    _logg.warning(
                        "Arbetarbudget %s (alla arbetare): %s nått, %s.", manad, a.namn, a.orsak
                    )
            elif a.typ == "aktivitet":
                register.markera_aktivitet(a.namn, nu)
            elif a.typ == "markera":
                register.avsluta(a.namn, a.status or "raderad", a.orsak, nu)
            elif a.typ == "sparr":
                register.satt_sparr(konfig.klass, a.orsak, nu, nu + konfig.sparr_s)
                register.logga_handelse(konfig.klass, "sparr", a.namn, a.orsak, nu)
                _logg.warning("Arbetare vid behov spärrad: %s (%s).", a.orsak, a.namn)
            elif a.typ == "radera":
                assert a.server_id is not None
                klient.radera_server(a.server_id)
                register.avsluta(a.namn, "raderad", a.orsak, nu)
                _logg.info("Arbetarserver %s raderad: %s.", a.namn, a.orsak)
            elif a.typ == "skapa":
                _skapa(a, plan, konfig, register, klient, nu, godkannande_id)
            res.utforda.append(a.till_dict())
        except Exception as exc:  # noqa: BLE001 - ett fel ska inte stoppa resten av varvet
            arb_hemlighet = os.environ.get(konfig.arbetare_api_token_env, "").strip() or None
            text = tvatta(f"{a.typ} {a.namn}: {exc}", token, arb_hemlighet)
            res.fel.append(text)
            _logg.error("Arbetare vid behov: %s", text)
            typ = "radering_misslyckad" if a.typ == "radera" else f"{a.typ}_misslyckad"
            with contextlib.suppress(Exception):
                register.logga_handelse(konfig.klass, typ, a.namn, text, nu)
    return res


def _skapa(
    a: Atgard,
    plan: Plan,
    konfig: ArbetarserverKonfig,
    register: ArbetarRegister,
    klient: MolnKlient,
    nu: float,
    godkannande_id: str | None,
) -> None:
    u = plan.uppskattning
    if u is None or u.pris_mikroeur_per_enhet is None or not u.tillats:
        raise ArbetarserverFel("Start utan giltig uppskattning nekas.")
    pris = Pris(
        mikroeur_per_enhet=u.pris_mikroeur_per_enhet,
        enhet_s=u.enhet_s,
        server_mikroeur=u.pris_mikroeur_per_enhet,
        ipv4_mikroeur=0,
        kalla="uppskattning",
    )
    register.reservera_start(
        a.namn, konfig.klass, pris, nu,
        godkannande_id=godkannande_id if konfig.krav_godkannande else None,
    )
    etiketter = {**konfig.etiketter(), ETIKETT_PRIS: str(u.pris_mikroeur_per_enhet)}
    api_token: str | None = None
    if konfig.server_url:
        hemlighet = os.environ.get(konfig.arbetare_api_token_env, "").strip()
        if hemlighet:
            api_token = bygg_tidsbegransad_arbetartoken(
                hemlighet,
                a.namn,
                giltig_s=konfig.max_livslangd_s + konfig.avstangning_marginal_s,
                nu=nu,
            )
    try:
        server = klient.skapa_server(
            SkapaBegaran(
                namn=a.namn,
                servertyp=konfig.servertyp,
                plats=konfig.plats,
                os_avbildning=konfig.os_avbildning,
                etiketter=etiketter,
                user_data=bygg_user_data(konfig, a.namn, api_token=api_token),
                ipv4=konfig.ipv4,
                ssh_nyckel=konfig.ssh_nyckel,
            )
        )
    except Exception as exc:
        # Skapades servern ändå (t.ex. tidsgräns) är den föräldralös nästa varv och raderas.
        register.avsluta(a.namn, "misslyckad", f"start misslyckades: {type(exc).__name__}", nu)
        raise
    register.satt_aktiv(a.namn, server)
    _logg.info("Arbetarserver %s startad (%s i %s).", a.namn, konfig.servertyp, konfig.plats)


@contextlib.contextmanager
def _varvlas(ko: JobbKo) -> Iterator[None]:
    las_fil = ko.db_sokvag.parent / "arbetarserver.lock"
    fd = os.open(las_fil, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ArbetarserverFel("Ett annat varv pågår redan (fillåset är taget).") from None
        yield
    finally:
        os.close(fd)


def kor_ett_varv(
    konfig: ArbetarserverKonfig,
    ko: JobbKo,
    klient: MolnKlient | None,
    *,
    torrkor: bool,
    nu: float | None = None,
    token_finns: bool = True,
    token: str | None = None,
) -> VarvResultat:
    """Ett styrvarv. `torrkor=True` (eller `klient=None`) gör inga anrop mot leverantören."""
    tid = time.time() if nu is None else float(nu)
    with _varvlas(ko):
        lage = samla_lage(
            konfig, ko, None if torrkor else klient, nu=tid, token_finns=token_finns
        )
        plan = planera(lage, konfig)
        if torrkor or klient is None:
            return VarvResultat(plan=plan, torrkor=True)
        gid = lage.godkannande[0] if lage.godkannande is not None else None
        return utfor(plan, konfig, ko, klient, nu=tid, godkannande_id=gid, token=token)


def godkann_korning(
    ko: JobbKo,
    uppskattning: Uppskattning,
    *,
    giltig_min: float = 60.0,
    godkand_av: str | None = None,
    nu: float | None = None,
) -> str:
    """Godkänner en körning upp till uppskattningens värsta fall. Förbrukas vid nästa start.

    Bara en uppskattning som håller sig inom taket kan godkännas.
    """
    if not uppskattning.tillats or uppskattning.varsta_fall_mikroeur is None:
        raise ArbetarserverFel(
            f"Körningen kan inte godkännas: {uppskattning.orsak_nekad or 'pris okänt'}."
        )
    if godkand_av is not None and ("@" in godkand_av or not re.match(r"^[A-Za-z0-9_.\-]{1,64}$",
                                                                      godkand_av)):
        raise ArbetarserverFel("godkand_av måste vara ett anonymt id (ingen e-post).")
    tid = time.time() if nu is None else float(nu)
    return ArbetarRegister(ko).lagg_till_godkannande(
        uppskattning.klass, uppskattning.varsta_fall_mikroeur, tid, giltig_min * 60.0, godkand_av
    )


def status(
    konfig: ArbetarserverKonfig, ko: JobbKo, *, nu: float | None = None
) -> dict[str, Any]:
    """Läget ur registret och kostnadsboken, utan anrop mot leverantören."""
    tid = time.time() if nu is None else float(nu)
    register = ArbetarRegister(ko)
    manad = _manad(tid)
    bokfort = ko.serverkostnad_manad_mikroeur(manad)
    pct, nivaer = _larmniva(bokfort, konfig.budget_mikroeur)
    sparr = register.sparr(konfig.klass, tid)
    return {
        "konfig": konfig.till_dict(),
        "token_satt": las_token() is not None,
        "levande": [r.till_dict() for r in register.lista(klass=konfig.klass, bara_levande=True)],
        "budget": {
            "ar_manad": manad,
            "bokfort_eur": round(bokfort / MIKRO_PER_EUR, 6),
            "tak_eur": konfig.budget_eur_per_manad,
            "utnyttjande_pct": pct,
            "larmniva": nivaer[-1] if nivaer else "ok",
            "galler": "alla arbetare tillsammans",
            "utlosta_larm": sorted(register.utlosta_larm(manad, BUDGET_NYCKEL)),
        },
        "sparr": (
            None
            if sparr is None
            else {"satt_utc": _iso(sparr[0]), "orsak": sparr[1], "slapper_utc": _iso(sparr[2])}
        ),
        "senaste_handelser": register.senaste_handelser(konfig.klass, 20),
    }


@dataclass(frozen=True)
class AvstamningAvvikelse:
    """En avvikelse mellan Hetzner/registret och `serverkostnad`."""

    typ: Literal["okand_server", "saknad_kostnadsenhet", "pris_diff", "tids_diff"]
    namn: str
    orsak: str
    server_id: int | None = None
    enhet_nr: int | None = None
    bokford: bool = False

    def till_dict(self) -> dict[str, Any]:
        return {
            "typ": self.typ,
            "namn": self.namn,
            "orsak": self.orsak,
            "server_id": self.server_id,
            "enhet_nr": self.enhet_nr,
            "bokford": self.bokford,
        }


@dataclass(frozen=True)
class AvstamningResultat:
    """Resultat från tvåstegs-avstämning mot Hetzner och `serverkostnad`."""

    ar_manad: str
    torrkor: bool
    levande_hetzner: int
    historiska_rader: int
    bokfort_eur: float
    nybokfort_mikroeur: int
    tak_eur: float
    avvikelser: tuple[AvstamningAvvikelse, ...] = ()
    fel: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.avvikelser and not self.fel

    def till_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "ar_manad": self.ar_manad,
            "torrkor": self.torrkor,
            "levande_hetzner": self.levande_hetzner,
            "historiska_rader": self.historiska_rader,
            "bokfort_eur": self.bokfort_eur,
            "nybokfort_eur": round(self.nybokfort_mikroeur / MIKRO_PER_EUR, 6),
            "tak_eur": self.tak_eur,
            "avvikelser": [a.till_dict() for a in self.avvikelser],
            "fel": list(self.fel),
        }


def avstam_mot_hetzner(
    konfig: ArbetarserverKonfig,
    ko: JobbKo,
    klient: MolnKlient | None,
    *,
    torrkor: bool = False,
    korrigera: bool = True,
    nu: float | None = None,
    ar_manad: str | None = None,
    token: str | None = None,
) -> AvstamningResultat:
    """Daglig avstämning mot Hetzner i två steg (live + historiska registerrader).

    1. Existerande märkta servrar från `GET /servers` och enhetspris från `GET /pricing`
       jämförs mot levande rader i `arbetarserver` och `serverkostnad`.
    2. Historiska/raderade `arbetarserver`-rader jämförs mot förväntat antal påbörjade
       timmar/enheter i `serverkostnad`. Saknade enheter bokförs vid `korrigera=True`
       (utom vid `torrkor=True`).
    """
    tid = time.time() if nu is None else float(nu)
    manad = ar_manad or _manad(tid)
    register = ArbetarRegister(ko)
    alla_rader = register.lista(klass=konfig.klass)
    rader_per_namn = {r.namn: r for r in alla_rader}
    poster_per_server: dict[str, dict[int, dict[str, Any]]] = {}
    for p in ko.serverkostnad_poster():
        poster_per_server.setdefault(str(p["server_namn"]), {})[int(p["enhet_nr"])] = p

    avvikelser: list[AvstamningAvvikelse] = []
    fel: list[str] = []
    nybokfort_mikroeur = 0
    levande_hetzner = 0

    # Steg 1: Existerande märkta servrar hos Hetzner.
    if klient is not None and not torrkor:
        pris: Pris | None = None
        try:
            pris = klient.las_pris(konfig.servertyp, konfig.plats, ipv4=konfig.ipv4)
        except (PrisOkantFel, MolnFel) as exc:
            fel.append(tvatta(f"Prisläsning misslyckades vid avstämning: {exc}", token))
        try:
            servrar = [
                s for s in klient.lista_servrar(konfig.etiketter()) if ar_var_server(s, konfig)
            ]
        except MolnFel as exc:
            servrar = []
            fel.append(tvatta(f"Serverlista misslyckades vid avstämning: {exc}", token))

        levande_hetzner = len(servrar)
        for s in servrar:
            rad = rader_per_namn.get(s.namn)
            if rad is None or rad.status not in LEVANDE_STATUSAR:
                avvikelser.append(
                    AvstamningAvvikelse(
                        typ="okand_server",
                        namn=s.namn,
                        server_id=s.server_id,
                        orsak=(
                            "märkt server hos Hetzner saknar levande rad "
                            "i arbetarserver-registret"
                        ),
                    )
                )
            enhet_s = (
                rad.enhet_s
                if rad is not None
                else (pris.enhet_s if pris is not None else 3600)
            )
            pris_mikro = (
                rad.pris_mikroeur_per_enhet
                if rad is not None and rad.pris_mikroeur_per_enhet is not None
                else tolka_pris_etikett(s.etiketter.get(ETIKETT_PRIS))
            )
            if pris_mikro is None and pris is not None:
                pris_mikro = pris.mikroeur_per_enhet
            if (
                rad is not None
                and rad.pris_mikroeur_per_enhet is not None
                and pris is not None
                and rad.pris_mikroeur_per_enhet != pris.mikroeur_per_enhet
            ):
                avvikelser.append(
                    AvstamningAvvikelse(
                        typ="pris_diff",
                        namn=s.namn,
                        server_id=s.server_id,
                        orsak=(
                            f"registerpris {rad.pris_mikroeur_per_enhet} != "
                            f"aktuellt Hetzner-pris {pris.mikroeur_per_enhet} mikro-EUR"
                        ),
                    )
                )
            enheter = max(1, math.ceil(max(0.0, tid - s.skapad_utc) / enhet_s))
            bokade = poster_per_server.get(s.namn, {})
            for n in range(1, enheter + 1):
                if n not in bokade:
                    start = s.skapad_utc + (n - 1) * enhet_s
                    bokford = False
                    if korrigera and pris_mikro is not None:
                        bokford = ko.bokfor_serverenhet(
                            s.namn, konfig.klass, n, start, pris_mikro
                        )
                        if bokford and _manad(start) == manad:
                            nybokfort_mikroeur += pris_mikro
                    avvikelser.append(
                        AvstamningAvvikelse(
                            typ="saknad_kostnadsenhet",
                            namn=s.namn,
                            server_id=s.server_id,
                            enhet_nr=n,
                            bokford=bokford,
                            orsak=f"påbörjad timme/enhet {n} saknades i serverkostnad",
                        )
                    )

    # Steg 2: Historiska/raderade registerrader mot serverkostnad.
    historiska = [r for r in alla_rader if r.status in ("raderad", "misslyckad")]
    for r in historiska:
        bokade = poster_per_server.get(r.namn, {})
        if r.server_id is None and not bokade:
            # Start misslyckades innan någon server skapades hos Hetzner.
            continue
        slut = r.avslutad_utc if r.avslutad_utc is not None else r.senast_aktiv_utc
        if slut < r.skapad_utc:
            avvikelser.append(
                AvstamningAvvikelse(
                    typ="tids_diff",
                    namn=r.namn,
                    server_id=r.server_id,
                    orsak="avslutad_utc är tidigare än skapad_utc",
                )
            )
            continue
        forvantade_enheter = max(1, math.ceil(max(0.0, slut - r.skapad_utc) / r.enhet_s))
        for n in range(1, forvantade_enheter + 1):
            if n not in bokade:
                start = r.skapad_utc + (n - 1) * r.enhet_s
                bokford = False
                if korrigera and not torrkor and r.pris_mikroeur_per_enhet is not None:
                    bokford = ko.bokfor_serverenhet(
                        r.namn, r.klass, n, start, r.pris_mikroeur_per_enhet
                    )
                    if bokford and _manad(start) == manad:
                        nybokfort_mikroeur += r.pris_mikroeur_per_enhet
                avvikelser.append(
                    AvstamningAvvikelse(
                        typ="saknad_kostnadsenhet",
                        namn=r.namn,
                        server_id=r.server_id,
                        enhet_nr=n,
                        bokford=bokford,
                        orsak=f"historisk enhet {n} ({r.status}) saknades i serverkostnad",
                    )
                )
            elif r.pris_mikroeur_per_enhet is not None:
                bokad_belopp = int(bokade[n]["belopp_mikroeur"])
                if bokad_belopp != r.pris_mikroeur_per_enhet:
                    avvikelser.append(
                        AvstamningAvvikelse(
                            typ="pris_diff",
                            namn=r.namn,
                            server_id=r.server_id,
                            enhet_nr=n,
                            orsak=(
                                f"bokfört belopp {bokad_belopp} != "
                                f"registerpris {r.pris_mikroeur_per_enhet} mikro-EUR"
                            ),
                        )
                    )

    if avvikelser and not torrkor:
        sammanfattning = f"{len(avvikelser)} avvikelse(r) vid Hetzner-avstämning"
        _logg.warning("Arbetarserver avstämning: %s", sammanfattning)
        with contextlib.suppress(Exception):
            register.logga_handelse(
                konfig.klass, "avstamning_avvikelse", manad, sammanfattning, tid
            )

    total_manad = ko.serverkostnad_manad_mikroeur(manad)
    return AvstamningResultat(
        ar_manad=manad,
        torrkor=torrkor,
        levande_hetzner=levande_hetzner,
        historiska_rader=len(historiska),
        bokfort_eur=round(total_manad / MIKRO_PER_EUR, 6),
        nybokfort_mikroeur=nybokfort_mikroeur,
        tak_eur=konfig.budget_eur_per_manad,
        avvikelser=tuple(avvikelser),
        fel=tuple(fel),
    )


__all__ = [
    "ArbetarRegister",
    "AvstamningAvvikelse",
    "AvstamningResultat",
    "BUDGET_NYCKEL",
    "ArbetarserverFel",
    "ArbetarserverKonfig",
    "Atgard",
    "HetznerKlient",
    "Lage",
    "MolnFel",
    "MolnKlient",
    "MolnServer",
    "OPPNA_DATAKLASSER",
    "Plan",
    "Pris",
    "PrisOkantFel",
    "SkapaBegaran",
    "StartUpptagenFel",
    "TOKEN_ENV",
    "Uppskattning",
    "VarvResultat",
    "ar_arbetarjobb",
    "ar_var_server",
    "avstam_mot_hetzner",
    "bygg_tidsbegransad_arbetartoken",
    "bygg_user_data",
    "dataklass_sparr_orsak",
    "far_skickas_till_molnarbetare",
    "godkann_korning",
    "kor_ett_varv",
    "las_arbetarserver_konfig",
    "las_token",
    "planera",
    "samla_lage",
    "status",
    "tolka_hetzner_pris",
    "tolka_pris_etikett",
    "tvatta",
    "uppskatta_korning",
    "utfor",
]
