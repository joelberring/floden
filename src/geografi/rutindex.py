# ruff: noqa: E501
"""Spatialt rutindex för S3-lagrade stadsgeografier (`floden-rutindex/v1`).

En stadsgeografi i S3 (`lager.k1_rutnat.lagring == "s3"`) lagrar en lättviktig
`rutindex.json` bredvid `manifest.json` i versionsmappen (`<geo_rot>/<id>/<version>/`).
Filen listar samtliga `500×500 m`-rutor i EPSG:3011 med deras bbox, innehållshashar
(`k1_sha256`, `sankgraf_k2_sha256`, `horisont_sha256`) och NaN-status i kärnan, så att
webbservern på `< 1 ms` kan filtrera fram exakt de `4–9` rutor ett projekt berör innan
on-demand-strömning från S3 (`geografi.s3_rutkalla`).
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gemensamt.hash import sha256_fil
from geografi.kvalitetsgrind import MAX_TILLATEN_KARNA_NAN_ANDEL
from geografi.modell import GeografiFel, versionsmapp
from geografi.s3_sync import K38SyncNekad, S3SyncFel, _validera_segment_strikt

KONTRAKT_RUTINDEX = "floden-rutindex/v1"
RUTINDEX_FILNAMN = "rutindex.json"
RUTINDEX_EPSG = 3011
LAGRING_S3 = "s3"
LAGRING_LOKAL = "lokal"

Bbox3011 = tuple[float, float, float, float]

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_FILNAMN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")


class RutIndexFel(GeografiFel):
    """Ogiltigt, saknat eller manipulerat `rutindex.json`."""


def _validera_segment(varde: Any, namn: str) -> str:
    if not isinstance(varde, str):
        raise RutIndexFel(f"Ogiltigt {namn}: måste vara en sträng.")
    try:
        return _validera_segment_strikt(varde, namn)
    except K38SyncNekad:
        raise
    except S3SyncFel as exc:
        raise RutIndexFel(f"Ogiltigt {namn}: {varde!r}.") from exc


def _validera_sha256(varde: Any, namn: str, *, tillat_none: bool = False) -> str | None:
    if varde is None:
        if tillat_none:
            return None
        raise RutIndexFel(f"Saknar giltig SHA-256 för {namn}.")
    if not isinstance(varde, str):
        raise RutIndexFel(f"Ogiltig SHA-256 för {namn}: måste vara en 64-teckens hex-sträng.")
    ren = varde.strip()
    if not _SHA256_RE.match(ren):
        raise RutIndexFel(f"Ogiltig SHA-256 för {namn}: förväntade 64 hex-tecken.")
    return ren.lower()


def _validera_tal(varde: Any, namn: str) -> float:
    if isinstance(varde, bool) or not isinstance(varde, int | float):
        raise RutIndexFel(f"Ogiltigt tal för {namn}: {varde!r}.")
    f = float(varde)
    if not math.isfinite(f):
        raise RutIndexFel(f"Ogiltigt tal för {namn}: måste vara ändligt.")
    return f


def _validera_bbox(varde: Any, namn: str = "bbox_3011") -> Bbox3011:
    if not isinstance(varde, list | tuple) or len(varde) != 4:
        raise RutIndexFel(f"Ogiltig {namn}: förväntade 4 koordinater [xmin, ymin, xmax, ymax].")
    x0 = _validera_tal(varde[0], f"{namn}[0]")
    y0 = _validera_tal(varde[1], f"{namn}[1]")
    x1 = _validera_tal(varde[2], f"{namn}[2]")
    y1 = _validera_tal(varde[3], f"{namn}[3]")
    if x1 <= x0 or y1 <= y0:
        raise RutIndexFel(f"Ogiltig {namn}: xmax > xmin och ymax > ymin krävs, fick {varde!r}.")
    return (x0, y0, x1, y1)


def _validera_s3_prefix(varde: Any, kommun: str) -> str:
    if not isinstance(varde, str) or "\x00" in varde or "\\" in varde:
        raise RutIndexFel("Ogiltigt s3_prefix i rutindex.")
    ren = varde.strip()
    if not ren:
        return f"geografi/{kommun}/"
    if ren.startswith("/") or ".." in ren:
        raise RutIndexFel(f"Ogiltigt s3_prefix (path traversal eller absolut sökväg): {varde!r}.")
    delar = [d for d in ren.split("/") if d]
    if len(delar) < 2:
        raise RutIndexFel(f"Ogiltigt s3_prefix: förväntade 'geografi/{kommun}/', fick {varde!r}.")
    validerade = [_validera_segment(d, "s3_prefix") for d in delar]
    if validerade[0] != "geografi" or validerade[1] != kommun:
        raise RutIndexFel(
            f"s3_prefix ({varde!r}) matchar inte förväntad kommun 'geografi/{kommun}/'."
        )
    return "/".join(validerade) + "/"


@dataclass(frozen=True)
class RutPost:
    """En enskild 500×500 m-ruta i `floden-rutindex/v1`."""

    rut_id: str
    bbox_3011: Bbox3011
    k1_sha256: str
    sankgraf_k2_sha256: str | None = None
    horisont_sha256: str | None = None
    har_nan_i_karna: bool = False
    nan_andel_karna: float = 0.0
    sankgraf_k2_fel: str | None = None

    def __post_init__(self) -> None:
        ren_id = _validera_segment(self.rut_id, "rut_id")
        bbox = _validera_bbox(self.bbox_3011, f"rutor.{ren_id}.bbox_3011")
        k1_sha = _validera_sha256(self.k1_sha256, f"rutor.{ren_id}.k1_sha256", tillat_none=False)
        assert k1_sha is not None
        sg_sha = _validera_sha256(
            self.sankgraf_k2_sha256, f"rutor.{ren_id}.sankgraf_k2_sha256", tillat_none=True
        )
        hor_sha = _validera_sha256(
            self.horisont_sha256, f"rutor.{ren_id}.horisont_sha256", tillat_none=True
        )
        if not isinstance(self.har_nan_i_karna, bool):
            raise RutIndexFel(f"rutor.{ren_id}.har_nan_i_karna måste vara bool.")
        nan_andel = _validera_tal(self.nan_andel_karna, f"rutor.{ren_id}.nan_andel_karna")
        if nan_andel < 0.0 or nan_andel > 1.0:
            raise RutIndexFel(
                f"rutor.{ren_id}.nan_andel_karna måste ligga i [0.0, 1.0], fick {nan_andel}."
            )
        sg_fel: str | None
        if self.sankgraf_k2_fel is None:
            sg_fel = None
        elif isinstance(self.sankgraf_k2_fel, str):
            ren_fel = self.sankgraf_k2_fel.strip()
            sg_fel = ren_fel if ren_fel else None
        else:
            raise RutIndexFel(f"rutor.{ren_id}.sankgraf_k2_fel måste vara en sträng eller None.")
        object.__setattr__(self, "rut_id", ren_id)
        object.__setattr__(self, "bbox_3011", bbox)
        object.__setattr__(self, "k1_sha256", k1_sha)
        object.__setattr__(self, "sankgraf_k2_sha256", sg_sha)
        object.__setattr__(self, "horisont_sha256", hor_sha)
        object.__setattr__(self, "nan_andel_karna", nan_andel)
        object.__setattr__(self, "sankgraf_k2_fel", sg_fel)

    @property
    def godkand_for_projekt(self) -> bool:
        """Sant när rutans kärna uppfyller per-ruta kvalitetsgrinden (`nan_andel_karna < 0.50`)."""
        return self.nan_andel_karna < MAX_TILLATEN_KARNA_NAN_ANDEL

    def overlappar(self, bbox_3011: Bbox3011, *, buffert_m: float = 0.0) -> bool:
        """Returnerar True om rutans bbox skär `bbox_3011` utvidgad med `buffert_m`."""
        b = _validera_tal(buffert_m, "buffert_m")
        if b < 0.0:
            raise RutIndexFel(f"buffert_m måste vara >= 0, fick {b}.")
        x0, y0, x1, y1 = _validera_bbox(bbox_3011, "avgransning_3011")
        rx0, ry0, rx1, ry1 = self.bbox_3011
        return rx1 > (x0 - b) and rx0 < (x1 + b) and ry1 > (y0 - b) and ry0 < (y1 + b)

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar rutposten enligt exakt `floden-rutindex/v1`-schema."""
        ut: dict[str, Any] = {
            "bbox_3011": [float(c) for c in self.bbox_3011],
            "k1_sha256": self.k1_sha256,
            "sankgraf_k2_sha256": self.sankgraf_k2_sha256,
            "horisont_sha256": self.horisont_sha256,
            "har_nan_i_karna": self.har_nan_i_karna,
            "nan_andel_karna": self.nan_andel_karna,
        }
        if self.sankgraf_k2_fel is not None:
            ut["sankgraf_k2_fel"] = self.sankgraf_k2_fel
        return ut


