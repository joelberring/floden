# SPDX-License-Identifier: GPL-3.0-or-later
"""HTTPS-pull-klient och deterministisk `.tar.gz`-bunthantering för Floden-arbetare (S5k del 2).

Säkerhetsgränser:
- Strikt HTTPS/TLS-verifiering som standard (aldrig `Authorization`-huvud över okrypterad HTTP
  i drift; `tillat_osaker_http` / `tillat_file_uri` är enbart opt-in för lokala tester).
- Token lagras privat i `HttpsJobbKlient`, skrivs aldrig ut i `repr` eller loggar och tvättas
  bort ur alla felmeddelanden.
- Deterministisk `.tar.gz`-paketering (`PAX_FORMAT`, `mtime=0`, `uid=0`, `gid=0`, sorterade
  relativa POSIX-sökvägar) och hård verifiering före uppackning: strömmande byte-tak
  (`FLODEN_ARBETARE_MAX_BUNT_MB`), SHA-256-kontroll samt avvisning av path traversal (`..`),
  absoluta sökvägar, symlänkar, hårda länkar och specialfiler.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import logging
import math
import os
import shutil
import signal
import ssl
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Final, Literal

from drift.arbetare_cli import (
    _MIN_HEARTBEAT_S,
    STANDARD_POLL_INTERVALL_S,
    ArbetareAvbrutenFel,
    ArbetareFel,
    ArbetareJobbFel,
    ArbetareResultat,
    JobbKorUtfall,
    los_enhet,
    sanera_feltext,
    standard_arbetare_id,
)
from drift.jobbko import STANDARD_LEASE_SEKUNDER, TILLATNA_JOBBTYPER, LeaseOgiltigFel
from gemensamt.gpu import BackendNamn
from gemensamt.hash import sha256_fil

_logg = logging.getLogger(__name__)

FLODEN_ARBETARE_API_TOKEN_ENV: Final[str] = "FLODEN_ARBETARE_API_TOKEN"
FLODEN_ARBETARE_SERVER_URL_ENV: Final[str] = "FLODEN_ARBETARE_SERVER_URL"
FLODEN_ARBETARE_MAX_BUNT_MB_ENV: Final[str] = "FLODEN_ARBETARE_MAX_BUNT_MB"
FLODEN_ARBETARE_MAX_UPPACKAD_MB_ENV: Final[str] = "FLODEN_ARBETARE_MAX_UPPACKAD_MB"
FLODEN_ARBETARE_MAX_BUNT_FILER_ENV: Final[str] = "FLODEN_ARBETARE_MAX_BUNT_FILER"

STANDARD_MAX_BUNT_MB: Final[int] = 2048
STANDARD_MAX_UPPACKAD_MB: Final[int] = 8192
STANDARD_MAX_BUNT_FILER: Final[int] = 100_000
_CHUNK_BYTES: Final[int] = 65_536
_LOKALA_VÄRDAR: Final[frozenset[str]] = frozenset({"127.0.0.1", "localhost", "::1"})


class BuntFel(ArbetareJobbFel):
    """Fel vid paketering, nedladdning, kontrollsummning eller säker uppackning av bunt."""


class HttpsKlientFel(ArbetareFel):
    """Transport- eller autentiseringsfel mot basserverns arbetar-API."""

    def __init__(self, meddelande: str, *, status_kod: int | None = None) -> None:
        super().__init__(meddelande)
        self.status_kod = status_kod


def _tvatta_hemlighet(text: str, hemlighet: str | None) -> str:
    ren = str(text)
    if hemlighet:
        ren = ren.replace(hemlighet, "[redakterad]")
    return sanera_feltext(ren)


def _pos_int_env(env: Mapping[str, str], namn: str, standard: int) -> int:
    raa = env.get(namn, "").strip()
    if not raa:
        return standard
    try:
        varde = int(raa)
    except ValueError as exc:
        raise ArbetareFel(f"{namn} måste vara ett heltal > 0, fick {raa!r}.") from exc
    if varde <= 0:
        raise ArbetareFel(f"{namn} måste vara > 0, fick {varde}.")
    return varde


def las_bunt_granser(miljo: Mapping[str, str] | None = None) -> tuple[int, int, int]:
    """Returnerar `(max_komprimerad_bytes, max_uppackad_bytes, max_filer)` ur miljön."""
    env = os.environ if miljo is None else miljo
    max_komp_mb = _pos_int_env(env, FLODEN_ARBETARE_MAX_BUNT_MB_ENV, STANDARD_MAX_BUNT_MB)
    max_upp_mb = _pos_int_env(
        env,
        FLODEN_ARBETARE_MAX_UPPACKAD_MB_ENV,
        max(STANDARD_MAX_UPPACKAD_MB, max_komp_mb * 4),
    )
    max_filer = _pos_int_env(env, FLODEN_ARBETARE_MAX_BUNT_FILER_ENV, STANDARD_MAX_BUNT_FILER)
    return max_komp_mb * 1024 * 1024, max_upp_mb * 1024 * 1024, max_filer


def _validera_relativ_arkivsokvag(namn: str) -> PurePosixPath:
    """Validerar en tar-medlems sökväg strikt (ingen `..`, absolut sökväg, `\\` eller NUL)."""
    if not namn or "\x00" in namn or "\\" in namn:
        raise BuntFel(f"Ogiltig sökväg i arkiv: {namn!r}.")
    if namn.startswith("/"):
        raise BuntFel(f"Absolut sökväg avvisad i arkiv: {namn!r}.")
    if len(namn) >= 2 and namn[1] == ":" and namn[0].isalpha():
        raise BuntFel(f"Enhetssökväg avvisad i arkiv: {namn!r}.")
    ren = namn
    while ren.startswith("./"):
        ren = ren[2:]
    if ren == "" or ren == ".":
        return PurePosixPath(".")
    delar = [d for d in ren.split("/") if d != ""]
    if any(d in (".", "..") for d in delar):
        raise BuntFel(f"Path traversal avvisad i arkiv: {namn!r}.")
    return PurePosixPath(*delar)


def skapa_deterministisk_tar_gz(
    kalla_mapp: Path,
    mal_tar_gz: Path,
    *,
    max_filer: int = STANDARD_MAX_BUNT_FILER,
    utelamna: Sequence[str] = (),
) -> tuple[str, int]:
    """Packar `kalla_mapp` deterministiskt som `.tar.gz` (PAX, sorterade, nollställd tid/ägare).

    Avvisar symlänkar i källmappen. Skriver atomärt och returnerar `(sha256_hex, storlek_byte)`.
    """
    rot = Path(kalla_mapp).resolve()
    if not rot.is_dir():
        raise BuntFel(f"Källmappen för bunten finns inte: {rot}")
    utelamna_mangd = {u.strip("/") for u in utelamna}

    filer: list[tuple[str, Path]] = []
    for p in rot.rglob("*"):
        if p.is_symlink():
            raise BuntFel(f"Symlänk avvisad vid buntpackning: {p.name}")
        if not p.is_file():
            continue
        rel = p.relative_to(rot).as_posix()
        if rel in utelamna_mangd:
            continue
        _validera_relativ_arkivsokvag(rel)
        filer.append((rel, p))

    filer.sort(key=lambda t: t[0])
    if len(filer) > max_filer:
        raise BuntFel(f"Bunten har för många filer ({len(filer)} > {max_filer}).")

    mal_tar_gz.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_namn = tempfile.mkstemp(prefix=".floden_bunt_", suffix=".tar.gz", dir=mal_tar_gz.parent)
    tmp_path = Path(tmp_namn)
    try:
        with (
            os.fdopen(fd, "wb") as raw_fh,
            gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, mtime=0) as gz_fh,
            tarfile.open(fileobj=gz_fh, mode="w", format=tarfile.PAX_FORMAT) as tar,
        ):
            for rel, fil in filer:
                st = fil.stat()
                info = tarfile.TarInfo(name=rel)
                info.size = int(st.st_size)
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                info.mode = 0o644
                with fil.open("rb") as in_fh:
                    tar.addfile(info, in_fh)
        os.replace(tmp_path, mal_tar_gz)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    return sha256_fil(mal_tar_gz), int(mal_tar_gz.stat().st_size)


def packa_upp_tar_gz_sakert(
    arkiv: Path,
    mal_mapp: Path,
    *,
    max_komprimerad_bytes: int | None = None,
    max_uppackad_bytes: int | None = None,
    max_filer: int | None = None,
    forvantad_sha256: str | None = None,
) -> list[Path]:
    """Packar upp `.tar.gz` säkert efter SHA-256- och storlekskontroll.

    Avvisar path traversal (`..`), absoluta sökvägar, symlänkar, hårda länkar, specialfiler,
    och överträdelser av strömmande byte- och filantalstak.
    """
    def_komp, def_upp, def_filer = las_bunt_granser()
    grans_komp = def_komp if max_komprimerad_bytes is None else int(max_komprimerad_bytes)
    grans_upp = def_upp if max_uppackad_bytes is None else int(max_uppackad_bytes)
    grans_filer = def_filer if max_filer is None else int(max_filer)

    if not arkiv.is_file():
        raise BuntFel(f"Arkivfilen finns inte: {arkiv}")
    storlek = int(arkiv.stat().st_size)
    if storlek > grans_komp:
        raise BuntFel(f"Arkivet är för stort ({storlek} B > {grans_komp} B).")
    if forvantad_sha256 is not None:
        faktisk = sha256_fil(arkiv)
        if faktisk.lower() != forvantad_sha256.lower():
            raise BuntFel(
                f"SHA-256-avvikelse för bunt: förväntade {forvantad_sha256}, fick {faktisk}."
            )

    rot = Path(mal_mapp).resolve()
    rot.mkdir(parents=True, exist_ok=True)
    ut_filer: list[Path] = []
    totalt_uppackat = 0
    antal_filer = 0

    try:
        with tarfile.open(arkiv, mode="r:gz") as tar:
            for medlem in tar:
                if (
                    medlem.issym()
                    or medlem.islnk()
                    or medlem.isdev()
                    or medlem.ischr()
                    or medlem.isblk()
                    or medlem.isfifo()
                ):
                    raise BuntFel(f"Otillåten arkivmedlem (länk/specialfil): {medlem.name!r}.")
                if not (medlem.isfile() or medlem.isdir()):
                    raise BuntFel(f"Okänd filtyp i arkiv: {medlem.name!r}.")

                rel = _validera_relativ_arkivsokvag(medlem.name)
                if rel == PurePosixPath("."):
                    continue
                mal_sokvag = (rot / Path(*rel.parts)).resolve()
                if not mal_sokvag.is_relative_to(rot):
                    raise BuntFel(f"Arkivsökväg pekar utanför arbetsroten: {medlem.name!r}.")

                if medlem.isdir():
                    mal_sokvag.mkdir(parents=True, exist_ok=True)
                    continue

                if medlem.size < 0:
                    raise BuntFel(f"Ogiltig filstorlek i arkiv: {medlem.name!r}.")
                antal_filer += 1
                if antal_filer > grans_filer:
                    raise BuntFel(f"Arkivet överskrider max antal filer ({grans_filer}).")
                if totalt_uppackat + medlem.size > grans_upp:
                    raise BuntFel(
                        f"Uppackad storlek överskrider taket ({grans_upp} B) vid {medlem.name!r}."
                    )

                mal_sokvag.parent.mkdir(parents=True, exist_ok=True)
                # Kontrollera att inga föräldrakataloger under rot är symlänkar.
                curr = mal_sokvag.parent
                while curr != rot:
                    if curr.is_symlink():
                        raise BuntFel(f"Symlänkad katalog avvisad: {curr.name!r}.")
                    curr = curr.parent

                kalla_stream = tar.extractfile(medlem)
                if kalla_stream is None:
                    raise BuntFel(f"Kunde inte läsa arkivmedlem: {medlem.name!r}.")
                with kalla_stream, mal_sokvag.open("wb") as ut_fh:
                    while True:
                        bit = kalla_stream.read(_CHUNK_BYTES)
                        if not bit:
                            break
                        totalt_uppackat += len(bit)
                        if totalt_uppackat > grans_upp:
                            raise BuntFel(
                                f"Uppackad bunt överskred taket ({grans_upp} B) under strömning."
                            )
                        ut_fh.write(bit)
                ut_filer.append(mal_sokvag)
    except (tarfile.TarError, gzip.BadGzipFile, EOFError, OSError) as exc:
        if isinstance(exc, BuntFel):
            raise
        raise BuntFel(f"Kunde inte packa upp arkiv: {exc}") from exc

    return ut_filer


def _validera_transport_url(
    url: str,
    *,
    tillat_osaker_http: bool = False,
    tillat_file_uri: bool = False,
    har_anpassad_oppnare: bool = False,
) -> urllib.parse.SplitResult:
    parsed = urllib.parse.urlsplit(url.strip())
    schema = parsed.scheme.lower()
    if schema == "https":
        if not parsed.netloc:
            raise HttpsKlientFel(f"Ogiltig HTTPS-URL (saknar värd): {url!r}")
        return parsed
    if schema == "http":
        host = (parsed.hostname or "").lower()
        if tillat_osaker_http and (host in _LOKALA_VÄRDAR or har_anpassad_oppnare):
            return parsed
        raise HttpsKlientFel(
            "Okrypterad HTTP nekas (endast HTTPS med TLS-verifiering tillåts i drift)."
        )
    if schema == "file" and tillat_file_uri:
        return parsed
    raise HttpsKlientFel(f"Otillåtet URL-schema {schema!r}; endast https:// tillåts.")


def ladda_ner_fil_sakert(
    url: str,
    mal: Path,
    *,
    max_bytes: int,
    forvantad_sha256: str | None = None,
    timeout_s: float = 120.0,
    ssl_context: ssl.SSLContext | None = None,
    oppnare: Callable[[urllib.request.Request, float], Any] | None = None,
    tillat_osaker_http: bool = False,
    tillat_file_uri: bool = False,
) -> tuple[str, int]:
    """Laddar ner en bunt atomärt via strömmande byte-tak och verifierar SHA-256."""
    parsed = _validera_transport_url(
        url,
        tillat_osaker_http=tillat_osaker_http,
        tillat_file_uri=tillat_file_uri,
        har_anpassad_oppnare=oppnare is not None,
    )
    mal.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_namn = tempfile.mkstemp(prefix=".floden_dl_", dir=mal.parent)
    tmp_path = Path(tmp_namn)
    hasher = hashlib.sha256()
    totalt = 0

    try:
        if parsed.scheme.lower() == "file":
            os.close(fd)
            kalla = Path(urllib.request.url2pathname(parsed.path))
            if not kalla.is_file():
                raise BuntFel(f"Källfilen för file://-URI saknas: {kalla.name}")
            storlek = int(kalla.stat().st_size)
            if storlek > max_bytes:
                raise BuntFel(
                    f"Nedladdningsbunt överskrider maxstorlek ({storlek} B > {max_bytes} B)."
                )
            with kalla.open("rb") as in_fh, tmp_path.open("wb") as ut_fh:
                while True:
                    bit = in_fh.read(_CHUNK_BYTES)
                    if not bit:
                        break
                    totalt += len(bit)
                    if totalt > max_bytes:
                        raise BuntFel(f"Nedladdningsbunt överskrider maxstorlek ({max_bytes} B).")
                    hasher.update(bit)
                    ut_fh.write(bit)
        else:
            req = urllib.request.Request(url, method="GET")
            ctx = ssl_context or ssl.create_default_context()

            def _oppnare(beg: urllib.request.Request, t: float) -> Any:
                if oppnare is not None:
                    return oppnare(beg, t)
                return urllib.request.urlopen(beg, timeout=t, context=ctx)  # noqa: S310

            with os.fdopen(fd, "wb") as ut_fh, _oppnare(req, timeout_s) as svar:
                cl_raw = None
                headers = getattr(svar, "headers", None)
                if headers is not None:
                    cl_raw = headers.get("Content-Length")
                if cl_raw is not None:
                    try:
                        if int(cl_raw) > max_bytes:
                            raise BuntFel(
                                "Inkommande bunt överskrider maxstorlek "
                                f"({cl_raw} B > {max_bytes} B)."
                            )
                    except ValueError:
                        pass
                while True:
                    bit = svar.read(_CHUNK_BYTES)
                    if not bit:
                        break
                    totalt += len(bit)
                    if totalt > max_bytes:
                        raise BuntFel(
                            f"Inkommande bunt överskrider maxstorlek ({max_bytes} B)."
                        )
                    hasher.update(bit)
                    ut_fh.write(bit)

        faktisk_sha = hasher.hexdigest()
        if forvantad_sha256 is not None and faktisk_sha.lower() != forvantad_sha256.lower():
            raise BuntFel(
                "SHA-256-avvikelse efter nedladdning: "
                f"förväntade {forvantad_sha256}, fick {faktisk_sha}."
            )
        os.replace(tmp_path, mal)
        return faktisk_sha, totalt
    except BaseException as exc:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        if isinstance(exc, BuntFel | HttpsKlientFel):
            raise
        raise BuntFel(f"Kunde inte ladda ner bunt: {sanera_feltext(exc)}") from exc


def ladda_upp_fil_presigned(
    lokal_fil: Path,
    put_url: str,
    *,
    timeout_s: float = 300.0,
    ssl_context: ssl.SSLContext | None = None,
    oppnare: Callable[[urllib.request.Request, float], Any] | None = None,
    tillat_osaker_http: bool = False,
    tillat_file_uri: bool = False,
) -> None:
    """Laddar upp en färdig bunt via kortlivad presignerad PUT-URL."""
    parsed = _validera_transport_url(
        put_url,
        tillat_osaker_http=tillat_osaker_http,
        tillat_file_uri=tillat_file_uri,
        har_anpassad_oppnare=oppnare is not None,
    )
    if not lokal_fil.is_file():
        raise BuntFel(f"Resultatbunt saknas före uppladdning: {lokal_fil}")

    if parsed.scheme.lower() == "file":
        mal = Path(urllib.request.url2pathname(parsed.path))
        mal.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_namn = tempfile.mkstemp(prefix=".floden_put_", dir=mal.parent)
        tmp_path = Path(tmp_namn)
        try:
            os.close(fd)
            shutil.copyfile(lokal_fil, tmp_path)
            os.replace(tmp_path, mal)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        return

    data = lokal_fil.read_bytes()
    req = urllib.request.Request(put_url, data=data, method="PUT")
    req.add_header("Content-Type", "application/gzip")
    req.add_header("Content-Length", str(len(data)))
    ctx = ssl_context or ssl.create_default_context()

    try:
        if oppnare is not None:
            with oppnare(req, timeout_s):
                return
        with urllib.request.urlopen(req, timeout=timeout_s, context=ctx):  # noqa: S310
            return
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, TimeoutError) as exc:
        raise BuntFel(f"Uppladdning av resultatbunt misslyckades: {sanera_feltext(exc)}") from exc


@dataclass(frozen=True)
class LeasatHttpsJobb:
    """Leasat jobb från basserverns `/api/arbetare/lease`."""

    jobb_id: str
    typ: str
    projekt_id: str
    nyttolast: dict[str, Any]
    lease_utgar_utc: float
    indata_urler: dict[str, dict[str, Any]] = field(default_factory=dict)
    resultat_url: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HttpsJobbKontext:
    """Körkontext för en HTTPS-arbetare."""

    arbetare_id: str
    enhet: BackendNamn
    arbetsrot: Path
    stopp_event: threading.Event
    lease_forlorad: threading.Event


HttpsJobbExekverare = Callable[
    [LeasatHttpsJobb, Path, Path, HttpsJobbKontext],
    JobbKorUtfall | Mapping[str, Any] | None,
]


class HttpsJobbKlient:
    """HTTP/TLS-klient för fristående arbetare mot basserverns `/api/arbetare/*`."""

    def __init__(
        self,
        server_url: str,
        token: str,
        *,
        timeout_s: float = 30.0,
        ssl_context: ssl.SSLContext | None = None,
        oppnare: Callable[[urllib.request.Request, float], Any] | None = None,
        tillat_osaker_http: bool = False,
        tillat_file_uri: bool = False,
    ) -> None:
        raa_url = server_url.strip().rstrip("/")
        if not raa_url:
            raise HttpsKlientFel("Server-URL saknas för HTTPS-arbetare.")
        if not token or not isinstance(token, str) or not token.strip():
            raise HttpsKlientFel(f"{FLODEN_ARBETARE_API_TOKEN_ENV} saknas.")
        _validera_transport_url(
            raa_url,
            tillat_osaker_http=tillat_osaker_http,
            tillat_file_uri=False,
            har_anpassad_oppnare=oppnare is not None,
        )
        self._server_url = raa_url
        self.__token = token.strip()
        self._timeout_s = float(timeout_s)
        self._ssl_context = ssl_context or ssl.create_default_context()
        self._oppnare = oppnare
        self._tillat_osaker_http = bool(tillat_osaker_http)
        self._tillat_file_uri = bool(tillat_file_uri)

    @property
    def server_url(self) -> str:
        return self._server_url

    @property
    def ssl_context(self) -> ssl.SSLContext:
        return self._ssl_context

    @property
    def oppnare(self) -> Callable[[urllib.request.Request, float], Any] | None:
        return self._oppnare

    @property
    def tillat_osaker_http(self) -> bool:
        return self._tillat_osaker_http

    @property
    def tillat_file_uri(self) -> bool:
        return self._tillat_file_uri

    def __repr__(self) -> str:
        return f"HttpsJobbKlient(server_url={self._server_url!r}, token=[redakterad])"

    def _anropa_json(
        self,
        sokvag: str,
        kropp: Mapping[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self._server_url}{sokvag}"
        data = json.dumps(dict(kropp), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Authorization", f"Bearer {self.__token}")
        req.add_header("Content-Type", "application/json; charset=utf-8")
        req.add_header("Accept", "application/json")
        try:
            if self._oppnare is not None:
                with self._oppnare(req, self._timeout_s) as svar:
                    status = int(getattr(svar, "status", 200))
                    raa = svar.read()
            else:
                with urllib.request.urlopen(  # noqa: S310
                    req, timeout=self._timeout_s, context=self._ssl_context
                ) as svar:
                    status = int(getattr(svar, "status", 200))
                    raa = svar.read()
        except urllib.error.HTTPError as exc:
            detalj = ""
            with contextlib.suppress(Exception):
                fel_body = exc.read(4096).decode("utf-8", "replace")
                fel_obj = json.loads(fel_body)
                if isinstance(fel_obj, Mapping):
                    detalj = str(fel_obj.get("fel", ""))
            meddelande = _tvatta_hemlighet(
                f"Servern svarade {exc.code} på {sokvag}: {detalj or exc.reason}",
                self.__token,
            )
            if int(exc.code) == 409:
                raise LeaseOgiltigFel(meddelande) from None
            raise HttpsKlientFel(meddelande, status_kod=int(exc.code)) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            orsak = getattr(exc, "reason", exc)
            raise HttpsKlientFel(
                _tvatta_hemlighet(f"Kunde inte nå {sokvag}: {orsak}", self.__token)
            ) from None

        if status == 204 or not raa.strip():
            return status, {}
        try:
            tolkat = json.loads(raa.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HttpsKlientFel(f"Ogiltig JSON från {sokvag}.") from None
        if not isinstance(tolkat, dict):
            raise HttpsKlientFel(f"Oväntat JSON-svar från {sokvag}.")
        return status, tolkat

    def leasa_nasta(
        self,
        arbetare_id: str,
        *,
        typer: Sequence[str] | None = None,
        lease_s: int = STANDARD_LEASE_SEKUNDER,
    ) -> LeasatHttpsJobb | None:
        kropp: dict[str, Any] = {
            "arbetare_id": arbetare_id,
            "lease_s": int(lease_s),
        }
        if typer is not None:
            kropp["typer"] = list(typer)
        status, svar = self._anropa_json("/api/arbetare/lease", kropp)
        if status == 204 or not svar or svar.get("jobb") is None and "jobb_id" not in svar:
            return None
        return LeasatHttpsJobb(
            jobb_id=str(svar["jobb_id"]),
            typ=str(svar["typ"]),
            projekt_id=str(svar.get("projekt_id", "lokal")),
            nyttolast=dict(svar.get("nyttolast") or {}),
            lease_utgar_utc=float(svar["lease_utgar_utc"]),
            indata_urler={
                str(k): dict(v) for k, v in dict(svar.get("indata_urler") or {}).items()
            },
            resultat_url=dict(svar.get("resultat_url") or {}),
        )

    def fornya_lease(
        self,
        jobb_id: str,
        arbetare_id: str,
        *,
        lease_s: int = STANDARD_LEASE_SEKUNDER,
    ) -> float:
        _, svar = self._anropa_json(
            f"/api/arbetare/jobb/{urllib.parse.quote(jobb_id, safe='')}/heartbeat",
            {"arbetare_id": arbetare_id, "lease_s": int(lease_s)},
        )
        return float(svar["lease_utgar_utc"])

    def slutfor(
        self,
        jobb_id: str,
        arbetare_id: str,
        *,
        resultat_nyckel: str,
        resultat_sha256: str,
        faktisk_kostnad_sek: float = 0.0,
        resultat_meta: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        _, svar = self._anropa_json(
            f"/api/arbetare/jobb/{urllib.parse.quote(jobb_id, safe='')}/slutfor",
            {
                "arbetare_id": arbetare_id,
                "resultat_nyckel": resultat_nyckel,
                "resultat_sha256": resultat_sha256,
                "faktisk_kostnad_sek": float(faktisk_kostnad_sek),
                "resultat_meta": dict(resultat_meta or {}),
            },
        )
        return svar

    def misslyckad(
        self,
        jobb_id: str,
        arbetare_id: str,
        feltext: str,
        *,
        faktisk_kostnad_sek: float = 0.0,
        aterko_om_forsok_kvar: bool = False,
    ) -> dict[str, Any]:
        _, svar = self._anropa_json(
            f"/api/arbetare/jobb/{urllib.parse.quote(jobb_id, safe='')}/misslyckad",
            {
                "arbetare_id": arbetare_id,
                "feltext": sanera_feltext(feltext),
                "faktisk_kostnad_sek": float(faktisk_kostnad_sek),
                "aterko_om_forsok_kvar": bool(aterko_om_forsok_kvar),
            },
        )
        return svar


class _HttpsLeaseHeartbeat:
    """Bakgrundstråd som förnyar jobbets lease via HTTPS och alltid joinas i `finally`."""

    def __init__(
        self,
        klient: HttpsJobbKlient,
        jobb_id: str,
        arbetare_id: str,
        lease_s: int,
        intervall_s: float,
    ) -> None:
        self._klient = klient
        self._jobb_id = jobb_id
        self._arbetare_id = arbetare_id
        self._lease_s = lease_s
        self._intervall_s = max(_MIN_HEARTBEAT_S, intervall_s)
        self._stopp = threading.Event()
        self.lease_forlorad = threading.Event()
        self._lock = threading.Lock()
        self._antal_fornyelser = 0
        self._trad: threading.Thread | None = None

    @property
    def antal_fornyelser(self) -> int:
        with self._lock:
            return self._antal_fornyelser

    def starta(self) -> None:
        self._stopp.clear()
        self._trad = threading.Thread(
            target=self._loop,
            name=f"floden-https-hb-{self._jobb_id}",
            daemon=True,
        )
        self._trad.start()

    def stoppa(self, timeout_s: float = 2.0) -> None:
        self._stopp.set()
        trad = self._trad
        if trad is not None and trad is not threading.current_thread():
            trad.join(timeout=timeout_s)
        self._trad = None

    def _loop(self) -> None:
        while not self._stopp.wait(self._intervall_s):
            try:
                self._klient.fornya_lease(
                    self._jobb_id,
                    self._arbetare_id,
                    lease_s=self._lease_s,
                )
                with self._lock:
                    self._antal_fornyelser += 1
            except LeaseOgiltigFel as exc:
                self.lease_forlorad.set()
                _logg.warning(
                    "HTTPS-lease förlorad för jobb %s: %s", self._jobb_id, sanera_feltext(exc)
                )
                return
            except Exception as exc:  # noqa: BLE001 - tillfälligt fel får inte döda heartbeat-tråd
                _logg.warning(
                    "Tillfälligt fel vid HTTPS-heartbeat för jobb %s: %s",
                    self._jobb_id,
                    sanera_feltext(exc),
                )


def _standard_https_exekverare(
    jobb: LeasatHttpsJobb,
    indata_mapp: Path,
    ut_mapp: Path,
    kontext: HttpsJobbKontext,
) -> JobbKorUtfall:
    """Kör en uppackad K20-bunt (`fraga.json`/`fraga.toml`) eller K52 `uppstroms_forberakning`."""
    if jobb.nyttolast.get("uppdrag") == "uppstroms_forberakning":
        from sankgraf.uppstroms import UppstromsFel, forbered_geografi_eller_koa

        if kontext.stopp_event.is_set():
            raise ArbetareAvbrutenFel("Avbröts före uppströmsförberäkning.")
        dataklass_raw = str(jobb.nyttolast.get("dataklass", "")).strip()
        if dataklass_raw != "oppet":
            raise ArbetareJobbFel(
                "uppstroms_forberakning tillåts bara för öppna data (dataklass='oppet'), "
                f"fick {dataklass_raw!r}."
            )
        regn_raw = jobb.nyttolast.get("regn_m")
        if isinstance(regn_raw, bool) or not isinstance(regn_raw, int | float):
            raise ArbetareJobbFel("uppstroms_forberakning kräver giltigt numeriskt fält 'regn_m'.")
        regn_m = float(regn_raw)
        if not math.isfinite(regn_m) or regn_m <= 0.0:
            raise ArbetareJobbFel(f"uppstroms_forberakning: regn_m måste vara > 0, fick {regn_m}.")
        k1_rot = (
            indata_mapp / "k1"
            if (indata_mapp / "k1").is_dir() and any((indata_mapp / "k1").glob("*/mark.tif"))
            else indata_mapp
        )
        if not any(k1_rot.glob("*/mark.tif")):
            raise ArbetareJobbFel("Uppackad K1-bunt saknar rutor med mark.tif.")
        anvand_rust = (
            bool(jobb.nyttolast["anvand_rust"])
            if jobb.nyttolast.get("anvand_rust") is not None
            else None
        )
        try:
            lokal = forbered_geografi_eller_koa(
                k1_rot,
                ut_mapp,
                regn_m=regn_m,
                takvatten=bool(jobb.nyttolast.get("takvatten", True)),
                takvatten_andel_ledning=float(jobb.nyttolast.get("takvatten_andel_ledning", 0.0)),
                anvand_rust=anvand_rust,
                max_celler=10**12,
            )
        except UppstromsFel as exc:
            raise ArbetareJobbFel(f"Uppströmsförberäkning misslyckades: {exc}") from exc
        return JobbKorUtfall(
            faktisk_kostnad_sek=0.0,
            resultat_meta={
                "typ": jobb.typ,
                "uppdrag": "uppstroms_forberakning",
                "enhet": kontext.enhet,
                "antal_celler": int(lokal["antal_celler"]),
                "meta": lokal["meta"],
            },
        )

    from karna.korplan import kor_utredning, planera
    from karna.resultatcache import ResultatCache
    from karna.utredning import las_fraga

    if kontext.stopp_event.is_set():
        raise ArbetareAvbrutenFel("Avbröts före körning.")

    fraga_rel_raw = jobb.nyttolast.get("fraga_rel")
    kandidater: list[Path] = []
    if isinstance(fraga_rel_raw, str) and fraga_rel_raw.strip():
        rel = _validera_relativ_arkivsokvag(fraga_rel_raw.strip())
        kandidater.append((indata_mapp / Path(*rel.parts)).resolve())
    kandidater.extend(
        [
            indata_mapp / "fraga.json",
            indata_mapp / "fraga.toml",
        ]
    )
    fraga_fil = next(
        (
            k
            for k in kandidater
            if k.is_file() and k.resolve().is_relative_to(indata_mapp.resolve())
        ),
        None,
    )
    if fraga_fil is None:
        raise ArbetareJobbFel("Uppackad bunt saknar fraga.json eller fraga.toml.")

    fraga = las_fraga(fraga_fil)
    cache_mapp = ut_mapp / "cache"
    resultat_mapp = ut_mapp / "resultat"
    cache = ResultatCache(cache_mapp)
    plan = planera(fraga, cache)
    if kontext.stopp_event.is_set():
        raise ArbetareAvbrutenFel("Avbröts före exekvering av plan.")
    kor_utredning(fraga, cache, resultat_mapp, plan=plan)

    return JobbKorUtfall(
        faktisk_kostnad_sek=0.0,
        resultat_meta={
            "typ": jobb.typ,
            "enhet": kontext.enhet,
            "antal_planjobb": len(plan.jobb),
        },
    )


def _normalisera_utfall(raw: JobbKorUtfall | Mapping[str, Any] | None) -> JobbKorUtfall:
    if raw is None:
        return JobbKorUtfall()
    if isinstance(raw, JobbKorUtfall):
        return raw
    if isinstance(raw, Mapping):
        return JobbKorUtfall(faktisk_kostnad_sek=0.0, resultat_meta=dict(raw))
    raise ArbetareJobbFel(
        f"Exekveraren returnerade ogiltig utfallstyp: {type(raw).__name__}."
    )


def kor_https_arbetare(
    klient: HttpsJobbKlient,
    *,
    arbetare_id: str | None = None,
    enhet: str = "auto",
    exekverare: HttpsJobbExekverare | None = None,
    typer: Sequence[str] | None = None,
    intervall_s: float = STANDARD_POLL_INTERVALL_S,
    lease_s: int = STANDARD_LEASE_SEKUNDER,
    heartbeat_intervall_s: float | None = None,
    en_gang: bool = False,
    max_jobb: int | None = None,
    stopp_event: threading.Event | None = None,
    installera_signaler: bool = True,
    arbetsrot: Path | None = None,
) -> ArbetareResultat:
    """Kör pull-arbetarloopen över HTTPS mot basservern med presignerade URL:er."""
    if not math.isfinite(intervall_s) or intervall_s <= 0.0:
        raise ArbetareFel(f"intervall_s måste vara ändligt och > 0, fick {intervall_s!r}.")
    if isinstance(lease_s, bool) or not isinstance(lease_s, int) or lease_s <= 0:
        raise ArbetareFel(f"lease_s måste vara ett heltal > 0, fick {lease_s!r}.")
    if heartbeat_intervall_s is not None and (
        not math.isfinite(heartbeat_intervall_s) or heartbeat_intervall_s <= 0.0
    ):
        raise ArbetareFel(
            f"heartbeat_intervall_s måste vara ändligt och > 0, fick {heartbeat_intervall_s!r}."
        )
    if max_jobb is not None and (
        isinstance(max_jobb, bool) or not isinstance(max_jobb, int) or max_jobb < 1
    ):
        raise ArbetareFel(f"max_jobb måste vara ett heltal >= 1, fick {max_jobb!r}.")
    if typer is not None:
        if not typer:
            raise ArbetareFel("typer får inte vara tom.")
        for t in typer:
            if t not in TILLATNA_JOBBTYPER:
                raise ArbetareFel(f"Ogiltig jobbtyp {t!r}.")

    vald_enhet = los_enhet(enhet)
    eff_id = standard_arbetare_id() if arbetare_id is None else arbetare_id
    eff_hb_s = (
        float(heartbeat_intervall_s)
        if heartbeat_intervall_s is not None
        else max(_MIN_HEARTBEAT_S, lease_s / 2.0)
    )
    eff_stopp = stopp_event if stopp_event is not None else threading.Event()
    eff_exekverare: HttpsJobbExekverare = (
        exekverare if exekverare is not None else _standard_https_exekverare
    )
    eff_max_jobb = 1 if en_gang else max_jobb
    max_komp_b, max_upp_b, max_filer = las_bunt_granser()

    gamla_signaler: dict[signal.Signals, Any] = {}
    i_huvudtrad = threading.current_thread() is threading.main_thread()
    if installera_signaler and i_huvudtrad:

        def _hantera_signal(signum: int, _frame: Any) -> None:
            _logg.info(
                "HTTPS-arbetare %s tog emot stoppsignal (%d); avslutar rent.", eff_id, signum
            )
            eff_stopp.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            gamla_signaler[sig] = signal.getsignal(sig)
            signal.signal(sig, _hantera_signal)

    t0 = time.monotonic()
    antal_behandlade = 0
    antal_klara = 0
    antal_misslyckade = 0
    antal_avbrutna = 0
    antal_heartbeats = 0
    avslut: Literal["en_gang", "max_jobb", "stoppad", "tom_ko"] = "stoppad"

    try:
        while True:
            if eff_stopp.is_set():
                avslut = "stoppad"
                break
            if eff_max_jobb is not None and antal_behandlade >= eff_max_jobb:
                avslut = "en_gang" if en_gang else "max_jobb"
                break

            jobb = klient.leasa_nasta(eff_id, typer=typer, lease_s=lease_s)
            if jobb is None:
                if en_gang:
                    avslut = "tom_ko"
                    break
                if eff_stopp.wait(intervall_s):
                    avslut = "stoppad"
                    break
                continue

            antal_behandlade += 1
            hb = _HttpsLeaseHeartbeat(klient, jobb.jobb_id, eff_id, lease_s, eff_hb_s)
            hb.starta()
            bas_tmp = str(arbetsrot) if arbetsrot is not None else None
            if arbetsrot is not None:
                arbetsrot.mkdir(parents=True, exist_ok=True)
            jobb_tmp = Path(tempfile.mkdtemp(prefix=f"floden_https_{jobb.jobb_id}_", dir=bas_tmp))

            avbrutet = False
            fel_att_rapportera: str | None = None
            utfall: JobbKorUtfall | None = None
            res_sha = ""
            res_nyckel = str(
                jobb.resultat_url.get("nyckel")
                or f"arbetare/resultat/{jobb.jobb_id}/resultat.tar.gz"
            )

            try:
                indata_mapp = jobb_tmp / "indata"
                ut_mapp = jobb_tmp / "ut"
                dl_mapp = jobb_tmp / "nedladdat"
                indata_mapp.mkdir(parents=True, exist_ok=True)
                ut_mapp.mkdir(parents=True, exist_ok=True)
                dl_mapp.mkdir(parents=True, exist_ok=True)

                for idx, (_nyckel, spec) in enumerate(sorted(jobb.indata_urler.items())):
                    if eff_stopp.is_set():
                        raise ArbetareAvbrutenFel("Avbröts under hämtning av indata.")
                    get_url = str(spec.get("get_url", ""))
                    sha_raw = spec.get("sha256")
                    sha = (
                        str(sha_raw).strip()
                        if isinstance(sha_raw, str) and sha_raw.strip()
                        else None
                    )
                    arkiv_fil = dl_mapp / f"bunt_{idx}.tar.gz"
                    ladda_ner_fil_sakert(
                        get_url,
                        arkiv_fil,
                        max_bytes=max_komp_b,
                        forvantad_sha256=sha,
                        ssl_context=klient.ssl_context,
                        oppnare=klient.oppnare,
                        tillat_osaker_http=klient.tillat_osaker_http,
                        tillat_file_uri=klient.tillat_file_uri,
                    )
                    packa_upp_tar_gz_sakert(
                        arkiv_fil,
                        indata_mapp,
                        max_komprimerad_bytes=max_komp_b,
                        max_uppackad_bytes=max_upp_b,
                        max_filer=max_filer,
                        forvantad_sha256=sha,
                    )

                kontext = HttpsJobbKontext(
                    arbetare_id=eff_id,
                    enhet=vald_enhet,
                    arbetsrot=jobb_tmp,
                    stopp_event=eff_stopp,
                    lease_forlorad=hb.lease_forlorad,
                )
                utfall = _normalisera_utfall(eff_exekverare(jobb, indata_mapp, ut_mapp, kontext))

                if eff_stopp.is_set():
                    raise ArbetareAvbrutenFel("Avbröts innan resultatuppladdning.")
                if hb.lease_forlorad.is_set():
                    raise LeaseOgiltigFel("Lease förlorad under exekvering.")

                put_url = str(jobb.resultat_url.get("put_url", ""))
                if not put_url:
                    raise BuntFel("Lease-svaret saknar resultat_url.put_url.")
                res_arkiv = jobb_tmp / "resultat.tar.gz"
                res_sha, res_byte = skapa_deterministisk_tar_gz(
                    ut_mapp, res_arkiv, max_filer=max_filer
                )
                if res_byte > max_komp_b:
                    raise BuntFel(
                        f"Resultatbunten överstiger maxstorlek ({res_byte} B > {max_komp_b} B)."
                    )
                ladda_upp_fil_presigned(
                    res_arkiv,
                    put_url,
                    ssl_context=klient.ssl_context,
                    oppnare=klient.oppnare,
                    tillat_osaker_http=klient.tillat_osaker_http,
                    tillat_file_uri=klient.tillat_file_uri,
                )
            except (ArbetareAvbrutenFel, KeyboardInterrupt):
                avbrutet = True
                eff_stopp.set()
            except Exception as exc:  # noqa: BLE001 - giftigt jobb får aldrig krascha arbetaren
                fel_att_rapportera = sanera_feltext(exc)
            finally:
                hb.stoppa()
                antal_heartbeats += hb.antal_fornyelser
                shutil.rmtree(jobb_tmp, ignore_errors=True)

            if avbrutet:
                with contextlib.suppress(LeaseOgiltigFel, HttpsKlientFel):
                    klient.misslyckad(
                        jobb.jobb_id,
                        eff_id,
                        "Arbetaren avbröts under kontrollerad nedstängning; leasen släppt.",
                        faktisk_kostnad_sek=0.0,
                        aterko_om_forsok_kvar=True,
                    )
                antal_avbrutna += 1
                avslut = "stoppad"
                break

            if fel_att_rapportera is not None:
                _logg.warning("HTTPS-jobb %s misslyckades: %s", jobb.jobb_id, fel_att_rapportera)
                with contextlib.suppress(LeaseOgiltigFel, HttpsKlientFel):
                    klient.misslyckad(
                        jobb.jobb_id,
                        eff_id,
                        fel_att_rapportera,
                        faktisk_kostnad_sek=0.0,
                        aterko_om_forsok_kvar=False,
                    )
                antal_misslyckade += 1
                continue

            assert utfall is not None
            try:
                klient.slutfor(
                    jobb.jobb_id,
                    eff_id,
                    resultat_nyckel=res_nyckel,
                    resultat_sha256=res_sha,
                    faktisk_kostnad_sek=utfall.faktisk_kostnad_sek,
                    resultat_meta=utfall.resultat_meta,
                )
                antal_klara += 1
            except (LeaseOgiltigFel, HttpsKlientFel) as exc:
                _logg.warning(
                    "Kunde inte slutföra HTTPS-jobb %s: %s", jobb.jobb_id, sanera_feltext(exc)
                )
                antal_misslyckade += 1

            if en_gang:
                avslut = "en_gang"
                break
    finally:
        for sig, gammal in gamla_signaler.items():
            signal.signal(sig, gammal)

    return ArbetareResultat(
        arbetare_id=eff_id,
        enhet=vald_enhet,
        lagring_typ="https",
        antal_behandlade=antal_behandlade,
        antal_klara=antal_klara,
        antal_misslyckade=antal_misslyckade,
        antal_avbrutna=antal_avbrutna,
        antal_heartbeats=antal_heartbeats,
        avslutningsorsak=avslut,
        kortid_s=time.monotonic() - t0,
    )


__all__ = [
    "BuntFel",
    "FLODEN_ARBETARE_API_TOKEN_ENV",
    "FLODEN_ARBETARE_MAX_BUNT_FILER_ENV",
    "FLODEN_ARBETARE_MAX_BUNT_MB_ENV",
    "FLODEN_ARBETARE_MAX_UPPACKAD_MB_ENV",
    "FLODEN_ARBETARE_SERVER_URL_ENV",
    "HttpsJobbExekverare",
    "HttpsJobbKlient",
    "HttpsJobbKontext",
    "HttpsKlientFel",
    "LeasatHttpsJobb",
    "STANDARD_MAX_BUNT_FILER",
    "STANDARD_MAX_BUNT_MB",
    "STANDARD_MAX_UPPACKAD_MB",
    "kor_https_arbetare",
    "ladda_ner_fil_sakert",
    "ladda_upp_fil_presigned",
    "las_bunt_granser",
    "packa_upp_tar_gz_sakert",
    "skapa_deterministisk_tar_gz",
]
