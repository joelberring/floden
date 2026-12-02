# ruff: noqa: E501
"""K38 fail-closed on-demand rutströmning för S3-stadsgeografier med lokal LRU-cache.

Hämtar enbart de `500×500 m`-rutor (`k1`, `sankgraf_k2`, `horisont`) som ett projekts
avgränsning (+ buffert) faktiskt berör ur `ObjektLagring` (Hetzner S3 eller lokal
`LokalLagring` i tester), verifierar varje fils SHA-256 och rutdelens `trad_hash` mot
`rutindex.json`, lagrar i en delad lokal LRU-cache och materialiserar en symlänksfri
`LokalRutVy` som befintliga fysikmotorer (`vatten`, `dagsljus`, `karna`) läser direkt.

Säkerhetsinvarianter (K38 / `AGENTS.md`, fail-closed):
- Vägrar alltid hämta från S3 om `manifest["oppen_for_mcp"] is not True`, om
  `kallor.byggnader.stangd` är sant eller om `byggnadskalla == "lokal_fil"`.
- Validerar `kommun` och varje `rut_id` strikt med `_validera_segment_strikt` (inga
  path-traversal-segment eller förbjudna dataklass-segment).
- Varje hämtat delmanifest (`k1_manifest.json`, `sankgraf_k2_manifest.json`,
  `horisont_manifest.json`) måste ange `dataklass == "oppen"`, rätt kontrakt och
  enbart vitlistade filnamn.
- Varje nedladdad och cachad fil verifieras med SHA-256 samt `trad_hash` mot
  `rutindex.json` innan den committas atomiskt via temp-mapp + `os.replace`.
- Använder aldrig symlänkar i cache eller materialiserad rutvy (hårdlänkar med
  atomisk kopia som reserv).
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import re
import shutil
import struct
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from gemensamt.hash import sha256_fil
from gemensamt.lokal_cache import (
    BYTES_PER_GB,
    TEMPFIL_PREFIX,
    StadaResultat,
    las_lokal_cache_konfig,
    markera_cache_anvand,
    stada_lokal_cache,
)
from gemensamt.objektlagring import (
    ObjektLagring,
    ObjektLagringFel,
    las_lagring_konfig,
    skapa_lagring,
)
from geografi.modell import GeografiFel, trad_hash
from geografi.rutindex import (
    Bbox3011,
    RutIndex,
    RutPost,
    ar_s3_geografi,
    las_rutindex_for_manifest,
    rutor_for_avgransning,
)
from geografi.s3_sync import (
    HORISONT_MANIFEST_FIL,
    HORISONT_MANIFEST_KONTRAKT,
    HORISONT_TILLATNA_FILER,
    K1_MANIFEST_FIL,
    K1_MANIFEST_KONTRAKT,
    K1_TILLATNA_FILER,
    SANKGRAF_K2_MANIFEST_FIL,
    SANKGRAF_K2_MANIFEST_KONTRAKT,
    SANKGRAF_K2_TILLATNA_FILER,
    K38SyncNekad,
    S3SyncFel,
    _validera_segment_strikt,
    horisont_s3_nyckel,
    k1_s3_nyckel,
    sankgraf_k2_s3_nyckel,
)

STANDARD_S3_GEO_CACHE_MAX_GB: float = 6.0
STANDARD_S3_GEO_CACHE_ALDER_DAGAR: float = 14.0
STANDARD_S3_GEO_LAGER: tuple[str, ...] = ("k1", "sankgraf_k2", "horisont")
TILLATNA_S3_GEO_LAGER: frozenset[str] = frozenset(STANDARD_S3_GEO_LAGER)

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_K38_NEKAD_TEXT = (
    "Nekad (K38): geografin uppfyller inte kraven för öppen S3-rutströmning "
    "(kräver oppen_for_mcp=true, öppen byggnadskälla och godkänd dataklass='oppen')."
)

_RUT_LAS_META_LOCK = threading.Lock()
_RUT_LAS_TABELL: dict[tuple[str, str, str, str], threading.Lock] = {}
_VY_LAS_TABELL: dict[str, threading.Lock] = {}
_STADNING_LOCK = threading.Lock()
_STADNING_TRAD_LOCK = threading.Lock()
_AKTIV_STADNING_TRAD: threading.Thread | None = None


class S3RutKallaFel(GeografiFel):
    """Fel vid on-demand-hämtning, verifiering eller materialisering av S3-rutor."""


class K38RutKallaNekad(S3RutKallaFel, K38SyncNekad):
    """K38 fail-closed-avvisning vid försök att strömma icke-öppen data från S3."""


class _S3NyckelFn(Protocol):
    def __call__(
        self,
        kommun: str,
        rut_id: str,
        filnamn: str,
        *,
        version: str | None = None,
    ) -> str: ...


def _cache_del_mappnamn(delnamn: str, s3_version: str | None) -> str:
    """Returnerar lokalt cache-delnamn (`k1` för oversionerad S3, `k1_v6` för versionerad)."""
    if not s3_version:
        return delnamn
    return f"{delnamn}_{s3_version}"


@dataclass(frozen=True)
class _DelSpec:
    namn: str
    kontrakt: str
    manifest_fil: str
    tillatna_filer: frozenset[str]
    nyckel_fn: _S3NyckelFn
    kraver_mark_tif: bool = False


_DEL_SPECAR: Mapping[str, _DelSpec] = {
    "k1": _DelSpec(
        namn="k1",
        kontrakt=K1_MANIFEST_KONTRAKT,
        manifest_fil=K1_MANIFEST_FIL,
        tillatna_filer=K1_TILLATNA_FILER,
        nyckel_fn=k1_s3_nyckel,
        kraver_mark_tif=True,
    ),
    "sankgraf_k2": _DelSpec(
        namn="sankgraf_k2",
        kontrakt=SANKGRAF_K2_MANIFEST_KONTRAKT,
        manifest_fil=SANKGRAF_K2_MANIFEST_FIL,
        tillatna_filer=SANKGRAF_K2_TILLATNA_FILER,
        nyckel_fn=sankgraf_k2_s3_nyckel,
    ),
    "horisont": _DelSpec(
        namn="horisont",
        kontrakt=HORISONT_MANIFEST_KONTRAKT,
        manifest_fil=HORISONT_MANIFEST_FIL,
        tillatna_filer=HORISONT_TILLATNA_FILER,
        nyckel_fn=horisont_s3_nyckel,
    ),
}


@dataclass(frozen=True)
class LokalRutVy:
    """Materialiserad, symlänksfri rutvy på disk som fysikmotorerna kan läsa direkt.

    `hamtade_fran_s3` och `cache_traffar` listar rutdelar i formatet `"<rut_id>/<del>"`
    (t.ex. `"mm_-210000_6413500/k1"`).
    """

    k1_rot: Path
    sankgraf_k2_rot: Path | None
    horisont_rot: Path | None
    rutor_k1: tuple[str, ...]
    rutor_sankgraf: tuple[str, ...]
    rutor_horisont: tuple[str, ...]
    hamtade_fran_s3: tuple[str, ...]
    cache_traffar: tuple[str, ...]


@dataclass(frozen=True)
class _RutDelUppdrag:
    kommun: str
    rut_id: str
    delnamn: str
    forvantad_del_sha256: str
    mal_mapp: Path
    s3_version: str | None = None

    @property
    def etikett(self) -> str:
        return f"{self.rut_id}/{self.delnamn}"


@dataclass(frozen=True)
class _RutDelUtfall:
    etikett: str
    cache_traff: bool
    manifest_data: Mapping[str, Any]


def _rut_del_las(cache_rot: Path, kommun: str, rut_id: str, delnamn: str) -> threading.Lock:
    nyckel = (str(cache_rot), kommun, rut_id, delnamn)
    with _RUT_LAS_META_LOCK:
        las = _RUT_LAS_TABELL.get(nyckel)
        if las is None:
            las = threading.Lock()
            _RUT_LAS_TABELL[nyckel] = las
        return las


def _vy_las(vy_rot: Path) -> threading.Lock:
    nyckel = str(vy_rot)
    with _RUT_LAS_META_LOCK:
        las = _VY_LAS_TABELL.get(nyckel)
        if las is None:
            las = threading.Lock()
            _VY_LAS_TABELL[nyckel] = las
        return las


def _kontrollera_k38_manifest(manifest: Mapping[str, Any]) -> None:
    """K38 fail-closed-spärr mot icke-öppna geografier (läcker aldrig stängda namn/sökvägar)."""
    if manifest.get("oppen_for_mcp") is not True:
        raise K38RutKallaNekad(_K38_NEKAD_TEXT)
    kallor = manifest.get("kallor")
    bygg_kalla_obj = kallor.get("byggnader") if isinstance(kallor, Mapping) else None
    if isinstance(bygg_kalla_obj, Mapping) and bool(bygg_kalla_obj.get("stangd", False)):
        raise K38RutKallaNekad(_K38_NEKAD_TEXT)
    parametrar = manifest.get("parametrar")
    param_bygg_kalla = (
        str(parametrar.get("byggnadskalla", "")).strip() if isinstance(parametrar, Mapping) else ""
    )
    kalla_bygg_kalla = (
        str(bygg_kalla_obj.get("kalla", "")).strip() if isinstance(bygg_kalla_obj, Mapping) else ""
    )
    if param_bygg_kalla == "lokal_fil" or kalla_bygg_kalla == "lokal_fil":
        raise K38RutKallaNekad(_K38_NEKAD_TEXT)


def _validera_del_manifest(
    raa: Any,
    *,
    spec: _DelSpec,
    kommun: str,
    rut_id: str,
    forvantad_del_sha256: str,
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Validerar ett rutdelsmanifest (`k1`/`sankgraf_k2`/`horisont`) strikt mot K38 och SHA-256."""
    if not isinstance(raa, Mapping):
        raise S3RutKallaFel(f"Ogiltigt {spec.namn}-manifest (ej JSON-objekt) för {rut_id}.")
    if str(raa.get("dataklass", "")).strip().lower() != "oppen":
        raise K38RutKallaNekad(_K38_NEKAD_TEXT)
    if raa.get("kontrakt") != spec.kontrakt:
        raise S3RutKallaFel(
            f"Ogiltigt kontrakt i {spec.namn}-manifest för {rut_id}: "
            f"förväntade {spec.kontrakt!r}, fick {raa.get('kontrakt')!r}."
        )
    man_kommun = raa.get("kommun")
    if man_kommun is not None and str(man_kommun).strip() != kommun:
        raise S3RutKallaFel(
            f"{spec.namn}-manifestets kommun ({man_kommun!r}) stämmer inte med förväntad ({kommun!r})."
        )
    man_ruta = raa.get("rut_id")
    if man_ruta is not None and str(man_ruta).strip() != rut_id:
        raise S3RutKallaFel(
            f"{spec.namn}-manifestets rut_id ({man_ruta!r}) stämmer inte med förväntad ({rut_id!r})."
        )

    filer_raw = raa.get("filer")
    if not isinstance(filer_raw, list) or not filer_raw:
        raise S3RutKallaFel(f"{spec.namn}-manifestet för {rut_id} saknar fillista.")

    poster: dict[str, str] = {}
    for post in filer_raw:
        if not isinstance(post, Mapping):
            raise S3RutKallaFel(f"Ogiltig filpost i {spec.namn}-manifest för {rut_id}.")
        filnamn = post.get("fil")
        sha = post.get("sha256")
        if not isinstance(filnamn, str) or filnamn not in spec.tillatna_filer:
            raise S3RutKallaFel(
                f"Otillåtet filnamn i {spec.namn}-manifest för {rut_id}: {filnamn!r}."
            )
        if not isinstance(sha, str) or not _SHA256_RE.match(sha.strip()):
            raise S3RutKallaFel(
                f"Ogiltig SHA-256 i {spec.namn}-manifest för {rut_id}/{filnamn}."
            )
        if filnamn in poster:
            raise S3RutKallaFel(
                f"Duplicerat filnamn i {spec.namn}-manifest för {rut_id}: {filnamn!r}."
            )
        poster[filnamn] = sha.strip().lower()

    if spec.kraver_mark_tif and "mark.tif" not in poster:
        raise S3RutKallaFel(f"K1-manifestet för {rut_id} saknar obligatorisk 'mark.tif'.")

    sorterade = sorted(poster.items(), key=lambda x: x[0])
    beraknad_del_sha = trad_hash(sorterade).lower()
    if beraknad_del_sha != forvantad_del_sha256.lower():
        raise S3RutKallaFel(
            f"SHA-256-avvikelse för {rut_id}/{spec.namn} mot rutindex.json "
            f"(förväntade {forvantad_del_sha256[:12]}…, fick {beraknad_del_sha[:12]}…)."
        )
    return dict(raa), sorterade