_TILLATNA_S3_LAGER_NYCKLAR: frozenset[str] = frozenset({"k1", "sankgraf_k2", "horisont"})


def _validera_s3_lager_versioner(varde: Any) -> dict[str, str]:
    if varde is None:
        return {}
    if not isinstance(varde, Mapping):
        raise RutIndexFel("s3_lager_versioner i rutindex måste vara ett objekt.")
    ut: dict[str, str] = {}
    for nyckel, ver in sorted(varde.items()):
        if not isinstance(nyckel, str) or nyckel not in _TILLATNA_S3_LAGER_NYCKLAR:
            raise RutIndexFel(f"Ogiltigt lagernamn i s3_lager_versioner: {nyckel!r}.")
        if ver is None:
            continue
        ut[nyckel] = _validera_segment(ver, f"s3_lager_versioner.{nyckel}")
    return ut


@dataclass(frozen=True)
class RutIndex:
    """Katalog över S3-lagrade rutor i en stadsgeografi (`floden-rutindex/v1`)."""

    kommun: str
    rutor: Mapping[str, RutPost]
    epsg: int = RUTINDEX_EPSG
    rutstorlek_m: float = 500.0
    s3_prefix: str = ""
    kontrakt: str = KONTRAKT_RUTINDEX
    s3_lager_versioner: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kontrakt != KONTRAKT_RUTINDEX:
            raise RutIndexFel(
                f"Ogiltigt rutindex-kontrakt {self.kontrakt!r}; förväntade {KONTRAKT_RUTINDEX!r}."
            )
        ren_kommun = _validera_segment(self.kommun, "kommun")
        if isinstance(self.epsg, bool) or not isinstance(self.epsg, int) or self.epsg != RUTINDEX_EPSG:
            raise RutIndexFel(
                f"Ogiltigt epsg i rutindex: {self.epsg!r} (endast EPSG:{RUTINDEX_EPSG} stöds)."
            )
        storlek = _validera_tal(self.rutstorlek_m, "rutstorlek_m")
        if storlek <= 0.0:
            raise RutIndexFel(f"rutstorlek_m måste vara > 0, fick {storlek}.")
        prefix = _validera_s3_prefix(self.s3_prefix, ren_kommun)
        ren_lager_ver = _validera_s3_lager_versioner(self.s3_lager_versioner)
        if not isinstance(self.rutor, Mapping):
            raise RutIndexFel("Fältet 'rutor' i rutindex måste vara ett objekt.")
        ren_rutor: dict[str, RutPost] = {}
        for nyckel, post in sorted(self.rutor.items()):
            ren_nyckel = _validera_segment(nyckel, "rut_id")
            if not isinstance(post, RutPost):
                raise RutIndexFel(f"rutor.{ren_nyckel} måste vara en RutPost.")
            if post.rut_id != ren_nyckel:
                raise RutIndexFel(
                    f"Nyckel {ren_nyckel!r} i rutindex matchar inte post.rut_id {post.rut_id!r}."
                )
            ren_rutor[ren_nyckel] = post
        object.__setattr__(self, "kommun", ren_kommun)
        object.__setattr__(self, "rutstorlek_m", storlek)
        object.__setattr__(self, "s3_prefix", prefix)
        object.__setattr__(self, "s3_lager_versioner", ren_lager_ver)
        object.__setattr__(self, "rutor", ren_rutor)

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar hela rutindexet enligt exakt `floden-rutindex/v1`-schema."""
        ut: dict[str, Any] = {
            "kontrakt": self.kontrakt,
            "kommun": self.kommun,
            "epsg": self.epsg,
            "rutstorlek_m": self.rutstorlek_m,
            "s3_prefix": self.s3_prefix,
            "rutor": {rut_id: post.till_dict() for rut_id, post in sorted(self.rutor.items())},
        }
        if self.s3_lager_versioner:
            ut["s3_lager_versioner"] = dict(sorted(self.s3_lager_versioner.items()))
        return ut

    def gransen_3011(self) -> Bbox3011 | None:
        """Omslutande bbox i EPSG:3011 över alla rutor i indexet, eller None om tomt."""
        if not self.rutor:
            return None
        return (
            min(p.bbox_3011[0] for p in self.rutor.values()),
            min(p.bbox_3011[1] for p in self.rutor.values()),
            max(p.bbox_3011[2] for p in self.rutor.values()),
            max(p.bbox_3011[3] for p in self.rutor.values()),
        )


def skriv_rutindex(fil: str | Path, index: RutIndex) -> tuple[Path, str]:
    """Skriver `rutindex.json` atomiskt (tempfil + `os.replace`) och returnerar `(fil, sha256)`."""
    if not isinstance(index, RutIndex):
        raise RutIndexFel("index måste vara en RutIndex-instans.")
    mal = Path(fil)
    mal.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(index.till_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp_namn = tempfile.mkstemp(prefix=f".{mal.name}.", suffix=".tmp", dir=str(mal.parent))
    tmp = Path(tmp_namn)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, mal)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return mal, sha256_fil(mal)


def las_rutindex(fil: str | Path, *, forvantad_sha256: str | None = None) -> RutIndex:
    """Läser och strikt validerar `rutindex.json` (`floden-rutindex/v1`)."""
    p = Path(fil)
    if p.is_symlink():
        raise RutIndexFel(f"Rutindexfilen får inte vara en symlänk: {p.name}.")
    if not p.is_file():
        raise RutIndexFel(f"Rutindexfilen saknas: {p}")
    if forvantad_sha256 is not None:
        forv = _validera_sha256(forvantad_sha256, "rutindex_sha256", tillat_none=False)
        faktisk = sha256_fil(p).lower()
        if faktisk != forv:
            raise RutIndexFel(
                f"Rutindexfilen '{p.name}' stämmer inte med förväntad SHA-256 "
                f"(förväntade {str(forv)[:12]}…, fick {faktisk[:12]}…)."
            )
    try:
        raa = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RutIndexFel(f"Kunde inte läsa rutindex '{p.name}': {exc}") from exc
    if not isinstance(raa, Mapping):
        raise RutIndexFel(f"Rutindex '{p.name}' måste vara ett JSON-objekt.")

    kontrakt = raa.get("kontrakt")
    if kontrakt != KONTRAKT_RUTINDEX:
        raise RutIndexFel(
            f"Rutindex '{p.name}' har fel kontrakt {kontrakt!r}; förväntade {KONTRAKT_RUTINDEX!r}."
        )
    kommun = _validera_segment(raa.get("kommun"), "kommun")
    epsg = raa.get("epsg")
    if isinstance(epsg, bool) or not isinstance(epsg, int) or epsg != RUTINDEX_EPSG:
        raise RutIndexFel(
            f"Rutindex '{p.name}' har ogiltigt epsg={epsg!r} (endast EPSG:{RUTINDEX_EPSG} stöds)."
        )
    rutstorlek_m = _validera_tal(raa.get("rutstorlek_m"), "rutstorlek_m")
    s3_prefix = _validera_s3_prefix(raa.get("s3_prefix"), kommun)
    s3_lager_versioner = _validera_s3_lager_versioner(raa.get("s3_lager_versioner"))

    rutor_raw = raa.get("rutor")
    if not isinstance(rutor_raw, Mapping):
        raise RutIndexFel(f"Rutindex '{p.name}' saknar ett giltigt 'rutor'-objekt.")
    poster: dict[str, RutPost] = {}
    for rut_id_raw, post_raw in rutor_raw.items():
        rut_id = _validera_segment(rut_id_raw, "rut_id")
        if not isinstance(post_raw, Mapping):
            raise RutIndexFel(f"Ogiltig rutpost för '{rut_id}' i rutindex.")
        har_nan = post_raw.get("har_nan_i_karna", False)
        nan_andel = post_raw.get("nan_andel_karna", 0.0)
        sg_fel = post_raw.get("sankgraf_k2_fel")
        poster[rut_id] = RutPost(
            rut_id=rut_id,
            bbox_3011=_validera_bbox(post_raw.get("bbox_3011"), f"rutor.{rut_id}.bbox_3011"),
            k1_sha256=_validera_sha256(
                post_raw.get("k1_sha256"), f"rutor.{rut_id}.k1_sha256", tillat_none=False
            )
            or "",
            sankgraf_k2_sha256=_validera_sha256(
                post_raw.get("sankgraf_k2_sha256"),
                f"rutor.{rut_id}.sankgraf_k2_sha256",
                tillat_none=True,
            ),
            horisont_sha256=_validera_sha256(
                post_raw.get("horisont_sha256"),
                f"rutor.{rut_id}.horisont_sha256",
                tillat_none=True,
            ),
            har_nan_i_karna=har_nan,
            nan_andel_karna=nan_andel,
            sankgraf_k2_fel=sg_fel,
        )

    return RutIndex(
        kontrakt=KONTRAKT_RUTINDEX,
        kommun=kommun,
        epsg=epsg,
        rutstorlek_m=rutstorlek_m,
        s3_prefix=s3_prefix,
        s3_lager_versioner=s3_lager_versioner,
        rutor=poster,
    )


def rutor_for_avgransning(
    index: RutIndex,
    bbox_3011: Bbox3011,
    *,
    buffert_m: float = 0.0,
) -> tuple[RutPost, ...]:
    """Returnerar alla `RutPost` i `index` som överlappar `bbox_3011` utvidgad med `buffert_m`."""
    bb = _validera_bbox(bbox_3011, "avgransning_3011")
    b = _validera_tal(buffert_m, "buffert_m")
    if b < 0.0:
        raise RutIndexFel(f"buffert_m måste vara >= 0, fick {b}.")
    x0, y0, x1, y1 = bb[0] - b, bb[1] - b, bb[2] + b, bb[3] + b
    traffar = [
        post
        for post in index.rutor.values()
        if post.bbox_3011[2] > x0
        and post.bbox_3011[0] < x1
        and post.bbox_3011[3] > y0
        and post.bbox_3011[1] < y1
    ]
    traffar.sort(key=lambda p: p.rut_id)
    return tuple(traffar)


def ar_s3_geografi(manifest: Mapping[str, Any]) -> bool:
    """Sant när geografins `lager.k1_rutnat` lagras i S3 (`lagring == "s3"`)."""
    lager = manifest.get("lager")
    if not isinstance(lager, Mapping):
        return False
    k1 = lager.get("k1_rutnat")
    if not isinstance(k1, Mapping):
        return False
    return str(k1.get("lagring", "")).strip().lower() == LAGRING_S3


def rutindex_sokvag_for_manifest(
    geo_rot: str | Path,
    manifest: Mapping[str, Any],
) -> tuple[Path, str | None]:
    """Löser upp och säkerhetsvaliderar `rutindex.json`-sökvägen för en S3-geografi."""
    if not ar_s3_geografi(manifest):
        raise RutIndexFel("Manifestet anger inte en S3-geografi (lager.k1_rutnat.lagring != 's3').")
    geo_id = manifest.get("id")
    version = manifest.get("version")
    if not isinstance(geo_id, str) or not isinstance(version, str):
        raise RutIndexFel("Manifestet saknar giltigt 'id' eller 'version'.")
    geo_rot_p = Path(geo_rot).resolve()
    vmapp = versionsmapp(geo_rot_p, geo_id, version)
    if vmapp.is_symlink():
        raise RutIndexFel(f"Versionsmappen för {geo_id}@{version} får inte vara en symlänk.")
    vmapp_abs = vmapp.resolve()
    if not vmapp_abs.is_relative_to(geo_rot_p):
        raise RutIndexFel(f"Versionsmappen för {geo_id}@{version} ligger utanför geo-roten.")

    k1_info = manifest["lager"]["k1_rutnat"]
    filnamn_raw = k1_info.get("rutindex_fil", RUTINDEX_FILNAMN)
    if (
        not isinstance(filnamn_raw, str)
        or "/" in filnamn_raw
        or "\\" in filnamn_raw
        or ".." in filnamn_raw
        or not _FILNAMN_RE.match(filnamn_raw.strip())
    ):
        raise RutIndexFel(f"Ogiltigt rutindex_fil i manifestet: {filnamn_raw!r}.")
    filnamn = filnamn_raw.strip()
    fil = vmapp_abs / filnamn
    if fil.is_symlink():
        raise RutIndexFel(f"Rutindexfilen '{filnamn}' får inte vara en symlänk.")
    if not fil.resolve().is_relative_to(vmapp_abs):
        raise RutIndexFel(f"Rutindexfilen '{filnamn}' pekar utanför versionsmappen.")

    rutindex_sha = _validera_sha256(
        k1_info.get("rutindex_sha256"), "lager.k1_rutnat.rutindex_sha256", tillat_none=True
    )
    return fil, rutindex_sha


def las_rutindex_for_manifest(
    geo_rot: str | Path,
    manifest: Mapping[str, Any],
    *,
    verifiera_sha256: bool = True,
) -> tuple[Path, RutIndex]:
    """Läser, verifierar och kontrollerar `rutindex.json` för en S3-geografis manifest."""
    fil, rutindex_sha = rutindex_sokvag_for_manifest(geo_rot, manifest)
    if verifiera_sha256 and rutindex_sha is None:
        raise RutIndexFel("S3-geografins manifest saknar 'lager.k1_rutnat.rutindex_sha256'.")
    index = las_rutindex(fil, forvantad_sha256=rutindex_sha if verifiera_sha256 else None)

    k1_info = manifest["lager"]["k1_rutnat"]
    k1_kommun = k1_info.get("kommun")
    if isinstance(k1_kommun, str) and k1_kommun.strip() and k1_kommun.strip() != index.kommun:
        raise RutIndexFel(
            f"Kommun i manifestets k1_rutnat ({k1_kommun!r}) matchar inte rutindex ({index.kommun!r})."
        )
    man_kommun = manifest.get("kommun")
    if isinstance(man_kommun, str) and man_kommun.strip() and man_kommun.strip() != index.kommun:
        raise RutIndexFel(
            f"Kommun i manifestet ({man_kommun!r}) matchar inte rutindex ({index.kommun!r})."
        )
    return fil, index


__all__ = [
    "Bbox3011",
    "KONTRAKT_RUTINDEX",
    "LAGRING_LOKAL",
    "LAGRING_S3",
    "RUTINDEX_EPSG",
    "RUTINDEX_FILNAMN",
    "RutIndex",
    "RutIndexFel",
    "RutPost",
    "ar_s3_geografi",
    "las_rutindex",
    "las_rutindex_for_manifest",
    "rutindex_sokvag_for_manifest",
    "rutor_for_avgransning",
    "skriv_rutindex",
]
