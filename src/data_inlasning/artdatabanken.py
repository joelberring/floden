# ruff: noqa: E501
"""Klient för SLU Artdatabanken Species Observation System (SOS) API v1 med hård OSL- och PII-spärr.

Säkerhetsinvarianter (OSL 20 kap. 1 § och `AGENTS.md`):
1. Strikt HTTPS + värd-allowlist (`api.artdatabanken.se`). API-nyckeln skickas enbart i
   headern `Ocp-Apim-Subscription-Key` och skrivs ALDRIG till loggar, felmeddelanden,
   returvärden eller manifest.
2. Begär enbart publika observationer av rödlistade (`NT, VU, EN, CR, RE`) och/eller fridlysta
   arter inom kärna + buffert (förval senaste 10 år).
3. **Hård klient-side OSL-spärr (fail-closed):** Varje observation där någon flagga indikerar
   skyddsklassning, sekretess eller diffusering (`isProtected`, `protected`, `sensitive`,
   `diffused`, `coordinateUncertaintyInMeters >= 5000`, `blurRadius > 0`, `accessLevel != public`,
   `informationWithheld`, `dataGeneralizations` m.fl.) **kastas ovillkorligt**: inga koordinater
   eller artuppgifter sparas för posten, den räknas enbart i den anonyma heltalsräknaren
   `antal_skyddsklassade_filtrerade`.
4. **0 PII:** Observatörsnamn (`recordedBy`, `reportedBy`, `user`, `email`), kommentarer och
   fria fritextfält läses/sparas ALDRIG — enbart explicit tillåtna fält (`taxon_id`,
   `svenskt_namn`, `vetenskapligt_namn`, `rodlistekategori`, `fridlyst`, `fyndar`,
   `osakerhet_m`, `e_m`, `n_m` i EPSG:3011).
5. Returnerar alltid den obligatoriska ansvarsvarningen `OSL_VARNING`.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from shapely.geometry import Point, box

from data_inlasning.cache import DataInlasningFel
from gemensamt.hash import sha256_bytes
from gemensamt.koordinater import EPSG_INTERN, transformera

EPSG_WGS84: Final[int] = 4326
EPSG_SWEREF99_TM: Final[int] = 3006

ARTDATABANKEN_SOS_BAS_URL: Final[str] = "https://api.artdatabanken.se/species-observation-system/v1"
TILLATNA_ARTDATABANKEN_VARDAR: Final[frozenset[str]] = frozenset({"api.artdatabanken.se"})

RODLISTEKATEGORIER: Final[frozenset[str]] = frozenset({"NT", "VU", "EN", "CR", "RE"})
ALLA_RODLISTEKODER: Final[frozenset[str]] = frozenset({"LC", "NT", "VU", "EN", "CR", "RE", "DD", "NE", "NA"})
MAX_TILLATEN_OSAKERHET_M: Final[float] = 5000.0
OSL_VARNING: Final[str] = (
    "Sekretessprövade skyddsklassade arter ingår inte — kontrollera alltid via behörig ekolog eller Länsstyrelsen."
)

# Nycklar (gemener) vars sanningsvärde eller icke-tomma sträng indikerar skyddsklassning/diffusering.
_OSL_BOOL_NYCKLAR: Final[frozenset[str]] = frozenset(
    {
        "isprotected",
        "protected",
        "issensitive",
        "sensitive",
        "diffused",
        "isdiffused",
        "ishidden",
        "hidden",
        "isconfidential",
        "confidential",
        "isredacted",
        "redacted",
        "obscured",
        "isobscured",
        "generalized",
        "isgeneralized",
        "skyddsklassad",
        "sekretess",
        "diffuserad",
        "issensitivespecies",
        "hasprotectedlocation",
        "sensitiveobservation",
        "issensitiveobservation",
        "obscuredcoordinates",
        "coordinatesobscured",
        "hasprotectedcoordinates",
    }
)
_OSL_TEXT_NYCKLAR: Final[frozenset[str]] = frozenset(
    {
        "informationwithheld",
        "datageneralizations",
        "protectionreason",
        "sensitivityreason",
    }
)
_OSL_RADIE_NYCKLAR: Final[frozenset[str]] = frozenset(
    {
        "blurradius",
        "blurradiusinmeters",
        "diffusionradius",
        "diffusionradiusinmeters",
        "diffusiongridsize",
        "generalizationmeters",
    }
)
_OSL_OSAKERHET_NYCKLAR: Final[frozenset[str]] = frozenset(
    {
        "coordinateuncertaintyinmeters",
        "accuracy",
        "uncertaintyinmeters",
        "coordinateaccuracy",
        "osakerhet_m",
    }
)
_RETRY_HTTP_KODER: Final[frozenset[int]] = frozenset({429, 502, 503, 504})
_DJUP_PAGINERING_HTTP_KODER: Final[frozenset[int]] = frozenset({400, 413, 422})
_OSL_ACCESS_NYCKLAR: Final[frozenset[str]] = frozenset(
    {
        "accesslevel",
        "publicationaccess",
        "visibility",
    }
)
_OSL_NIVA_NYCKLAR: Final[frozenset[str]] = frozenset(
    {
        "sensitivitylevel",
        "protectionlevel",
        "securitylevel",
        "skyddsklass",
    }
)
_PUBLIKA_ACCESSVARDEN: Final[frozenset[str]] = frozenset({"public", "open", "publik", "öppen"})
_PUBLIKA_ACCESSRIGHTS_IDS: Final[frozenset[int]] = frozenset({0, 2, 3, 4})
_PUBLIKA_ACCESSRIGHTS_TEXT: Final[frozenset[str]] = frozenset(
    {"free usage", "free to use", "cc0", "cc by", "cc by-nc", "cc by nc", "0", "2", "3", "4"}
)
_SOS_OUTPUT_FIELDS: Final[tuple[str, ...]] = (
    "sensitive",
    "isGeneralized",
    "diffusionStatus",
    "accessRights",
    "dataGeneralizations",
    "informationWithheld",
    "occurrence.sensitivityReason",
    "taxon.attributes.redlistCategoryDerived",
)
_LSID_TAXON_RE: Final[re.Pattern[str]] = re.compile(r":(\d+)$")
_OPROTECTED_NIVAVARDEN: Final[frozenset[str]] = frozenset(
    {"", "0", "none", "false", "public", "open", "ej skyddsklassad", "unprotected"}
)
_FALSKA_STRANGAR: Final[frozenset[str]] = frozenset({"", "0", "false", "no", "nej", "none", "null"})
_EPOST_RE: Final[re.Pattern[str]] = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_AR_RE: Final[re.Pattern[str]] = re.compile(r"\b((?:19|20)\d{2})\b")

SosHamtareFn = Callable[..., bytes]


class ArtdatabankenFel(DataInlasningFel):
    """Fel vid anrop eller tolkning mot SLU Artdatabanken SOS API (innehåller aldrig API-nyckel)."""


@dataclass(frozen=True)
class PubliktArtfynd:
    """Ett publikt, dataminimerat artfynd utan PII eller skyddsklassade koordinater (EPSG:3011)."""

    taxon_id: int
    svenskt_namn: str
    vetenskapligt_namn: str
    rodlistekategori: str | None
    fridlyst: bool
    fyndar: int
    osakerhet_m: float | None
    e_m: float
    n_m: float

    def som_geojson_feature(self) -> dict[str, Any]:
        return {
            "type": "Feature",
            "properties": {
                "taxon_id": self.taxon_id,
                "svenskt_namn": self.svenskt_namn,
                "vetenskapligt_namn": self.vetenskapligt_namn,
                "rodlistekategori": self.rodlistekategori,
                "fridlyst": self.fridlyst,
                "fyndar": self.fyndar,
                "osakerhet_m": self.osakerhet_m,
            },
            "geometry": {
                "type": "Point",
                "coordinates": [round(self.e_m, 2), round(self.n_m, 2)],
            },
        }


@dataclass(frozen=True)
class ArtSammanfattning:
    """Samlad post per unik rödlistad/fridlyst art bland publika fynd (0 PII)."""

    taxon_id: int
    svenskt_namn: str
    vetenskapligt_namn: str
    rodlistekategori: str | None
    fridlyst: bool
    antal_fynd: int
    senaste_fyndar: int
    minsta_avstand_m: float

    def som_dict(self) -> dict[str, Any]:
        return {
            "taxon_id": self.taxon_id,
            "svenskt_namn": self.svenskt_namn,
            "vetenskapligt_namn": self.vetenskapligt_namn,
            "rodlistekategori": self.rodlistekategori,
            "fridlyst": self.fridlyst,
            "antal_fynd": self.antal_fynd,
            "senaste_fyndar": self.senaste_fyndar,
            "minsta_avstand_m": round(self.minsta_avstand_m, 2),
        }


@dataclass(frozen=True)
class ArtfyndResultat:
    """Deterministiskt, OSL- och PII-filtrerat resultat från SLU Artdatabanken SOS."""

    karna_3011: tuple[float, float, float, float]
    buffert_m: float
    start_ar: int
    slut_ar: int
    fynd: tuple[PubliktArtfynd, ...]
    artlista: tuple[ArtSammanfattning, ...]
    antal_skyddsklassade_filtrerade: int
    antal_bortfiltrerade_ej_prioriterade: int
    kalla_sha256: str
    osl_varning: str = OSL_VARNING
    varningar: tuple[str, ...] = ()
    licens: str = "CC BY 4.0 / CC0"
    kalla: str = "SLU Artdatabanken SOS API v1 (endast publika fynd)"
    antal_hamtade_poster: int = 0
    antal_bortfiltrerade_saknar_taxon: int = 0
    antal_bortfiltrerade_saknar_koordinat: int = 0
    antal_bortfiltrerade_saknar_ar: int = 0


# ------------------------------------------------------------------ säker URL & HTTP


def _kontrollera_sos_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise ArtdatabankenFel(f"Endast HTTPS tillåts för SLU Artdatabanken, fick schema {parsed.scheme!r}.")
    if parsed.username or parsed.password:
        raise ArtdatabankenFel("Inloggningsuppgifter i URL tillåts inte för SLU Artdatabanken.")
    host = (parsed.hostname or "").lower()
    if host not in TILLATNA_ARTDATABANKEN_VARDAR:
        raise ArtdatabankenFel(
            f"Värden {host!r} hör inte till tillåtna värdar för SLU Artdatabanken: "
            f"{sorted(TILLATNA_ARTDATABANKEN_VARDAR)}."
        )


def _sanera_feltext(text: str, hemlighet: str) -> str:
    if not hemlighet:
        return text
    rensad = text.replace(hemlighet, "***")
    strippad = hemlighet.strip()
    if strippad and strippad != hemlighet:
        rensad = rensad.replace(strippad, "***")
    return rensad


def _standard_sos_post(
    url: str,
    headers: Mapping[str, str],
    kropp: bytes,
    *,
    timeout_s: float = 25.0,
    api_nyckel: str | None = None,
) -> bytes:
    _kontrollera_sos_url(url)
    req_headers = dict(headers)
    req_headers.setdefault("User-Agent", "Floden/1.0 (ekologi-oppnadata)")
    req = urllib.request.Request(url, data=kropp, headers=req_headers, method="POST")
    max_omforsok = 2
    for forsok in range(max_omforsok + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 - HTTPS + allowlist
                return bytes(resp.read())
        except urllib.error.HTTPError as exc:
            kod = int(exc.code)
            if kod in _RETRY_HTTP_KODER and forsok < max_omforsok:
                retry_raw = exc.headers.get("Retry-After") if exc.headers is not None else None
                delay = 0.5 * (forsok + 1)
                if retry_raw is not None:
                    try:
                        ra_s = float(retry_raw)
                        if math.isfinite(ra_s) and ra_s >= 0.0:
                            delay = min(2.0, ra_s)
                    except (TypeError, ValueError):
                        pass
                with contextlib.suppress(Exception):
                    exc.close()
                time.sleep(delay)
                continue
            body_bytes = b""
            try:
                body_bytes = exc.read(8192)
            except OSError:
                body_bytes = b""
            finally:
                with contextlib.suppress(Exception):
                    exc.close()
            detalj = " ".join(body_bytes.decode("utf-8", errors="replace").split())[:300]
            if detalj and api_nyckel:
                detalj = _sanera_feltext(detalj, api_nyckel)
            if detalj:
                raise ArtdatabankenFel(f"SLU Artdatabanken svarade med HTTP {kod}: {detalj}") from None
            raise ArtdatabankenFel(f"SLU Artdatabanken svarade med HTTP {kod}.") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ArtdatabankenFel(f"Kunde inte nå SLU Artdatabanken: {type(exc).__name__}.") from None
    raise ArtdatabankenFel("SLU Artdatabanken-anrop misslyckades efter omförsök.")


def _anropa_sos(
    hamtare: SosHamtareFn | None,
    url: str,
    headers: Mapping[str, str],
    kropp: bytes,
    api_nyckel: str,
    *,
    timeout_s: float = 25.0,
) -> bytes:
    _kontrollera_sos_url(url)
    if hamtare is None:
        return _standard_sos_post(url, headers, kropp, timeout_s=timeout_s, api_nyckel=api_nyckel)
    try:
        sig = inspect.signature(hamtare)
        pos = [
            p
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if varargs or len(pos) >= 3:
            ra = hamtare(url, headers, kropp)
        elif len(pos) == 2:
            ra = hamtare(url, headers)
        else:
            ra = hamtare(url)
    except ArtdatabankenFel as exc:
        raise ArtdatabankenFel(_sanera_feltext(str(exc), api_nyckel)) from None
    except urllib.error.HTTPError as exc:
        raise ArtdatabankenFel(f"SLU Artdatabanken svarade med HTTP {int(exc.code)}.") from None
    except Exception as exc:  # noqa: BLE001
        raise ArtdatabankenFel(f"Fel i SLU Artdatabanken-hämtare: {_sanera_feltext(str(exc), api_nyckel)}") from None
    if not isinstance(ra, bytes):
        raise ArtdatabankenFel(f"Hämtaren returnerade {type(ra).__name__}, förväntade bytes.")
    return ra


# ------------------------------------------------------------------ OSL 20 kap. 1 § & 0 PII-filter


def _iter_nyckel_varden(obj: Any) -> list[tuple[str, Any]]:
    """Plattar rekursivt ut (nyckel_gemen, värde) ur en JSON-post (utan att tolka fritext)."""
    ut: list[tuple[str, Any]] = []
    stack: list[Any] = [obj]
    while stack:
        nu = stack.pop()
        if isinstance(nu, Mapping):
            for k, v in nu.items():
                ut.append((str(k).lower(), v))
                if isinstance(v, Mapping | list):
                    stack.append(v)
        elif isinstance(nu, list):
            for item in nu:
                if isinstance(item, Mapping | list):
                    stack.append(item)
    return ut


def _ar_sant_flagg(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, int | float):
        return math.isfinite(float(v)) and float(v) != 0.0
    if isinstance(v, str):
        return v.strip().lower() not in _FALSKA_STRANGAR
    return False


def _ar_osl_sant_eller_osaker(v: Any) -> bool:
    """Fail-closed tolkning av booleska OSL-nycklar: icke-ändliga tal och behållare blockeras."""
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, int | float):
        x = float(v)
        return (not math.isfinite(x)) or x != 0.0
    if isinstance(v, str):
        return v.strip().lower() not in _FALSKA_STRANGAR
    return True


def _tal(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def ar_skyddsklassad_eller_diffuserad(post: Mapping[str, Any]) -> bool:
    """Returnerar True om observationen bär någon indikation på skyddsklassning, sekretess eller diffusering.

    Princip: fail-closed (vid minsta indikation kastas koordinaterna ovillkorligt).
    """
    for nyckel, varde in _iter_nyckel_varden(post):
        if nyckel in _OSL_BOOL_NYCKLAR and _ar_osl_sant_eller_osaker(varde):
            return True
        if nyckel in _OSL_TEXT_NYCKLAR and varde is not None:
            if isinstance(varde, bool):
                if varde:
                    return True
            elif isinstance(varde, str):
                if varde.strip():
                    return True
            elif isinstance(varde, Mapping | list | tuple | AbstractSet):
                if len(varde) > 0:
                    return True
            else:
                return True
        if nyckel in _OSL_RADIE_NYCKLAR and varde is not None:
            if isinstance(varde, bool):
                return True
            if isinstance(varde, int | float):
                r = float(varde)
                if not math.isfinite(r) or r != 0.0:
                    return True
            elif isinstance(varde, str):
                if varde != "":
                    r_str = _tal(varde)
                    if r_str is None or r_str != 0.0:
                        return True
            else:
                return True
        if nyckel in _OSL_OSAKERHET_NYCKLAR and varde is not None:
            u = _tal(varde)
            if u is None or u >= MAX_TILLATEN_OSAKERHET_M or u < 0.0:
                return True
        if nyckel in _OSL_ACCESS_NYCKLAR and varde is not None:
            if isinstance(varde, str) and not varde.strip():
                return True
            s = str(varde).strip().lower()
            if not s or s not in _PUBLIKA_ACCESSVARDEN:
                return True
        if nyckel in _OSL_NIVA_NYCKLAR and varde is not None:
            if isinstance(varde, str) and not varde.strip():
                return True
            s = str(varde).strip().lower()
            if not s or s not in _OPROTECTED_NIVAVARDEN:
                return True
        if nyckel == "sensitivitycategory":
            if isinstance(varde, bool) or varde is None:
                return True
            if isinstance(varde, Mapping):
                sid = varde.get("id") if "id" in varde else varde.get("Id")
                if isinstance(sid, bool) or not (
                    (isinstance(sid, int) and sid == 1)
                    or (isinstance(sid, str) and sid.strip() == "1")
                ):
                    return True
            elif isinstance(varde, int):
                if varde != 1:
                    return True
            elif isinstance(varde, str):
                if varde.strip() != "1":
                    return True
            else:
                return True
        if nyckel == "accessrights":
            if isinstance(varde, bool) or varde is None:
                return True
            if isinstance(varde, Mapping):
                aid = varde.get("id") if "id" in varde else varde.get("Id")
                aval_raw = varde.get("value") if "value" in varde else varde.get("Value")
                aval = str(aval_raw or "").strip().lower()
                if isinstance(aid, bool) or not isinstance(aid, int) or aid not in _PUBLIKA_ACCESSRIGHTS_IDS:
                    return True
                if aval == "not for public usage":
                    return True
            elif isinstance(varde, int):
                if varde not in _PUBLIKA_ACCESSRIGHTS_IDS:
                    return True
            elif isinstance(varde, str):
                s = varde.strip().lower()
                if not s or s not in _PUBLIKA_ACCESSRIGHTS_TEXT:
                    return True
            else:
                return True
        if nyckel == "diffusionstatus":
            if isinstance(varde, bool) or varde is None:
                return True
            if isinstance(varde, int):
                if varde != 0:
                    return True
            elif isinstance(varde, str):
                if varde.strip().lower() not in ("notdiffused", "0"):
                    return True
            else:
                return True
    return False


def _sanera_artnamn(varde: Any) -> str:
    if not isinstance(varde, str):
        return ""
    s = " ".join(varde.split()).strip()
    if not s or _EPOST_RE.search(s):
        return ""
    return s[:120]


def _extrahera_koordinat_3011(post: Mapping[str, Any]) -> tuple[float, float] | None:
    loc_raw = post.get("location")
    loc: Mapping[str, Any] = loc_raw if isinstance(loc_raw, Mapping) else post
    # 1. Explicit EPSG:3011
    e3011 = _tal(loc.get("e_m"))
    n3011 = _tal(loc.get("n_m"))
    if e3011 is not None and n3011 is not None:
        return (e3011, n3011)

    # 2. WGS 84 (decimalLatitude / decimalLongitude)
    lat = _tal(loc.get("decimalLatitude"))
    lon = _tal(loc.get("decimalLongitude"))
    if lat is None:
        lat = _tal(post.get("decimalLatitude"))
    if lon is None:
        lon = _tal(post.get("decimalLongitude"))
    if lat is not None and lon is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return transformera(lon, lat, EPSG_WGS84, EPSG_INTERN)

    # 3. SWEREF 99 TM (sweref99TmX/Y eller east/north)
    east: float | None = None
    for kand in (
        loc.get("sweref99TmX"),
        loc.get("east"),
        loc.get("sweref99East"),
        post.get("sweref99TmX"),
        post.get("east"),
    ):
        east = _tal(kand)
        if east is not None:
            break
    north: float | None = None
    for kand in (
        loc.get("sweref99TmY"),
        loc.get("north"),
        loc.get("sweref99North"),
        post.get("sweref99TmY"),
        post.get("north"),
    ):
        north = _tal(kand)
        if north is not None:
            break
    if east is not None and north is not None:
        return transformera(east, north, EPSG_SWEREF99_TM, EPSG_INTERN)

    # 4. GeoJSON Point (location.point / location.geometry / geometry)
    for behallare in (loc.get("point"), loc.get("geometry"), post.get("geometry")):
        if isinstance(behallare, Mapping) and behallare.get("type") == "Point":
            coords = behallare.get("coordinates")
            if isinstance(coords, list | tuple) and len(coords) >= 2:
                x, y = _tal(coords[0]), _tal(coords[1])
                if x is not None and y is not None:
                    if abs(x) <= 180.0 and abs(y) <= 90.0:
                        return transformera(x, y, EPSG_WGS84, EPSG_INTERN)
                    return transformera(x, y, EPSG_SWEREF99_TM, EPSG_INTERN)
    return None


def _extrahera_fyndar(post: Mapping[str, Any]) -> int | None:
    ev_raw = post.get("event")
    ev: Mapping[str, Any] = ev_raw if isinstance(ev_raw, Mapping) else {}
    for kand in (
        post.get("fyndar"),
        post.get("year"),
        ev.get("startDate"),
        ev.get("endDate"),
        post.get("startDate"),
        post.get("eventDate"),
    ):
        if isinstance(kand, int) and not isinstance(kand, bool) and 1800 <= kand <= 2100:
            return kand
        if isinstance(kand, str):
            m = _AR_RE.search(kand)
            if m:
                return int(m.group(1))
    return None


def _extrahera_osakerhet_m(post: Mapping[str, Any]) -> float | None:
    loc_raw = post.get("location")
    loc: Mapping[str, Any] = loc_raw if isinstance(loc_raw, Mapping) else {}
    for kand in (
        loc.get("coordinateUncertaintyInMeters"),
        loc.get("accuracy"),
        post.get("coordinateUncertaintyInMeters"),
        post.get("accuracy"),
        post.get("osakerhet_m"),
    ):
        u = _tal(kand)
        if u is not None:
            return round(u, 2)
    return None


def _extrahera_taxon(post: Mapping[str, Any]) -> tuple[int, str, str, str | None, bool] | None:
    tax_raw = post.get("taxon")
    tax: Mapping[str, Any] = tax_raw if isinstance(tax_raw, Mapping) else {}
    attrs_raw = tax.get("attributes")
    attrs: Mapping[str, Any] = attrs_raw if isinstance(attrs_raw, Mapping) else {}

    tid_raw: Any = None
    for kand in (
        tax.get("id"),
        attrs.get("dyntaxaTaxonId"),
        post.get("taxonId"),
        post.get("taxon_id"),
    ):
        if kand is not None and not isinstance(kand, bool):
            tid_raw = kand
            break
    if tid_raw is None:
        lsid_raw = tax.get("taxonId")
        if isinstance(lsid_raw, str):
            m = _LSID_TAXON_RE.search(lsid_raw.strip())
            if m:
                tid_raw = m.group(1)
    if isinstance(tid_raw, bool) or tid_raw is None:
        return None
    try:
        taxon_id = int(tid_raw)
    except (TypeError, ValueError):
        return None
    if taxon_id <= 0:
        return None

    sv = _sanera_artnamn(
        tax.get("vernacularName") or post.get("vernacularName") or post.get("svenskt_namn") or ""
    )
    vet = _sanera_artnamn(
        tax.get("scientificName") or post.get("scientificName") or post.get("vetenskapligt_namn") or ""
    )
    if not sv and not vet:
        return None

    rl_raw: Any = None
    for kand in (
        attrs.get("redlistCategory"),
        attrs.get("redlistCategoryDerived"),
        tax.get("redlistCategory"),
        attrs.get("redListCategory"),
        tax.get("redListCategory"),
        post.get("redlistCategory"),
        post.get("redListCategory"),
        post.get("rodlistekategori"),
    ):
        if isinstance(kand, str) and kand.strip():
            rl_raw = kand
            break
    rl: str | None = None
    if isinstance(rl_raw, str):
        kod = rl_raw.strip().upper()
        if kod in ALLA_RODLISTEKODER:
            rl = kod

    fridlyst = any(
        _ar_sant_flagg(v)
        for v in (
            attrs.get("protectedByLaw"),
            tax.get("protectedByLaw"),
            post.get("protectedByLaw"),
            tax.get("isProtectedSpecies"),
            tax.get("protectedSpecies"),
            tax.get("fridlyst"),
            attrs.get("isProtectedSpecies"),
            attrs.get("isNationallyProtected"),
            attrs.get("isEuProtected"),
            attrs.get("artskyddsforordningen"),
            post.get("isProtectedSpecies"),
            post.get("fridlyst"),
        )
    )
    return taxon_id, sv or vet, vet or sv, rl, fridlyst


def _extrahera_observation_id(post: Mapping[str, Any]) -> str | None:
    """Läser skalärt observations-ID enbart för deduplicering mellan sidor/delrutor."""
    occ_raw = post.get("occurrence")
    occ: Mapping[str, Any] = occ_raw if isinstance(occ_raw, Mapping) else {}
    for kand in (
        occ.get("occurrenceId"),
        occ.get("observationId"),
        occ.get("id"),
        post.get("occurrenceId"),
        post.get("observationId"),
        post.get("id"),
    ):
        if isinstance(kand, bool) or kand is None:
            continue
        if isinstance(kand, int | float):
            if isinstance(kand, float) and not math.isfinite(kand):
                continue
            return str(kand)
        if isinstance(kand, str):
            ren = kand.strip()
            if ren:
                return ren
    return None


def sammanfatta_artlista(
    fynd: Sequence[PubliktArtfynd],
    karna_3011: tuple[float, float, float, float],
) -> tuple[ArtSammanfattning, ...]:
    """Aggregerar och sorterar unik artlista deterministiskt ur godkända publika fynd."""
    karna_box = box(*karna_3011)
    per_taxon: dict[int, list[PubliktArtfynd]] = {}
    for f in fynd:
        per_taxon.setdefault(f.taxon_id, []).append(f)

    artlista: list[ArtSammanfattning] = []
    for tid, grupp in sorted(per_taxon.items()):
        forsta = grupp[0]
        min_avst = min(float(Point(f.e_m, f.n_m).distance(karna_box)) for f in grupp)
        artlista.append(
            ArtSammanfattning(
                taxon_id=tid,
                svenskt_namn=forsta.svenskt_namn,
                vetenskapligt_namn=forsta.vetenskapligt_namn,
                rodlistekategori=forsta.rodlistekategori,
                fridlyst=any(f.fridlyst for f in grupp),
                antal_fynd=len(grupp),
                senaste_fyndar=max(f.fyndar for f in grupp),
                minsta_avstand_m=round(min_avst, 2),
            )
        )

    rl_ordning = {"RE": 0, "CR": 1, "EN": 2, "VU": 3, "NT": 4}
    artlista.sort(
        key=lambda a: (
            rl_ordning.get(a.rodlistekategori or "", 9),
            0 if a.fridlyst else 1,
            a.minsta_avstand_m,
            a.svenskt_namn.lower(),
            a.taxon_id,
        )
    )
    return tuple(artlista)


def _tolka_sos_rutor(
    rutor: Sequence[tuple[tuple[float, float, float, float], Sequence[Mapping[str, Any]]]],
    *,
    karna_3011: tuple[float, float, float, float],
    sok_3011: tuple[float, float, float, float] | None = None,
    buffert_m: float = 1000.0,
    start_ar: int = 2016,
    slut_ar: int = 2026,
    endast_rodlistade_eller_fridlysta: bool = True,
    kalla_sha256: str = "",
    subtiling_aktiv: bool = False,
    pass_rutor: Sequence[int] | None = None,
) -> ArtfyndResultat:
    fynd: list[PubliktArtfynd] = []
    hamtade_poster = 0
    skyddade_filtrerade = 0
    ej_prioriterade = 0
    saknar_taxon = 0
    saknar_koordinat = 0
    saknar_ar = 0
    varningar: list[str] = []
    sedda_obs_ids: set[str] = set()
    sedda_id_losa_skyddade: dict[str, tuple[int, int]] = {}
    sedda_id_losa_publika: dict[str, int] = {}

    eff_pass_rutor = list(pass_rutor) if pass_rutor is not None else [0] * len(rutor)
    unika_boxar_per_pass: dict[int, set[tuple[float, float, float, float]]] = {}
    for idx_r, (t_bbox, _) in enumerate(rutor):
        pid = eff_pass_rutor[idx_r] if idx_r < len(eff_pass_rutor) else 0
        unika_boxar_per_pass.setdefault(pid, set()).add(t_bbox)
    flera_pass = len(unika_boxar_per_pass) > 1
    flera_skivor = len(rutor) > len(unika_boxar_per_pass)

    yttre = sok_3011 if sok_3011 is not None else karna_3011
    outer_e1 = yttre[2]
    outer_n1 = yttre[3]

    for tile_idx, (tile_bbox, poster) in enumerate(rutor):
        pass_id = eff_pass_rutor[tile_idx] if tile_idx < len(eff_pass_rutor) else 0
        tile_subtiling = subtiling_aktiv or (len(unika_boxar_per_pass.get(pass_id, ())) > 1)
        tile_nyckel = (pass_id, tile_idx)
        tx0, ty0, tx1, ty1 = tile_bbox
        for post in poster:
            if not isinstance(post, Mapping):
                continue
            obs_id = _extrahera_observation_id(post)
            if obs_id is not None:
                if obs_id in sedda_obs_ids:
                    continue
                sedda_obs_ids.add(obs_id)

            # HÅRD OSL-SPÄRR: kontrollera alltid FÖRST, innan några koordinater/artnamn ens tolkas.
            if ar_skyddsklassad_eller_diffuserad(post):
                if (tile_subtiling or flera_pass or flera_skivor) and obs_id is None:
                    sig = json.dumps(dict(post), sort_keys=True, ensure_ascii=False, default=str)
                    tidigare = sedda_id_losa_skyddade.get(sig)
                    if tidigare is not None and tidigare != tile_nyckel:
                        continue
                    sedda_id_losa_skyddade.setdefault(sig, tile_nyckel)
                hamtade_poster += 1
                skyddade_filtrerade += 1
                continue

            osak = _extrahera_osakerhet_m(post)
            if osak is not None and (
                not math.isfinite(osak) or osak < 0.0 or osak >= MAX_TILLATEN_OSAKERHET_M
            ):
                if (tile_subtiling or flera_pass or flera_skivor) and obs_id is None:
                    sig = json.dumps(dict(post), sort_keys=True, ensure_ascii=False, default=str)
                    tidigare = sedda_id_losa_skyddade.get(sig)
                    if tidigare is not None and tidigare != tile_nyckel:
                        continue
                    sedda_id_losa_skyddade.setdefault(sig, tile_nyckel)
                hamtade_poster += 1
                skyddade_filtrerade += 1
                continue

            taxon = _extrahera_taxon(post)
            if taxon is None:
                hamtade_poster += 1
                saknar_taxon += 1
                continue
            taxon_id, sv_namn, vet_namn, rl, fridlyst = taxon

            if endast_rodlistade_eller_fridlysta and not (
                (rl in RODLISTEKATEGORIER) or fridlyst
            ):
                hamtade_poster += 1
                ej_prioriterade += 1
                continue

            koord = _extrahera_koordinat_3011(post)
            if koord is None:
                hamtade_poster += 1
                saknar_koordinat += 1
                continue
            e_m, n_m = koord
            if not (math.isfinite(e_m) and math.isfinite(n_m)):
                hamtade_poster += 1
                saknar_koordinat += 1
                continue

            if tile_subtiling and obs_id is None:
                in_x = (tx0 <= e_m <= tx1) if abs(tx1 - outer_e1) <= 1.0e-6 else (tx0 <= e_m < tx1)
                in_y = (ty0 <= n_m <= ty1) if abs(ty1 - outer_n1) <= 1.0e-6 else (ty0 <= n_m < ty1)
                if not (in_x and in_y):
                    continue

            if (flera_pass or flera_skivor) and obs_id is None:
                sig_pub = json.dumps(dict(post), sort_keys=True, ensure_ascii=False, default=str)
                tidigare_pass = sedda_id_losa_publika.get(sig_pub)
                if tidigare_pass is not None and tidigare_pass != tile_idx:
                    continue
                sedda_id_losa_publika.setdefault(sig_pub, tile_idx)

            hamtade_poster += 1
            e_r = round(e_m, 2)
            n_r = round(n_m, 2)

            fyndar = _extrahera_fyndar(post)
            if fyndar is None:
                saknar_ar += 1
                continue

            fynd.append(
                PubliktArtfynd(
                    taxon_id=taxon_id,
                    svenskt_namn=sv_namn,
                    vetenskapligt_namn=vet_namn,
                    rodlistekategori=rl,
                    fridlyst=fridlyst,
                    fyndar=fyndar,
                    osakerhet_m=osak,
                    e_m=e_r,
                    n_m=n_r,
                )
            )

    fynd.sort(key=lambda f: (f.taxon_id, -f.fyndar, f.e_m, f.n_m))

    artlista = sammanfatta_artlista(fynd, karna_3011)
    if skyddade_filtrerade > 0:
        varningar.append(
            f"{skyddade_filtrerade} skyddsklassad(e)/diffuserad(e) post(er) filtrerades bort helt utan koordinater (OSL 20 kap. 1 §)."
        )

    return ArtfyndResultat(
        karna_3011=karna_3011,
        buffert_m=float(buffert_m),
        start_ar=int(start_ar),
        slut_ar=int(slut_ar),
        fynd=tuple(fynd),
        artlista=artlista,
        antal_skyddsklassade_filtrerade=skyddade_filtrerade,
        antal_bortfiltrerade_ej_prioriterade=ej_prioriterade,
        kalla_sha256=kalla_sha256,
        osl_varning=OSL_VARNING,
        varningar=tuple(varningar),
        antal_hamtade_poster=hamtade_poster,
        antal_bortfiltrerade_saknar_taxon=saknar_taxon,
        antal_bortfiltrerade_saknar_koordinat=saknar_koordinat,
        antal_bortfiltrerade_saknar_ar=saknar_ar,
    )


def tolka_och_filtrera_sos_svar(
    poster: Sequence[Mapping[str, Any]],
    *,
    karna_3011: tuple[float, float, float, float],
    buffert_m: float = 1000.0,
    start_ar: int = 2016,
    slut_ar: int = 2026,
    endast_rodlistade_eller_fridlysta: bool = True,
    kalla_sha256: str = "",
) -> ArtfyndResultat:
    """Applicerar den hårda OSL 20 kap. 1 §- och 0 PII-spärren på råa SOS-observationsposter."""
    return _tolka_sos_rutor(
        [(karna_3011, poster)],
        karna_3011=karna_3011,
        buffert_m=buffert_m,
        start_ar=start_ar,
        slut_ar=slut_ar,
        endast_rodlistade_eller_fridlysta=endast_rodlistade_eller_fridlysta,
        kalla_sha256=kalla_sha256,
        subtiling_aktiv=False,
    )


def _bbox_3011_till_wgs84_polygon(bbox_3011: tuple[float, float, float, float]) -> dict[str, Any]:
    e0, n0, e1, n1 = bbox_3011
    horn = [
        transformera(x, y, EPSG_INTERN, EPSG_WGS84)
        for x, y in ((e0, n0), (e1, n0), (e1, n1), (e0, n1), (e0, n0))
    ]
    return {
        "type": "Polygon",
        "coordinates": [[[round(lon, 6), round(lat, 6)] for lon, lat in horn]],
    }


def _ar_djup_paginering_fel(exc: ArtdatabankenFel) -> bool:
    msg = str(exc)
    return any(f"HTTP {kod}" in msg for kod in _DJUP_PAGINERING_HTTP_KODER)


def _hamta_sos_ruta(
    tile_3011: tuple[float, float, float, float],
    *,
    bas_filter_body: Mapping[str, Any],
    headers: Mapping[str, str],
    ren_nyckel: str,
    sidstorlek: int,
    max_sidor: int,
    bas_url: str,
    hamtare: SosHamtareFn | None,
    timeout_s: float,
) -> tuple[list[Mapping[str, Any]] | None, list[str], str | None]:
    """Paginerar en enskild EPSG:3011-delruta och signalerar när rumslig delning krävs."""
    filter_body = dict(bas_filter_body)
    filter_body["geographics"] = {
        "geometries": [_bbox_3011_till_wgs84_polygon(tile_3011)],
    }
    kropp = json.dumps(filter_body, ensure_ascii=False, sort_keys=True).encode("utf-8")

    ruta_poster: list[Mapping[str, Any]] = []
    ruta_hashar: list[str] = []
    skip = 0
    total: int | None = None
    sista_records_antal = 0

    for _ in range(max_sidor):
        params = urllib.parse.urlencode(
            {
                "skip": str(skip),
                "take": str(sidstorlek),
                "sensitiveObservations": "false",
            }
        )
        url = f"{bas_url.rstrip('/')}/Observations/Search?{params}"
        try:
            ra = _anropa_sos(hamtare, url, headers, kropp, ren_nyckel, timeout_s=timeout_s)
        except ArtdatabankenFel as exc:
            if skip > 0 and _ar_djup_paginering_fel(exc):
                return None, [], f"djup paginering avvisad vid skip={skip} ({exc})"
            raise

        ruta_hashar.append(sha256_bytes(ra))
        try:
            dok = json.loads(ra.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArtdatabankenFel(
                _sanera_feltext(f"SLU Artdatabanken svarade med ogiltig JSON: {exc}", ren_nyckel)
            ) from None

        if isinstance(dok, list):
            records = dok
            total = None
        elif isinstance(dok, Mapping):
            err_val = dok.get("error") if dok.get("error") is not None else dok.get("errors")
            msg_val = dok.get("message")
            sc_raw = dok.get("statusCode")
            sc_ogiltig = False
            if sc_raw is not None:
                if isinstance(sc_raw, bool):
                    sc_ogiltig = True
                else:
                    try:
                        sc_int = int(sc_raw)
                        sc_ogiltig = not (200 <= sc_int < 300)
                    except (TypeError, ValueError):
                        sc_ogiltig = True
            if (
                err_val not in (None, "", [], {})
                or msg_val not in (None, "", [], {})
                or sc_ogiltig
            ):
                detalj = (
                    err_val
                    if err_val not in (None, "", [], {})
                    else (
                        msg_val
                        if msg_val not in (None, "", [], {})
                        else f"statusCode={sc_raw!r}"
                    )
                )
                raise ArtdatabankenFel(
                    _sanera_feltext(
                        f"SLU Artdatabanken returnerade felobjekt: {detalj}",
                        ren_nyckel,
                    )
                )

            rec_raw: Any = None
            hittad_nyckel = False
            for k in ("records", "observations", "items"):
                if k in dok:
                    rec_raw = dok[k]
                    hittad_nyckel = True
                    break
            if not hittad_nyckel or not isinstance(rec_raw, list):
                nycklar = ", ".join(sorted(str(k) for k in dok)[:10])
                raise ArtdatabankenFel(
                    _sanera_feltext(
                        f"SLU Artdatabanken-svaret saknar lista med observationer (nycklar: {nycklar or '(inga)'}).",
                        ren_nyckel,
                    )
                )
            records = rec_raw
            total_raw = dok.get("totalCount")
            total = int(total_raw) if isinstance(total_raw, int) and not isinstance(total_raw, bool) else None
        else:
            raise ArtdatabankenFel("Oväntat svarsformat från SLU Artdatabanken.")

        if total is not None and total > sidstorlek * max_sidor:
            return (
                None,
                [],
                f"totalCount ({total}) överstiger sidstorlek*max_sidor ({sidstorlek * max_sidor})",
            )

        for r in records:
            if isinstance(r, Mapping):
                ruta_poster.append(r)

        sista_records_antal = len(records)
        if total is not None:
            if skip + sista_records_antal >= total:
                return ruta_poster, ruta_hashar, None
            if sista_records_antal == 0:
                return None, [], f"tom sida vid skip={skip} trots totalCount={total}"
            skip += sista_records_antal
        else:
            if sista_records_antal < sidstorlek:
                return ruta_poster, ruta_hashar, None
            skip += sista_records_antal

    if total is not None and skip < total:
        return None, [], f"max_sidor={max_sidor} nåddes vid skip={skip} av totalCount={total}"
    return (
        None,
        [],
        f"max_sidor={max_sidor} nåddes med full sista sida ({sista_records_antal} >= {sidstorlek}) utan totalCount",
    )


def hamta_publika_artfynd(
    bbox_3011: tuple[float, float, float, float],
    *,
    api_nyckel: str,
    buffert_m: float = 1000.0,
    ar_bakat: int = 10,
    referensar: int | None = None,
    endast_rodlistade_eller_fridlysta: bool = True,
    sidstorlek: int = 1000,
    max_sidor: int = 10,
    max_delningsdjup: int = 6,
    min_rut_m: float = 50.0,
    max_tidsdelningar: int = 5,
    bas_url: str = ARTDATABANKEN_SOS_BAS_URL,
    hamtare: SosHamtareFn | None = None,
    timeout_s: float = 25.0,
) -> ArtfyndResultat:
    """Hämtar enbart publika rödlistade/fridlysta artfynd från SLU Artdatabanken SOS API v1.

    Delar automatiskt upp täta områden i ett deterministiskt 2x2-kvadträd (SV, SO, NV, NO)
    om `totalCount > sidstorlek * max_sidor`, `max_sidor` överskrids eller djup paginering
    nekar `skip > 0`, och faller därefter tillbaka på tidsdelning av datumintervallet vid
    extremt täta punktkoordinater. Deduplicerar fynd över sidor, delrutor och pass.

    API-nyckeln skickas enbart i `Ocp-Apim-Subscription-Key` och exponeras aldrig i loggar/manifest.
    """
    if not isinstance(api_nyckel, str) or not api_nyckel.strip():
        raise ArtdatabankenFel("API-nyckel för SLU Artdatabanken saknas (krävs i Ocp-Apim-Subscription-Key).")
    if len(bbox_3011) != 4:
        raise ArtdatabankenFel("bbox_3011 måste innehålla fyra koordinater.")
    e0, n0, e1, n1 = (float(v) for v in bbox_3011)
    if not all(math.isfinite(v) for v in (e0, n0, e1, n1)) or e0 >= e1 or n0 >= n1:
        raise ArtdatabankenFel(f"Ogiltig bbox_3011: {bbox_3011}.")
    b = float(buffert_m)
    if not math.isfinite(b) or b < 0.0:
        raise ArtdatabankenFel(f"buffert_m måste vara >= 0, fick {buffert_m!r}.")
    if ar_bakat < 1 or ar_bakat > 100:
        raise ArtdatabankenFel(f"ar_bakat måste ligga mellan 1 och 100, fick {ar_bakat!r}.")
    if isinstance(sidstorlek, bool) or int(sidstorlek) < 1 or isinstance(max_sidor, bool) or int(max_sidor) < 1:
        raise ArtdatabankenFel("sidstorlek och max_sidor måste vara >= 1.")
    if isinstance(max_delningsdjup, bool) or int(max_delningsdjup) < 0:
        raise ArtdatabankenFel(f"max_delningsdjup måste vara >= 0, fick {max_delningsdjup!r}.")
    if isinstance(max_tidsdelningar, bool) or int(max_tidsdelningar) < 0:
        raise ArtdatabankenFel(f"max_tidsdelningar måste vara >= 0, fick {max_tidsdelningar!r}.")
    eff_min_rut_m = float(min_rut_m)
    if not math.isfinite(eff_min_rut_m) or eff_min_rut_m <= 0.0:
        raise ArtdatabankenFel(f"min_rut_m måste vara > 0, fick {min_rut_m!r}.")

    _kontrollera_sos_url(bas_url)
    ren_nyckel = api_nyckel.strip()
    eff_sidstorlek = int(sidstorlek)
    eff_max_sidor = int(max_sidor)
    eff_max_djup = int(max_delningsdjup)
    eff_max_tids = int(max_tidsdelningar)
    slut_ar = int(referensar) if referensar is not None else datetime.now(UTC).year
    start_ar = slut_ar - int(ar_bakat)

    sok_3011 = (e0 - b, n0 - b, e1 + b, n1 + b)
    bas_output = {
        "fieldSet": "Extended",
        "fields": list(_SOS_OUTPUT_FIELDS),
    }
    start_datum = date(start_ar, 1, 1)
    slut_datum = date(slut_ar, 12, 31)
    if endast_rodlistade_eller_fridlysta:
        sok_kroppar: list[dict[str, Any]] = [
            {
                "output": bas_output,
                "taxon": {"redListCategories": sorted(RODLISTEKATEGORIER)},
            },
            {
                "output": bas_output,
                "taxon": {"taxonListIds": [1], "includeUnderlyingTaxa": True},
            },
        ]
    else:
        sok_kroppar = [{"output": bas_output}]

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Ocp-Apim-Subscription-Key": ren_nyckel,
    }

    bladrutor: list[tuple[tuple[float, float, float, float], list[Mapping[str, Any]]]] = []
    pass_rutor: list[int] = []
    hashar: list[str] = []

    def _hamta_rek(
        tile_3011: tuple[float, float, float, float],
        djup: int,
        *,
        d0: date,
        d1: date,
        tids_djup: int,
        pass_id: int,
        pass_filter_body: Mapping[str, Any],
    ) -> None:
        eff_filter_body = dict(pass_filter_body)
        eff_filter_body["date"] = {
            "startDate": d0.isoformat(),
            "endDate": d1.isoformat(),
            "dateFilterType": "BetweenStartDateAndEndDate",
        }
        ruta_poster, ruta_hashar, split_orsak = _hamta_sos_ruta(
            tile_3011,
            bas_filter_body=eff_filter_body,
            headers=headers,
            ren_nyckel=ren_nyckel,
            sidstorlek=eff_sidstorlek,
            max_sidor=eff_max_sidor,
            bas_url=bas_url,
            hamtare=hamtare,
            timeout_s=timeout_s,
        )
        if ruta_poster is not None:
            bladrutor.append((tile_3011, ruta_poster))
            pass_rutor.append(pass_id)
            hashar.extend(ruta_hashar)
            return

        tx0, ty0, tx1, ty1 = tile_3011
        bredd = tx1 - tx0
        hojd = ty1 - ty0
        if tids_djup == 0 and djup < eff_max_djup and bredd > eff_min_rut_m and hojd > eff_min_rut_m:
            em = 0.5 * (tx0 + tx1)
            nm = 0.5 * (ty0 + ty1)
            for delruta in (
                (tx0, ty0, em, nm),  # SV
                (em, ty0, tx1, nm),  # SO
                (tx0, nm, em, ty1),  # NV
                (em, nm, tx1, ty1),  # NO
            ):
                _hamta_rek(
                    delruta,
                    djup + 1,
                    d0=d0,
                    d1=d1,
                    tids_djup=0,
                    pass_id=pass_id,
                    pass_filter_body=pass_filter_body,
                )
            return

        if tids_djup < eff_max_tids and d0 < d1:
            d_mid = d0 + timedelta(days=(d1 - d0).days // 2)
            _hamta_rek(
                tile_3011,
                djup,
                d0=d0,
                d1=d_mid,
                tids_djup=tids_djup + 1,
                pass_id=pass_id,
                pass_filter_body=pass_filter_body,
            )
            _hamta_rek(
                tile_3011,
                djup,
                d0=d_mid + timedelta(days=1),
                d1=d1,
                tids_djup=tids_djup + 1,
                pass_id=pass_id,
                pass_filter_body=pass_filter_body,
            )
            return

        raise ArtdatabankenFel(
            _sanera_feltext(
                f"SLU Artdatabanken-svaret trunkerades i delruta "
                f"(djup={djup}/{eff_max_djup}, tidsdelning={tids_djup}/{eff_max_tids}, "
                f"period={d0.isoformat()}..{d1.isoformat()}, storlek={bredd:.1f}x{hojd:.1f} m, "
                f"bbox_3011={tile_3011!r}): {split_orsak}.",
                ren_nyckel,
            )
        )

    for pass_id, pass_filter_body in enumerate(sok_kroppar):
        _hamta_rek(
            sok_3011,
            0,
            d0=start_datum,
            d1=slut_datum,
            tids_djup=0,
            pass_id=pass_id,
            pass_filter_body=pass_filter_body,
        )

    return _tolka_sos_rutor(
        bladrutor,
        karna_3011=(e0, n0, e1, n1),
        sok_3011=sok_3011,
        buffert_m=b,
        start_ar=start_ar,
        slut_ar=slut_ar,
        endast_rodlistade_eller_fridlysta=endast_rodlistade_eller_fridlysta,
        kalla_sha256=sha256_bytes(":".join(hashar).encode("utf-8")),
        subtiling_aktiv=False,
        pass_rutor=pass_rutor,
    )


__all__ = [
    "ALLA_RODLISTEKODER",
    "ARTDATABANKEN_SOS_BAS_URL",
    "MAX_TILLATEN_OSAKERHET_M",
    "OSL_VARNING",
    "RODLISTEKATEGORIER",
    "TILLATNA_ARTDATABANKEN_VARDAR",
    "ArtSammanfattning",
    "ArtdatabankenFel",
    "ArtfyndResultat",
    "PubliktArtfynd",
    "ar_skyddsklassad_eller_diffuserad",
    "hamta_publika_artfynd",
    "sammanfatta_artlista",
    "tolka_och_filtrera_sos_svar",
]