def _ar_giltig_cache(uppdrag: _RutDelUppdrag, spec: _DelSpec) -> dict[str, Any] | None:
    """Returnerar manifestdata om lokal cache är komplett och SHA-256-verifierad, annars None."""
    mal = uppdrag.mal_mapp
    if mal.is_symlink() or not mal.is_dir():
        return None
    man_fil = mal / spec.manifest_fil
    if man_fil.is_symlink() or not man_fil.is_file():
        return None
    try:
        mal_abs = mal.resolve()
        if not man_fil.resolve().is_relative_to(mal_abs):
            return None
        raa = json.loads(man_fil.read_text(encoding="utf-8"))
        manifest_data, sorterade = _validera_del_manifest(
            raa,
            spec=spec,
            kommun=uppdrag.kommun,
            rut_id=uppdrag.rut_id,
            forvantad_del_sha256=uppdrag.forvantad_del_sha256,
        )
    except (OSError, UnicodeDecodeError, ValueError, S3RutKallaFel, K38RutKallaNekad):
        return None

    verifierade_paths: list[Path] = [man_fil]
    for filnamn, forv_sha in sorterade:
        lokal_fil = mal / filnamn
        if lokal_fil.is_symlink() or not lokal_fil.is_file():
            return None
        try:
            if not lokal_fil.resolve().is_relative_to(mal_abs):
                return None
            if sha256_fil(lokal_fil).lower() != forv_sha:
                return None
        except OSError:
            return None
        verifierade_paths.append(lokal_fil)

    for f in verifierade_paths:
        markera_cache_anvand(f)
    return manifest_data


def _ersatt_katalog_atomiskt(tmp_mapp: Path, mal_mapp: Path) -> None:
    """Ersätter `mal_mapp` med `tmp_mapp` atomiskt utan att lämna halvfärdig katalog."""
    gammal: Path | None = None
    if mal_mapp.exists() or mal_mapp.is_symlink():
        gammal = mal_mapp.parent / f"{TEMPFIL_PREFIX}old_{mal_mapp.name}_{os.getpid()}_{threading.get_ident()}"
        if gammal.exists():
            shutil.rmtree(gammal, ignore_errors=True)
        os.replace(mal_mapp, gammal)
    try:
        os.replace(tmp_mapp, mal_mapp)
    except BaseException:
        if gammal is not None and gammal.exists() and not mal_mapp.exists():
            os.replace(gammal, mal_mapp)
        raise
    finally:
        if gammal is not None and gammal.exists():
            shutil.rmtree(gammal, ignore_errors=True)


def _ladda_ner_och_committa(
    uppdrag: _RutDelUppdrag,
    spec: _DelSpec,
    hamta_lagring: Callable[[], ObjektLagring],
) -> _RutDelUtfall:
    """Kontrollerar cache under per-ruta-lås, hämtar från S3 vid miss och committar atomiskt."""
    las = _rut_del_las(uppdrag.mal_mapp.parents[2], uppdrag.kommun, uppdrag.rut_id, uppdrag.mal_mapp.name)
    with las:
        cachad = _ar_giltig_cache(uppdrag, spec)
        if cachad is not None:
            return _RutDelUtfall(etikett=uppdrag.etikett, cache_traff=True, manifest_data=cachad)

        obj = hamta_lagring()
        uppdrag.mal_mapp.parent.mkdir(parents=True, exist_ok=True)
        tmp_mapp = Path(
            tempfile.mkdtemp(
                prefix=f"{TEMPFIL_PREFIX}dl_{uppdrag.delnamn}_",
                dir=str(uppdrag.mal_mapp.parent),
            )
        )
        try:
            tmp_abs = tmp_mapp.resolve()
            man_nyckel = spec.nyckel_fn(
                uppdrag.kommun, uppdrag.rut_id, spec.manifest_fil, version=uppdrag.s3_version
            )
            tmp_man = tmp_mapp / spec.manifest_fil
            try:
                obj.ladda_ner_fil(man_nyckel, tmp_man)
                raa = json.loads(tmp_man.read_text(encoding="utf-8"))
            except (ObjektLagringFel, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise S3RutKallaFel(
                    f"Kunde inte hämta {spec.namn}-manifest för {uppdrag.rut_id} ({man_nyckel}): {exc}"
                ) from exc

            manifest_data, sorterade = _validera_del_manifest(
                raa,
                spec=spec,
                kommun=uppdrag.kommun,
                rut_id=uppdrag.rut_id,
                forvantad_del_sha256=uppdrag.forvantad_del_sha256,
            )

            faktiska_haschar: list[tuple[str, str]] = []
            for filnamn, forv_sha in sorterade:
                fil_nyckel = spec.nyckel_fn(
                    uppdrag.kommun, uppdrag.rut_id, filnamn, version=uppdrag.s3_version
                )
                mal_fil = tmp_mapp / filnamn
                if not mal_fil.resolve().is_relative_to(tmp_abs):
                    raise S3RutKallaFel(f"Säkerhetsfel: ogiltig målsökväg för {uppdrag.rut_id}/{filnamn}.")
                try:
                    obj.ladda_ner_fil(fil_nyckel, mal_fil)
                except ObjektLagringFel as exc:
                    raise S3RutKallaFel(
                        f"Kunde inte hämta {spec.namn}-fil {fil_nyckel} från S3: {exc}"
                    ) from exc
                if mal_fil.is_symlink() or not mal_fil.is_file():
                    raise S3RutKallaFel(
                        f"Säkerhetsfel: nedladdad fil är saknad eller symlänk ({uppdrag.rut_id}/{filnamn})."
                    )
                faktisk_sha = sha256_fil(mal_fil).lower()
                if faktisk_sha != forv_sha:
                    raise S3RutKallaFel(
                        f"SHA-256-avvikelse för {fil_nyckel}: "
                        f"förväntade {forv_sha[:12]}…, fick {faktisk_sha[:12]}…."
                    )
                faktiska_haschar.append((filnamn, faktisk_sha))

            if trad_hash(faktiska_haschar).lower() != uppdrag.forvantad_del_sha256.lower():
                raise S3RutKallaFel(
                    f"Verifiering av {uppdrag.rut_id}/{spec.namn} misslyckades efter nedladdning."
                )

            _ersatt_katalog_atomiskt(tmp_mapp, uppdrag.mal_mapp)
            for fil in (uppdrag.mal_mapp / spec.manifest_fil, *(uppdrag.mal_mapp / f for f, _ in sorterade)):
                markera_cache_anvand(fil)
            return _RutDelUtfall(etikett=uppdrag.etikett, cache_traff=False, manifest_data=manifest_data)
        except BaseException:
            shutil.rmtree(tmp_mapp, ignore_errors=True)
            raise


def _las_s3_cache_konfig(
    *,
    cache_rot: str | Path | None = None,
    konfig: Mapping[str, Any] | None = None,
    miljo: Mapping[str, str] | None = None,
) -> tuple[Path, float, float]:
    """Läser cache-rot och LRU-tak (standard 6 GB via `FLODEN_LOKAL_CACHE_MAX_GB`)."""
    env = os.environ if miljo is None else miljo
    bas_kfg = las_lokal_cache_konfig(konfig, miljo=env)
    rot = Path(cache_rot) if cache_rot is not None else bas_kfg.mapp
    if rot.is_symlink():
        raise S3RutKallaFel(f"Cachemappen får inte vara en symlänk: {rot}")
    # Respektera explicit satt FLODEN_LOKAL_CACHE_MAX_GB eller [lagring.lokal_cache].max_gb;
    # fall annars tillbaka på 6 GB-standarden för S3-stadsgeografi.
    lagring_sek = konfig.get("lagring", {}) if isinstance(konfig, Mapping) else {}
    lokal_sek = lagring_sek.get("lokal_cache", {}) if isinstance(lagring_sek, Mapping) else {}
    har_explicit_max = bool(env.get("FLODEN_LOKAL_CACHE_MAX_GB", "").strip()) or (
        isinstance(lokal_sek, Mapping) and lokal_sek.get("max_gb") is not None
    )
    max_gb = bas_kfg.max_gb if har_explicit_max else STANDARD_S3_GEO_CACHE_MAX_GB
    return rot, max_gb, bas_kfg.max_alder_dagar


def _katalog_storlek_bytes(rot: Path) -> int:
    """Summerar unik diskstorlek i byte (deduplicerar hårdlänkar på `(st_dev, st_ino)`)."""
    total = 0
    if not rot.is_dir() or rot.is_symlink():
        return 0
    sedda_inoder: set[tuple[int, int]] = set()
    for aktuell_str, mappar, filer in os.walk(rot, topdown=True, followlinks=False):
        aktuell = Path(aktuell_str)
        mappar[:] = [m for m in mappar if not (aktuell / m).is_symlink()]
        for filnamn in filer:
            if filnamn.startswith(TEMPFIL_PREFIX):
                continue
            fil = aktuell / filnamn
            if fil.is_symlink():
                continue
            try:
                st = fil.lstat()
            except OSError:
                continue
            nyckel = (int(st.st_dev), int(st.st_ino))
            if nyckel in sedda_inoder:
                continue
            sedda_inoder.add(nyckel)
            total += int(st.st_size)
    return total


def _samla_inoder(rot: Path) -> set[tuple[int, int]]:
    """Returnerar alla `(st_dev, st_ino)` för vanliga, icke-temporära filer under `rot`."""
    inoder: set[tuple[int, int]] = set()
    if not rot.is_dir() or rot.is_symlink():
        return inoder
    for aktuell_str, mappar, filer in os.walk(rot, topdown=True, followlinks=False):
        aktuell = Path(aktuell_str)
        mappar[:] = [m for m in mappar if not (aktuell / m).is_symlink()]
        for filnamn in filer:
            if filnamn.startswith(TEMPFIL_PREFIX):
                continue
            fil = aktuell / filnamn
            if fil.is_symlink():
                continue
            try:
                st = fil.lstat()
            except OSError:
                continue
            inoder.add((int(st.st_dev), int(st.st_ino)))
    return inoder


def _vy_mapp_inoder_och_alder(mapp: Path) -> tuple[set[tuple[int, int]], float, int]:
    """Returnerar `(inoder, nyaste_ts, unika_bytes)` för en materialiserad vymapp."""
    inoder: set[tuple[int, int]] = set()
    nyaste_ts = 0.0
    total_bytes = 0
    for aktuell_str, mappar, filer in os.walk(mapp, topdown=True, followlinks=False):
        aktuell = Path(aktuell_str)
        mappar[:] = [m for m in mappar if not (aktuell / m).is_symlink()]
        for filnamn in filer:
            if filnamn.startswith(TEMPFIL_PREFIX):
                continue
            fil = aktuell / filnamn
            if fil.is_symlink():
                continue
            try:
                st = fil.lstat()
            except OSError:
                continue
            nyckel = (int(st.st_dev), int(st.st_ino))
            if nyckel not in inoder:
                inoder.add(nyckel)
                total_bytes += int(st.st_size)
            ts = max(float(st.st_mtime), float(st.st_atime))
            if ts > nyaste_ts:
                nyaste_ts = ts
    if nyaste_ts == 0.0:
        try:
            nyaste_ts = float(mapp.lstat().st_mtime)
        except OSError:
            nyaste_ts = 0.0
    return inoder, nyaste_ts, total_bytes


def _rensa_tomma_vy_mappar(rot: Path) -> None:
    if not rot.is_dir() or rot.is_symlink():
        return
    rot_abs = rot.resolve()
    for aktuell_str, mappar, _ in os.walk(rot_abs, topdown=False, followlinks=False):
        aktuell = Path(aktuell_str)
        for m in mappar:
            kand = aktuell / m
            if kand.is_symlink():
                continue
            try:
                kand_abs = kand.resolve()
                if kand_abs != rot_abs and kand_abs.is_relative_to(rot_abs):
                    kand.rmdir()
            except OSError:
                pass


def stada_s3_cache(
    cache_rot: str | Path,
    *,
    max_gb: float = STANDARD_S3_GEO_CACHE_MAX_GB,
    max_alder_dagar: float = STANDARD_S3_GEO_CACHE_ALDER_DAGAR,
    skyddad_vy_rot: str | Path | None = None,
    projekt_vy_rotter: Sequence[str | Path] = (),
    torrkor: bool = False,
    nu_ts: float | None = None,
) -> StadaResultat:
    """Städar lokal S3-cache (`s3_geo/` + temporära `s3_vy/`) så riktiga diskblock frigörs.

    När `stada_lokal_cache` tar bort rutfiler i `s3_geo/` skulle kvardröjande hårdlänkar i
    temporära `s3_vy/`-vyer hålla `st_nlink >= 1` och hindra ext4 från att frigöra diskblock.
    Den här funktionen identifierar alla rensade inoder i `s3_geo/` och tar samtidigt bort
    inaktuella/gamla temporära `s3_vy`-vyer (aldrig `skyddad_vy_rot`).

    Projektspecifika `<projekt>/_s3_vy`-kataloger (utanför `cache_rot`) behålls för aktiva
    projekt men kan städas säkert genom att skicka in dem via `projekt_vy_rotter` — eftersom
    `bygg_geografikalla` och `_sakerstall_projekt_k1` automatiskt återskapar `_s3_vy` ur S3
    vid nästa öppning.
    """
    rot_path = Path(cache_rot)
    if rot_path.is_symlink():
        raise S3RutKallaFel(f"Cachemappen får inte vara en symlänk: {rot_path}")
    rot_abs = rot_path.resolve()
    s3_geo_rot = rot_abs / "s3_geo"
    s3_vy_rot = rot_abs / "s3_vy"
    skyddad_abs = Path(skyddad_vy_rot).resolve() if skyddad_vy_rot is not None else None
    nu = time.time() if nu_ts is None else float(nu_ts)
    alder_grans_s = float(max_alder_dagar) * 86400.0
    max_bytes = int(float(max_gb) * BYTES_PER_GB)

    inoder_fore = _samla_inoder(s3_geo_rot)
    res = stada_lokal_cache(
        s3_geo_rot,
        max_gb=max_gb,
        max_alder_dagar=max_alder_dagar,
        torrkor=torrkor,
        nu_ts=nu,
    )
    if torrkor:
        return res

    inoder_efter = _samla_inoder(s3_geo_rot)
    rensade_inoder = inoder_fore - inoder_efter

    # 1. Rensa temporära s3_vy/<kommun>/<vy_nyckel>-vyer som håller hårdlänkar till rensade
    #    inoder eller har överskridit maxålder (aldrig skyddad_vy_rot).
    if s3_vy_rot.is_dir() and not s3_vy_rot.is_symlink():
        s3_vy_abs = s3_vy_rot.resolve()
        kvar_vyer: list[tuple[float, Path]] = []
        for kommun_mapp in sorted(s3_vy_abs.iterdir()):
            if kommun_mapp.is_symlink() or not kommun_mapp.is_dir():
                continue
            for vy_mapp in sorted(kommun_mapp.iterdir()):
                if vy_mapp.is_symlink() or not vy_mapp.is_dir():
                    continue
                try:
                    vy_abs = vy_mapp.resolve()
                except OSError:
                    continue
                if not vy_abs.is_relative_to(s3_vy_abs):
                    continue
                if skyddad_abs is not None and vy_abs == skyddad_abs:
                    continue
                vy_inoder, nyaste_ts, _ = _vy_mapp_inoder_och_alder(vy_abs)
                har_rensad_inod = bool(vy_inoder & rensade_inoder)
                for_gammal = (nu - nyaste_ts) > alder_grans_s
                if har_rensad_inod or for_gammal:
                    with _vy_las(vy_abs):
                        shutil.rmtree(vy_abs, ignore_errors=True)
                else:
                    kvar_vyer.append((nyaste_ts, vy_abs))

        # Om total unik storlek över s3_geo + s3_vy fortfarande överskrider budgeten:
        # ta bort äldsta icke-skyddade s3_vy-mapparna tills vi ligger inom taket.
        if kvar_vyer and _katalog_storlek_bytes(rot_abs) > max_bytes:
            kvar_vyer.sort(key=lambda item: (item[0], str(item[1])))
            for _ts, vy_abs in kvar_vyer:
                if _katalog_storlek_bytes(rot_abs) <= max_bytes:
                    break
                with _vy_las(vy_abs):
                    shutil.rmtree(vy_abs, ignore_errors=True)
        _rensa_tomma_vy_mappar(s3_vy_abs)

    # 2. Valfri städning av explicit angivna, inaktuella projektspecifika `_s3_vy`-vyer.
    for p_vy in projekt_vy_rotter:
        p_path = Path(p_vy)
        if p_path.is_symlink() or not p_path.is_dir() or p_path.name != "_s3_vy":
            continue
        try:
            p_abs = p_path.resolve()
        except OSError:
            continue
        if skyddad_abs is not None and p_abs == skyddad_abs:
            continue
        vy_inoder, nyaste_ts, _ = _vy_mapp_inoder_och_alder(p_abs)
        if bool(vy_inoder & rensade_inoder) or (nu - nyaste_ts) > alder_grans_s:
            with _vy_las(p_abs):
                shutil.rmtree(p_abs, ignore_errors=True)

    return res


def _trigga_s3_cache_stadning(
    cache_rot: Path,
    *,
    max_gb: float,
    max_alder_dagar: float,
    skyddad_vy_rot: Path | None,
    synkron: bool,
) -> None:
    """Kör S3-cachestädning synkront eller asynkront i daemon-tråd med icke-blockande try-lock."""
    global _AKTIV_STADNING_TRAD
    if synkron:
        with _STADNING_LOCK:
            stada_s3_cache(
                cache_rot,
                max_gb=max_gb,
                max_alder_dagar=max_alder_dagar,
                skyddad_vy_rot=skyddad_vy_rot,
            )
        return

    if not _STADNING_LOCK.acquire(blocking=False):
        return

    def _arbetare() -> None:
        try:
            stada_s3_cache(
                cache_rot,
                max_gb=max_gb,
                max_alder_dagar=max_alder_dagar,
                skyddad_vy_rot=skyddad_vy_rot,
            )
        except Exception:  # noqa: BLE001 - bakgrundsstädning får aldrig krascha processen
            pass
        finally:
            _STADNING_LOCK.release()

    trad = threading.Thread(target=_arbetare, name="floden-s3-lru-stada", daemon=True)
    with _STADNING_TRAD_LOCK:
        _AKTIV_STADNING_TRAD = trad
    trad.start()


def vanta_pa_cache_stadning(timeout_s: float = 5.0) -> bool:
    """Väntar på ev. pågående asynkron LRU-cachestädning (returnerar True när den är klar)."""
    with _STADNING_TRAD_LOCK:
        trad = _AKTIV_STADNING_TRAD
    if trad is None or not trad.is_alive():
        return True
    trad.join(timeout=timeout_s)
    return not trad.is_alive()


def _lanka_eller_kopiera_atomiskt(kalla: Path, mal: Path) -> None:
    """Materialiserar en fil utan symlänkar: hårdlänk när möjligt, annars atomisk kopia."""
    mal.parent.mkdir(parents=True, exist_ok=True)
    if mal.is_file() and not mal.is_symlink():
        try:
            st_k = kalla.lstat()
            st_m = mal.lstat()
            if (st_k.st_dev, st_k.st_ino) == (st_m.st_dev, st_m.st_ino):
                return
            if st_k.st_size == st_m.st_size and sha256_fil(kalla) == sha256_fil(mal):
                return
        except OSError:
            pass
    elif mal.is_symlink():
        mal.unlink(missing_ok=True)

    fd, tmp_namn = tempfile.mkstemp(prefix=f"{TEMPFIL_PREFIX}vy_", dir=str(mal.parent))
    os.close(fd)
    tmp = Path(tmp_namn)
    try:
        tmp.unlink(missing_ok=True)
        try:
            os.link(kalla, tmp)
        except OSError:
            shutil.copy2(kalla, tmp)
        os.replace(tmp, mal)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _skriv_json_atomiskt(fil: Path, data: Mapping[str, Any]) -> None:
    fil.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp_namn = tempfile.mkstemp(prefix=f"{TEMPFIL_PREFIX}meta_", dir=str(fil.parent))
    tmp = Path(tmp_namn)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, fil)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _materialisera_del_rot(
    *,
    del_rot: Path,
    s3_geo_rot: Path,
    kommun: str,
    poster: Sequence[RutPost],
    spec: _DelSpec,
    s3_version: str | None = None,
) -> tuple[str, ...]:
    """Materialiserar utvalda rutor i `del_rot/<rut_id>/` (utan symlänkar och utan `*_manifest.json`)."""
    del_rot.mkdir(parents=True, exist_ok=True)
    onskade_ids = {p.rut_id for p in poster}
    # Rensa ev. gamla rutor i vy-mappen som inte ingår i det aktuella urvalet.
    for bef in list(del_rot.iterdir()):
        if bef.name.startswith(".") or bef.name in (
            "sankgraf_k2_meta.json",
            "horisont_meta.json",
        ):
            continue
        if bef.name not in onskade_ids:
            if bef.is_symlink() or bef.is_file():
                bef.unlink(missing_ok=True)
            elif bef.is_dir():
                shutil.rmtree(bef, ignore_errors=True)

    cache_delnamn = _cache_del_mappnamn(spec.namn, s3_version)
    materialiserade: list[str] = []
    for post in sorted(poster, key=lambda p: p.rut_id):
        kalla_mapp = s3_geo_rot / kommun / post.rut_id / cache_delnamn
        mal_mapp = del_rot / post.rut_id
        mal_mapp.mkdir(parents=True, exist_ok=True)
        aktiva_filer: set[str] = set()
        for filnamn in sorted(spec.tillatna_filer):
            kalla_fil = kalla_mapp / filnamn
            if kalla_fil.is_file() and not kalla_fil.is_symlink():
                _lanka_eller_kopiera_atomiskt(kalla_fil, mal_mapp / filnamn)
                aktiva_filer.add(filnamn)
        # Ta bort inaktuella filer i rutkatalogen som inte längre hör till rutan.
        for gammal_fil in list(mal_mapp.iterdir()):
            if gammal_fil.name.startswith(TEMPFIL_PREFIX):
                continue
            if gammal_fil.name not in aktiva_filer:
                if gammal_fil.is_symlink() or gammal_fil.is_file():
                    gammal_fil.unlink(missing_ok=True)
                elif gammal_fil.is_dir():
                    shutil.rmtree(gammal_fil, ignore_errors=True)
        materialiserade.append(post.rut_id)
    return tuple(materialiserade)


def _sankgraf_statistik_fran_lokal_fil(sg_rut_mapp: Path) -> tuple[int, int, float]:
    """Härleder `(antal_noder, antal_lovnoder, max_sankvolym_m3)` direkt ur lokal `sankgraf.json`."""
    sg_fil = sg_rut_mapp / "sankgraf.json"
    if not sg_fil.is_file() or sg_fil.is_symlink():
        return 0, 0, 0.0
    try:
        huvud = json.loads(sg_fil.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0, 0, 0.0
    if not isinstance(huvud, Mapping):
        return 0, 0, 0.0
    noder_raw = huvud.get("noder")
    noder = noder_raw if isinstance(noder_raw, list) else []
    antal_noder_raw = huvud.get("antal_noder")
    antal_noder = (
        int(antal_noder_raw)
        if isinstance(antal_noder_raw, int) and not isinstance(antal_noder_raw, bool)
        else len(noder)
    )
    antal_lovnoder = 0
    max_volym = 0.0
    for nod in noder:
        if not isinstance(nod, Mapping):
            continue
        barn = nod.get("barn_id")
        if not isinstance(barn, list) or len(barn) == 0:
            antal_lovnoder += 1
        vk = nod.get("volymkurva")
        if isinstance(vk, list) and vk:
            sista = vk[-1]
            if isinstance(sista, Mapping):
                v_raw = sista.get("v_m3")
                if isinstance(v_raw, int | float) and not isinstance(v_raw, bool):
                    v_f = float(v_raw)
                    if math.isfinite(v_f) and v_f > max_volym:
                        max_volym = v_f
    return antal_noder, antal_lovnoder, max_volym


def _skriv_sankgraf_meta(
    *,
    sankgraf_rot: Path,
    k1_rot: Path,
    manifest: Mapping[str, Any],
    poster: Sequence[RutPost],
    utfall_per_etikett: Mapping[str, _RutDelUtfall],
) -> None:
    """Skriver `sankgraf_k2_meta.json` kompatibel med `vatten.losare._hitta_forberaknad_sankgraf_k2`."""
    from vatten.blaytor import k1_filer
    from vatten.losare import (
        KONTRAKT_SANKGRAF_K2_LAGER,
        SANKGRAF_K2_META_FIL,
        _k1_sha256_for_indata,
    )

    k1_sha = str((manifest.get("lager") or {}).get("k1_rutnat", {}).get("sha256") or "")
    persistens_faktor: float | None = None
    rutor_meta: dict[str, dict[str, Any]] = {}
    for post in sorted(poster, key=lambda p: p.rut_id):
        utfall = utfall_per_etikett.get(f"{post.rut_id}/sankgraf_k2")
        man_data = utfall.manifest_data if utfall is not None else {}
        if persistens_faktor is None and man_data.get("persistens_faktor") is not None:
            persistens_faktor = float(man_data["persistens_faktor"])
        k1_filer_sha: dict[str, str] | None = None
        raw_sha = man_data.get("k1_filer_sha256")
        if isinstance(raw_sha, Mapping) and raw_sha:
            k1_filer_sha = {str(k): str(v) for k, v in raw_sha.items()}
        else:
            k1_rut_mapp = k1_rot / post.rut_id
            if (k1_rut_mapp / "mark.tif").is_file():
                k1_filer_sha = _k1_sha256_for_indata(k1_filer(k1_rut_mapp))
        if not k1_filer_sha:
            continue

        raw_noder = man_data.get("antal_noder")
        raw_lov = man_data.get("antal_lovnoder")
        raw_vol = man_data.get("max_sankvolym_m3")
        antal_noder: int | None = (
            int(raw_noder)
            if isinstance(raw_noder, int) and not isinstance(raw_noder, bool) and raw_noder >= 0
            else None
        )
        antal_lovnoder: int | None = (
            int(raw_lov)
            if isinstance(raw_lov, int) and not isinstance(raw_lov, bool) and raw_lov >= 0
            else None
        )
        max_sankvolym_m3: float | None = (
            float(raw_vol)
            if isinstance(raw_vol, int | float)
            and not isinstance(raw_vol, bool)
            and math.isfinite(float(raw_vol))
            and float(raw_vol) >= 0.0
            else None
        )
        if antal_noder is None or antal_lovnoder is None or max_sankvolym_m3 is None:
            fb_noder, fb_lov, fb_vol = _sankgraf_statistik_fran_lokal_fil(sankgraf_rot / post.rut_id)
            if antal_noder is None:
                antal_noder = fb_noder
            if antal_lovnoder is None:
                antal_lovnoder = fb_lov
            if max_sankvolym_m3 is None:
                max_sankvolym_m3 = fb_vol

        rutor_meta[post.rut_id] = {
            "k1_filer_sha256": k1_filer_sha,
            "antal_noder": antal_noder,
            "antal_lovnoder": antal_lovnoder,
            "max_sankvolym_m3": max_sankvolym_m3,
        }

    if not rutor_meta:
        return
    meta_payload: dict[str, Any] = {
        "kontrakt": KONTRAKT_SANKGRAF_K2_LAGER,
        "k1_sha256": k1_sha,
        "persistens_faktor": persistens_faktor,
        "rutor": rutor_meta,
    }
    _skriv_json_atomiskt(sankgraf_rot / SANKGRAF_K2_META_FIL, meta_payload)


def _rut_avstand_m(a: Bbox3011, b: Bbox3011) -> float:
    dx = max(0.0, max(b[0] - a[2], a[0] - b[2]))
    dy = max(0.0, max(b[1] - a[3], a[1] - b[3]))
    return float(math.hypot(dx, dy))


def dagsljus_k1_grannradie_m(
    manifest: Mapping[str, Any] | None = None,
    *,
    hojd_max_m: float = 60.0,
    h_min_grader: float = 5.0,
    cellstorlek_m: float = 1.0,
) -> float:
    """Beräknar dagsljusets konservativa påverkansradie `H_max / tan(h_min) + sqrt(2) * cell_m`.

    Använder exakt samma formel som `mappa.py` och `dagsljus.floden_losare` (≈ 687,22 m vid
    standardvärdena `hojd_max_m=60`, `h_min_grader=5°`, `cellstorlek_m=1 m`).
    """
    from karna.paverkan import dagsljus_paverkansradie_m

    eff_h_max = float(hojd_max_m)
    eff_h_min = float(h_min_grader)
    eff_cell = float(cellstorlek_m)
    par = manifest.get("parametrar") if isinstance(manifest, Mapping) else None
    if isinstance(par, Mapping):
        raw_h = par.get("hojd_max_m")
        if isinstance(raw_h, int | float) and not isinstance(raw_h, bool) and math.isfinite(float(raw_h)) and float(raw_h) > 0.0:
            eff_h_max = float(raw_h)
        raw_min = par.get("h_min_grader")
        if (
            isinstance(raw_min, int | float)
            and not isinstance(raw_min, bool)
            and math.isfinite(float(raw_min))
            and 0.0 < float(raw_min) < 90.0
        ):
            eff_h_min = float(raw_min)
        raw_cell = par.get("dagsljus_cellstorlek_m")
        if raw_cell is None:
            raw_cell = par.get("upplosning_m")
        if (
            isinstance(raw_cell, int | float)
            and not isinstance(raw_cell, bool)
            and math.isfinite(float(raw_cell))
            and float(raw_cell) > 0.0
        ):
            eff_cell = float(raw_cell)
    return float(dagsljus_paverkansradie_m(eff_h_max, eff_h_min) + math.sqrt(2.0) * eff_cell)


def _giltig_3d_form(varde: Any) -> list[int] | None:
    if not isinstance(varde, list | tuple) or len(varde) != 3:
        return None
    ut: list[int] = []
    for elem in varde:
        if isinstance(elem, bool) or not isinstance(elem, int) or elem <= 0:
            return None
        ut.append(int(elem))
    return ut


def _las_npy_header_form(fh: Any) -> list[int] | None:
    """Läser 3D-formen direkt ur en `.npy`-fils header (v1/v2/v3) utan att avkoda arraydata."""
    magic = fh.read(6)
    if magic != b"\x93NUMPY":
        return None
    ver = fh.read(2)
    if len(ver) != 2:
        return None
    major = ver[0]
    if major == 1:
        len_raw = fh.read(2)
        if len(len_raw) != 2:
            return None
        header_len = int(struct.unpack("<H", len_raw)[0])
    elif major in (2, 3):
        len_raw = fh.read(4)
        if len(len_raw) != 4:
            return None
        header_len = int(struct.unpack("<I", len_raw)[0])
    else:
        return None
    if header_len <= 0 or header_len > 65536:
        return None
    header_bytes = fh.read(header_len)
    encoding = "utf-8" if major == 3 else "latin-1"
    header_obj = ast.literal_eval(header_bytes.decode(encoding).strip())
    if not isinstance(header_obj, Mapping):
        return None
    return _giltig_3d_form(header_obj.get("shape"))


def _horisont_form_fran_npz(npz_fil: Path) -> list[int] | None:
    """Läser exakt `[K, H, W]` ur `horisont.npz` (primärt bara NPY-huvudet utan full avkodning)."""
    import numpy as np

    if not npz_fil.is_file() or npz_fil.is_symlink():
        return None
    try:
        with zipfile.ZipFile(npz_fil, mode="r") as zf:
            namnlista = set(zf.namelist())
            vald = (
                "h_rad.npy"
                if "h_rad.npy" in namnlista
                else ("h_centideg.npy" if "h_centideg.npy" in namnlista else None)
            )
            if vald is not None:
                with zf.open(vald, mode="r") as fh:
                    dims = _las_npy_header_form(fh)
                    if dims is not None:
                        return dims
    except (OSError, ValueError, SyntaxError, zipfile.BadZipFile):
        pass
    try:
        with np.load(npz_fil, allow_pickle=False) as arkiv:
            nyckel = "h_rad" if "h_rad" in arkiv else ("h_centideg" if "h_centideg" in arkiv else None)
            if nyckel is None:
                return None
            arr = arkiv[nyckel]
            return _giltig_3d_form(tuple(int(x) for x in arr.shape))
    except (OSError, ValueError):
        return None


def _extrahera_horisont_form(rut_json: Mapping[str, Any], npz_fil: Path) -> list[int] | None:
    """Returnerar alltid heltalslistan `[K, H, W]` (aldrig axelnamn som `['riktning', 'rad', 'kolumn']`)."""
    form_dim = _giltig_3d_form(rut_json.get("form_dimensioner"))
    if form_dim is not None:
        return form_dim
    form_val = _giltig_3d_form(rut_json.get("form"))
    if form_val is not None:
        return form_val
    return _horisont_form_fran_npz(npz_fil)


def _skriv_horisont_meta(
    *,
    horisont_rot: Path,
    k1_rot: Path,
    manifest: Mapping[str, Any],
    poster: Sequence[RutPost],
    k1_poster: Sequence[RutPost],
) -> None:
    """Skriver `horisont_meta.json` kompatibel med `dagsljus.floden_losare._hamta_forberaknad_horisont`."""
    from dagsljus.floden_losare import _k1_dsm_sha256_for_ruta
    from dagsljus.horisont import (
        HORISONT_META_FIL,
        HORISONT_PROFIL_FIL,
        KONTRAKT_HORISONT_LAGER,
    )

    k1_sha = str((manifest.get("lager") or {}).get("k1_rutnat", {}).get("sha256") or "")
    forsta_json: Mapping[str, Any] | None = None
    rutor_meta: dict[str, dict[str, Any]] = {}
    k1_post_per_id = {p.rut_id: p for p in k1_poster}

    for post in sorted(poster, key=lambda p: p.rut_id):
        rut_mapp = horisont_rot / post.rut_id
        json_fil = rut_mapp / "horisont.json"
        npz_fil = rut_mapp / HORISONT_PROFIL_FIL
        if not json_fil.is_file() or not npz_fil.is_file():
            continue
        try:
            rut_json = json.loads(json_fil.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rut_json, Mapping):
            continue
        if forsta_json is None:
            forsta_json = rut_json

        veg = bool(rut_json.get("vegetation", False))
        k1_rutor_sha_raw = rut_json.get("k1_rutor_sha256")
        k1_rutor_sha: dict[str, dict[str, str]]
        if isinstance(k1_rutor_sha_raw, Mapping) and k1_rutor_sha_raw:
            k1_rutor_sha = {
                str(rid): {str(fn): str(sh) for fn, sh in m.items()}
                for rid, m in k1_rutor_sha_raw.items()
                if isinstance(m, Mapping)
            }
        else:
            # Reservväg om äldre horisont.json saknar k1_rutor_sha256: beräkna ur de
            # lokalt materialiserade K1-rutorna inom horisontens påverkansradie.
            radie_m = float(rut_json.get("max_avstand_m", 0.0))
            cell_m = float(rut_json.get("cellstorlek_m", 1.0))
            pav_m = radie_m + math.sqrt(2.0) * cell_m
            k1_rutor_sha = {}
            for cand_id, cand_post in sorted(k1_post_per_id.items()):
                if cand_id == post.rut_id or _rut_avstand_m(post.bbox_3011, cand_post.bbox_3011) < pav_m:
                    k1_dir = k1_rot / cand_id
                    if k1_dir.is_dir():
                        k1_rutor_sha[cand_id] = _k1_dsm_sha256_for_ruta(k1_dir, vegetation=veg)

        rut_post_meta: dict[str, Any] = {
            "fil": f"{post.rut_id}/{HORISONT_PROFIL_FIL}",
            "dsm_sha256": str(rut_json.get("dsm_sha256", "")),
            "dsm0_sha256": str(rut_json.get("dsm0_sha256", "")),
            "fonster": list(rut_json.get("fonster", [])),
            "har_standardhojd": bool(rut_json.get("har_standardhojd", False)),
            "k1_rutor_sha256": k1_rutor_sha,
        }
        form_dims = _extrahera_horisont_form(rut_json, npz_fil)
        if form_dims is not None:
            rut_post_meta["form"] = form_dims
        if "x_min_m" in rut_json:
            rut_post_meta["x_min_m"] = rut_json["x_min_m"]
        if "y_max_m" in rut_json:
            rut_post_meta["y_max_m"] = rut_json["y_max_m"]
        rutor_meta[post.rut_id] = rut_post_meta

    if forsta_json is None or not rutor_meta:
        return

    forb_hor = (
        manifest.get("forberakningar", {}).get("horisont", {})
        if isinstance(manifest.get("forberakningar"), Mapping)
        else {}
    )
    k1_dem_diff_godkand = isinstance(forb_hor, Mapping) and bool(
        forb_hor.get("horisont_ateranvand_vid_dem_diff", False)
    )
    meta_payload: dict[str, Any] = {
        "kontrakt": KONTRAKT_HORISONT_LAGER,
        "k1_sha256": k1_sha,
        "azimutriktningar": int(forsta_json["azimutriktningar"]),
        "max_avstand_m": float(forsta_json["max_avstand_m"]),
        "cellstorlek_m": float(forsta_json["cellstorlek_m"]),
        "omsampling": str(forsta_json.get("omsampling", "medel")),
        "vegetation": bool(forsta_json.get("vegetation", False)),
        **({"k1_dem_diff_godkand": True} if k1_dem_diff_godkand else {}),
        "rutor": rutor_meta,
    }
    _skriv_json_atomiskt(horisont_rot / HORISONT_META_FIL, meta_payload)


def _vy_nyckel(
    kommun: str,
    k1_poster: Sequence[RutPost],
    sg_poster: Sequence[RutPost],
    hor_poster: Sequence[RutPost],
) -> str:
    payload = {
        "kommun": kommun,
        "k1": [(p.rut_id, p.k1_sha256) for p in k1_poster],
        "sankgraf_k2": [(p.rut_id, p.sankgraf_k2_sha256) for p in sg_poster],
        "horisont": [(p.rut_id, p.horisont_sha256) for p in hor_poster],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _valj_rutposter(
    index: RutIndex,
    avgransning_3011: Bbox3011,
    *,
    buffert_m: float,
    valda_lager: tuple[str, ...],
    bara_k1_for_horisont_karnrutor: bool,
    k1_grannradie_m: float | None = None,
) -> tuple[tuple[RutPost, ...], tuple[RutPost, ...], tuple[RutPost, ...]]:
    karnrutor = rutor_for_avgransning(index, avgransning_3011, buffert_m=0.0)
    alla_rutor = rutor_for_avgransning(index, avgransning_3011, buffert_m=buffert_m)
    if not alla_rutor:
        raise S3RutKallaFel("Inga rutor i rutindex.json överlappar begärd avgränsning.")

    horisont_genvag = (
        bara_k1_for_horisont_karnrutor
        and "horisont" in valda_lager
        and bool(karnrutor)
        and all(p.horisont_sha256 is not None for p in karnrutor)
    )
    if k1_grannradie_m is not None and k1_grannradie_m > 0.0 and not horisont_genvag:
        karn_bas = karnrutor if karnrutor else alla_rutor
        if "k1" in valda_lager:
            k1_map: dict[str, RutPost] = {p.rut_id: p for p in alla_rutor}
            for cand in index.rutor.values():
                if cand.rut_id in k1_map:
                    continue
                if any(_rut_avstand_m(k.bbox_3011, cand.bbox_3011) < k1_grannradie_m for k in karn_bas):
                    k1_map[cand.rut_id] = cand
            k1_poster = tuple(k1_map[rid] for rid in sorted(k1_map))
        else:
            k1_poster = ()
        sg_poster = (
            tuple(p for p in karn_bas if p.sankgraf_k2_sha256 is not None)
            if "sankgraf_k2" in valda_lager
            else ()
        )
        hor_poster = (
            tuple(p for p in karn_bas if p.horisont_sha256 is not None)
            if "horisont" in valda_lager
            else ()
        )
        return k1_poster, sg_poster, hor_poster

    bas_urval = karnrutor if horisont_genvag else alla_rutor

    k1_poster = bas_urval if "k1" in valda_lager else ()
    sg_poster = (
        tuple(p for p in bas_urval if p.sankgraf_k2_sha256 is not None)
        if "sankgraf_k2" in valda_lager
        else ()
    )
    hor_poster = (
        tuple(p for p in (karnrutor if horisont_genvag else alla_rutor) if p.horisont_sha256 is not None)
        if "horisont" in valda_lager
        else ()
    )
    return k1_poster, sg_poster, hor_poster


def sakerstall_rutor_lokalt(
    geo_rot: str | Path,
    manifest: Mapping[str, Any],
    avgransning_3011: Bbox3011,
    *,
    buffert_m: float = 0.0,
    lager: Sequence[str] = STANDARD_S3_GEO_LAGER,
    lagring: ObjektLagring | None = None,
    cache_rot: str | Path | None = None,
    max_arbetare: int = 4,
    bara_k1_for_horisont_karnrutor: bool = False,
    k1_grannradie_m: float | None = None,
    vy_rot: str | Path | None = None,
    konfig: Mapping[str, Any] | None = None,
    registrera_forberaknade: bool = False,
    synkron_stadning: bool = False,
) -> LokalRutVy:
    """Säkerställer begärda S3-rutor i lokal LRU-cache och materialiserar en symlänksfri `LokalRutVy`.

    - K38 fail-closed: nekar alltid om `manifest["oppen_for_mcp"] is not True` eller om
      kommun/rut-id har otillåtna segment.
    - Cacheträff ger 0 S3-anrop och uppdaterar LRU-tidsstämpel (`markera_cache_anvand`).
    - Saknade rutor laddas ned parallellt via `ThreadPoolExecutor(max_workers=max_arbetare)`,
      SHA-256-verifieras och committas atomiskt under per-ruta-lås.
    - När `k1_grannradie_m > 0` hämtas `sankgraf_k2` och `horisont` enbart för kärnrutorna,
      medan `k1` även hämtar alla grannrutor i `rutindex` vars Euklidiska kantavstånd till
      någon kärnruta är `< k1_grannradie_m` (0 fantom-solvinster vid K9/VSC).
    - När `bara_k1_for_horisont_karnrutor=True` och alla kärnrutor har förberäknad horisont
      hämtas enbart kärnrutorna (0 yttre buffert-rutor) för blixtsnabbt nuläge.
    - LRU-städning körs asynkront i daemon-tråd med icke-blockande try-lock (eller synkront
      när `synkron_stadning=True`) och rensar temporära `s3_vy`-hårdlänkar så ext4 frigör
      verkliga diskblock.
    """
    if isinstance(max_arbetare, bool) or not isinstance(max_arbetare, int) or max_arbetare < 1:
        raise S3RutKallaFel(f"max_arbetare måste vara ett heltal >= 1, fick {max_arbetare!r}.")
    eff_grannradie: float | None = None
    if k1_grannradie_m is not None:
        if (
            isinstance(k1_grannradie_m, bool)
            or not isinstance(k1_grannradie_m, int | float)
            or not math.isfinite(float(k1_grannradie_m))
            or float(k1_grannradie_m) < 0.0
        ):
            raise S3RutKallaFel(
                f"k1_grannradie_m måste vara ett ändligt tal >= 0, fick {k1_grannradie_m!r}."
            )
        eff_grannradie = float(k1_grannradie_m)
    if not lager:
        raise S3RutKallaFel("Minst ett lager måste anges (t.ex. 'k1').")
    valda_lager_lista: list[str] = []
    for lnamn in lager:
        if not isinstance(lnamn, str) or lnamn not in TILLATNA_S3_GEO_LAGER:
            raise S3RutKallaFel(
                f"Okänt lager {lnamn!r}; tillåtna: {', '.join(STANDARD_S3_GEO_LAGER)}."
            )
        if lnamn not in valda_lager_lista:
            valda_lager_lista.append(lnamn)
    valda_lager = tuple(valda_lager_lista)

    if not ar_s3_geografi(manifest):
        raise S3RutKallaFel("Geografimanifestet är inte en S3-geografi (lager.k1_rutnat.lagring != 's3').")

    # 1. K38 fail-closed kontroll före alla S3- eller cache-operationer.
    _kontrollera_k38_manifest(manifest)

    # 2. Läs & verifiera rutindex.json (inkl. SHA-256 och kommunvalidering).
    try:
        _, index = las_rutindex_for_manifest(geo_rot, manifest, verifiera_sha256=True)
        kommun = _validera_segment_strikt(index.kommun, "kommun")
    except K38SyncNekad as exc:
        raise K38RutKallaNekad(_K38_NEKAD_TEXT) from exc
    except S3SyncFel as exc:
        raise S3RutKallaFel(str(exc)) from exc

    # 3. Spatial filtrering (med ev. Euklidisk K1-grannradie eller horisont-genväg).
    k1_poster, sg_poster, hor_poster = _valj_rutposter(
        index,
        avgransning_3011,
        buffert_m=buffert_m,
        valda_lager=valda_lager,
        bara_k1_for_horisont_karnrutor=bara_k1_for_horisont_karnrutor,
        k1_grannradie_m=eff_grannradie,
    )
    for post in (*k1_poster, *sg_poster, *hor_poster):
        try:
            _validera_segment_strikt(post.rut_id, "rut_id")
        except K38SyncNekad as exc:
            raise K38RutKallaNekad(_K38_NEKAD_TEXT) from exc
        except S3SyncFel as exc:
            raise S3RutKallaFel(str(exc)) from exc

    # 4. Cache-konfiguration och uppdragslista.
    eff_cache_rot, max_gb, max_alder_dagar = _las_s3_cache_konfig(cache_rot=cache_rot, konfig=konfig)
    eff_cache_rot.mkdir(parents=True, exist_ok=True)
    eff_cache_abs = eff_cache_rot.resolve()
    s3_geo_rot = eff_cache_abs / "s3_geo"
    s3_geo_rot.mkdir(parents=True, exist_ok=True)

    uppdrag: list[_RutDelUppdrag] = []
    for delnamn, poster in (("k1", k1_poster), ("sankgraf_k2", sg_poster), ("horisont", hor_poster)):
        del_version = index.s3_lager_versioner.get(delnamn)
        cache_delnamn = _cache_del_mappnamn(delnamn, del_version)
        for post in poster:
            forv_sha = (
                post.k1_sha256
                if delnamn == "k1"
                else (post.sankgraf_k2_sha256 if delnamn == "sankgraf_k2" else post.horisont_sha256)
            )
            if forv_sha is None:
                continue
            uppdrag.append(
                _RutDelUppdrag(
                    kommun=kommun,
                    rut_id=post.rut_id,
                    delnamn=delnamn,
                    forvantad_del_sha256=forv_sha,
                    mal_mapp=s3_geo_rot / kommun / post.rut_id / cache_delnamn,
                    s3_version=del_version,
                )
            )

    lagring_lock = threading.Lock()
    lagring_box: list[ObjektLagring | None] = [lagring]

    def _hamta_lagring() -> ObjektLagring:
        if lagring_box[0] is not None:
            return lagring_box[0]
        with lagring_lock:
            if lagring_box[0] is None:
                try:
                    lagring_box[0] = skapa_lagring(las_lagring_konfig(konfig))
                except ObjektLagringFel as exc:
                    raise S3RutKallaFel(f"Kunde inte öppna S3/objektlagring: {exc}") from exc
            assert lagring_box[0] is not None
            return lagring_box[0]

    # 5. Parallell cachekontroll + on-demand nedladdning.
    utfall_per_etikett: dict[str, _RutDelUtfall] = {}
    if len(uppdrag) <= 1 or max_arbetare == 1:
        for u in uppdrag:
            utfall = _ladda_ner_och_committa(u, _DEL_SPECAR[u.delnamn], _hamta_lagring)
            utfall_per_etikett[utfall.etikett] = utfall
    else:
        arbetare = max(1, min(max_arbetare, len(uppdrag)))
        with ThreadPoolExecutor(max_workers=arbetare, thread_name_prefix="floden-s3geo") as pool:
            futs = {
                pool.submit(_ladda_ner_och_committa, u, _DEL_SPECAR[u.delnamn], _hamta_lagring): u
                for u in uppdrag
            }
            for fut in as_completed(futs):
                utfall = fut.result()
                utfall_per_etikett[utfall.etikett] = utfall

    hamtade = tuple(sorted(k for k, v in utfall_per_etikett.items() if not v.cache_traff))
    traffar = tuple(sorted(k for k, v in utfall_per_etikett.items() if v.cache_traff))

    # 6. Materialisera symlänksfri rutvy (hårdlänkar med kopia-reserv).
    if vy_rot is not None:
        vy_path = Path(vy_rot)
        if vy_path.is_symlink():
            raise S3RutKallaFel(f"Vy-katalogen får inte vara en symlänk: {vy_path}")
        vy_path.mkdir(parents=True, exist_ok=True)
        eff_vy_rot = vy_path.resolve()
    else:
        eff_vy_rot = eff_cache_abs / "s3_vy" / kommun / _vy_nyckel(kommun, k1_poster, sg_poster, hor_poster)
        eff_vy_rot.mkdir(parents=True, exist_ok=True)

    with _vy_las(eff_vy_rot):
        k1_rot = eff_vy_rot / "k1"
        rutor_k1 = _materialisera_del_rot(
            del_rot=k1_rot,
            s3_geo_rot=s3_geo_rot,
            kommun=kommun,
            poster=k1_poster,
            spec=_DEL_SPECAR["k1"],
            s3_version=index.s3_lager_versioner.get("k1"),
        )

        sankgraf_k2_rot: Path | None = None
        rutor_sankgraf: tuple[str, ...] = ()
        if sg_poster:
            sankgraf_k2_rot = eff_vy_rot / "sankgraf_k2"
            rutor_sankgraf = _materialisera_del_rot(
                del_rot=sankgraf_k2_rot,
                s3_geo_rot=s3_geo_rot,
                kommun=kommun,
                poster=sg_poster,
                spec=_DEL_SPECAR["sankgraf_k2"],
                s3_version=index.s3_lager_versioner.get("sankgraf_k2"),
            )
            _skriv_sankgraf_meta(
                sankgraf_rot=sankgraf_k2_rot,
                k1_rot=k1_rot,
                manifest=manifest,
                poster=sg_poster,
                utfall_per_etikett=utfall_per_etikett,
            )

        horisont_rot: Path | None = None
        rutor_horisont: tuple[str, ...] = ()
        if hor_poster:
            horisont_rot = eff_vy_rot / "horisont"
            rutor_horisont = _materialisera_del_rot(
                del_rot=horisont_rot,
                s3_geo_rot=s3_geo_rot,
                kommun=kommun,
                poster=hor_poster,
                spec=_DEL_SPECAR["horisont"],
                s3_version=index.s3_lager_versioner.get("horisont"),
            )
            _skriv_horisont_meta(
                horisont_rot=horisont_rot,
                k1_rot=k1_rot,
                manifest=manifest,
                poster=hor_poster,
                k1_poster=k1_poster,
            )

    # 7. Automatisk lokal LRU-cachestädning när ny data hämtats och cachen överstiger budget.
    if hamtade and _katalog_storlek_bytes(s3_geo_rot) > int(max_gb * BYTES_PER_GB):
        _trigga_s3_cache_stadning(
            eff_cache_abs,
            max_gb=max_gb,
            max_alder_dagar=max_alder_dagar,
            skyddad_vy_rot=eff_vy_rot,
            synkron=synkron_stadning,
        )

    # 8. Valfri registrering av förberäknade lager i live-fysikmotorerna.
    if registrera_forberaknade:
        registrera_vy_forberakningar(
            LokalRutVy(
                k1_rot=k1_rot,
                sankgraf_k2_rot=sankgraf_k2_rot,
                horisont_rot=horisont_rot,
                rutor_k1=rutor_k1,
                rutor_sankgraf=rutor_sankgraf,
                rutor_horisont=rutor_horisont,
                hamtade_fran_s3=hamtade,
                cache_traffar=traffar,
            )
        )

    return LokalRutVy(
        k1_rot=k1_rot,
        sankgraf_k2_rot=sankgraf_k2_rot,
        horisont_rot=horisont_rot,
        rutor_k1=rutor_k1,
        rutor_sankgraf=rutor_sankgraf,
        rutor_horisont=rutor_horisont,
        hamtade_fran_s3=hamtade,
        cache_traffar=traffar,
    )


def registrera_vy_forberakningar(vy: LokalRutVy) -> None:
    """Registrerar en materialiserad `LokalRutVy`s `horisont` och `sankgraf_k2` i live-K21."""
    if vy.horisont_rot is not None and vy.horisont_rot.is_dir():
        from dagsljus.floden_losare import registrera_forberaknad_horisont_mapp

        registrera_forberaknad_horisont_mapp(vy.horisont_rot)
    if vy.sankgraf_k2_rot is not None and vy.sankgraf_k2_rot.is_dir():
        from vatten.losare import registrera_forberaknad_sankgraf_mapp

        registrera_forberaknad_sankgraf_mapp(vy.sankgraf_k2_rot)


__all__ = [
    "K38RutKallaNekad",
    "LokalRutVy",
    "S3RutKallaFel",
    "STANDARD_S3_GEO_CACHE_ALDER_DAGAR",
    "STANDARD_S3_GEO_CACHE_MAX_GB",
    "STANDARD_S3_GEO_LAGER",
    "TILLATNA_S3_GEO_LAGER",
    "dagsljus_k1_grannradie_m",
    "registrera_vy_forberakningar",
    "sakerstall_rutor_lokalt",
    "stada_s3_cache",
    "vanta_pa_cache_stadning",
]
