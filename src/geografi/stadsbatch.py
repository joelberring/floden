# ruff: noqa: E501
"""Återupptagbar tvåfas stadsgeografi-byggare (`K1 v2` + `sankgraf_k2` + GPU/CPU `horisont` -> S3).

Bygger och laddar upp en sammanhängande öppen stadsgeografi (t.ex. `goteborg-centrum`, 5 × 5 km = 100 rutor)
rut-för-rut med konstant minnes- och diskfotavtryck:

- **K38 fail-closed:** Vägrar alltid kommuner som inte är verifierat öppna (`dataklass == "oppen"`,
  ej stängd/lokal baskarta) och läcker aldrig stängda kommuners namn eller sökvägar.
- **Fas 1 (`K1 v2` + inbränd NMD + Rust `sankgraf_k2`):** För varje `500 × 500 m`-ruta som saknas
  eller har ändrad SHA-256 i S3 byggs K1 v2 (med inbränd NMD `4/5/6` där kod 41 är `BERG=6` utan att röra byggnad `9`
  eller vatten `8`) och Rust `sankgraf_k2`, laddas upp till `geografi/<kommun>/<rut_id>/{k1,sankgraf_k2}/`
  med SHA-256-manifest, varefter lokal temporärmapp raderas omedelbart.
- **Fas 2 (`horisont` på GPU eller CPU):** För varje ruta vars `horisont/` saknas eller har ändrade
  grann-SHA-256 i S3 laddas enbart rutans och dess grannars K1-filer inom `±radie_m` ned till en
  temporärmapp, `berakna_horisont_for_ruta(..., enhet=enhet)` körs (CuPy GPU med engångsuppladdning
  till VRAM eller CPU-reserv), `horisont.npz` + `horisont.json` + `horisont_manifest.json` laddas upp
  till S3 och temporärmappen raderas omedelbart.
- **Fas 3 (`rutindex.json` + K46 `manifest.json`):** Skriver `rutindex.json` enligt kontraktet
  `floden-rutindex/v1` samt K46 `manifest.json` med `lagring: "s3"` (inkl. valfria öppna tilläggslager
  `nmd`, `vmi`, `skyddad_natur`, `vader_luft` och `trafik`) och laddar upp manifestpaketet till S3.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np

from dagsljus.ruta import RutaFel
from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import ObjektLagring, ObjektLagringFel
from geografi.kvalitetsgrind import MAX_TILLATEN_KARNA_NAN_ANDEL
from geografi.mappa import (
    _lankar_fran_gator_gpkg,
    _los_kommun_referens_trafik_fil,
    _sammanfatta_vmi_fil,
)
from geografi.mappa_horisont import (
    berakna_horisont_for_ruta,
    brann_in_nmd_i_ruta_markslag,
    dagsljus_paverkansradie_med_cell_m,
    hitta_dagsljus_grannrutor_euklidiskt,
)
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    MANIFEST_NAMN,
    STANDARD_GEOROT,
    STATUS_PUBLICERAD,
    GeografiFel,
    arkivera_publicerade_versioner,
    lager_mapp,
    lagra,
    skriv_manifest,
    trad_filer,
    trad_hash,
    validera_geografi_id,
    versionsmapp,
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
    S3SyncFel,
    _las_fjarr_k1_manifest,
    _validera_segment_strikt,
    horisont_s3_nyckel,
    k1_s3_nyckel,
    sankgraf_k2_s3_nyckel,
)
from kommuner.konfig import KommunKonfig, KommunKonfigFel, las_kommun
from kommuner.skapa import (
    _strangaste_licens,
    bbox_till_kommun,
    beraekna_yta,
    skriv_omrade_gpkg,
    skriv_oppenhet_toml,
)
from markmodell.rutnat import Ruta

KONTRAKT_RUTINDEX = "floden-rutindex/v1"
KONTRAKT_S3_LAGER = "floden-s3-lager/v1"
RUTINDEX_FIL = "rutindex.json"
LAGER_FILER_FIL = "lager_filer.json"
STANDARD_FAS2_MAX_CACHE_RUTOR = 64
_HORISONT_DSM_FILER: frozenset[str] = frozenset(
    {"terrang.tif", "byggnader.gpkg", "vegetation.tif"}
)
_VERSION_RE = re.compile(r"^v[1-9][0-9]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_K38_STADSBATCH_NEKAD = (
    "Nekad (K38): stadsbatch tillåter enbart verifierat öppna kommuner och öppna datakällor "
    "(dataklass == 'oppen', ej lokal/stängd baskarta)."
)

Skriv = Callable[[str], None]
K1RutByggare = Callable[[Ruta, Path], Path]


class StadsbatchFel(GeografiFel):
    """Fel vid återupptagbar tvåfas stadsgeografi-körning."""


class StadsbatchK38Nekad(StadsbatchFel):
    """K38 fail-closed-avvisning i stadsbatch: stängda kommuner får aldrig förberäknas eller laddas upp."""


@dataclass(frozen=True)
class _EnkelRutRef:
    """Lättviktsreferens kompatibel med `berakna_horisont_for_ruta`."""

    ruta_id: str
    mapp: Path
    bbox_3011: tuple[float, float, float, float]


@dataclass(frozen=True)
class StadsbatchKonfig:
    """Parametrar för återupptagbar 2-fas stadsgeografi-byggare."""

    kommun_id: str
    geografi_id: str
    omrade_namn: str | None = None
    version: str = "v1"
    geo_rot: Path = Path(STANDARD_GEOROT)
    enhet: Literal["auto", "cuda", "cpu"] = "auto"
    rutstorlek_m: float = 500.0
    upplosning_m: float | None = None
    azimutriktningar: int | None = None
    hojd_max_m: float | None = None
    h_min_grader: float | None = None
    dagsljus_cell_m: float | None = None
    omsampling: Literal["medel", "max"] = "medel"
    vegetation: bool = False
    persistens_faktor: float | None = None
    bygg_sankgraf: bool = True
    bygg_horisont: bool = True
    torrkor: bool = False
    behall_radata: bool = False
    max_rutor: int | None = None
    k1_kalla_rot: Path | None = None
    hojdmodell_urlar: tuple[str, ...] = ()
    hojdmodell_filer: tuple[Path, ...] = ()
    nmd_fil: Path | None = None
    vmi_fil: Path | None = None
    trafik_fil: Path | None = None
    trafik_fran_baskarta: bool = False
    hamta_vader_luft: bool = False
    hamta_skyddad_natur: bool = False
    luft_bakgrund_fil: Path | None = None
    vmi_lan: str | None = None
    omrade_fil: Path | None = None
    kommun_rot: Path | None = None
    tvinga_omrakning: bool = False
    max_cache_rutor: int = STANDARD_FAS2_MAX_CACHE_RUTOR
    horisont_fran_version: str | None = None
    versionerade_s3_nycklar: bool = False
    tillat_horisont_vid_dem_diff: bool = False


@dataclass(frozen=True)
class RutBatchPost:
    """Resultat och SHA-256-metadata för en enskild 500 × 500 m-ruta i stadsbatchen."""

    rut_id: str
    bbox_3011: tuple[float, float, float, float]
    k1_sha256: str
    sankgraf_k2_sha256: str | None
    horisont_sha256: str | None
    har_nan_i_karna: bool
    nan_andel_karna: float
    k1_byggd: bool
    sankgraf_byggd: bool
    horisont_byggd: bool
    nmd_andrade_celler: int = 0
    sankgraf_k2_fel: str | None = None

    @property
    def godkand_for_projekt(self) -> bool:
        """Sant när rutans kärna uppfyller per-ruta kvalitetsgrinden (`nan_andel_karna < 0.50`)."""
        return float(self.nan_andel_karna) < MAX_TILLATEN_KARNA_NAN_ANDEL

    def till_rutindex_dict(self) -> dict[str, Any]:
        """Returnerar exakt rutpost enligt kontraktet `floden-rutindex/v1`."""
        ut: dict[str, Any] = {
            "bbox_3011": [float(v) for v in self.bbox_3011],
            "k1_sha256": self.k1_sha256,
            "sankgraf_k2_sha256": self.sankgraf_k2_sha256,
            "horisont_sha256": self.horisont_sha256,
            "har_nan_i_karna": bool(self.har_nan_i_karna),
            "nan_andel_karna": round(float(self.nan_andel_karna), 6),
        }
        if self.sankgraf_k2_fel is not None:
            ut["sankgraf_k2_fel"] = self.sankgraf_k2_fel
        return ut


@dataclass(frozen=True)
class StadsbatchResultat:
    """Samlad rapport för `kor_stadsbatch`."""

    ref: str
    kommun: str
    geografi_id: str
    version: str
    s3_prefix: str
    torrkor: bool
    berakningsplats: str
    antal_rutor: int
    k1_byggda: int
    k1_hoppade: int
    sankgraf_byggda: int
    sankgraf_hoppade: int
    horisont_byggda: int
    horisont_hoppade: int
    rutindex_fil: Path | None
    rutindex_sha256: str | None
    manifest_fil: Path | None
    manifest_sha256: str | None
    rutor: tuple[RutBatchPost, ...]
    varningar: tuple[str, ...]
    sankgraf_felade: int = 0
    sankgraf_fel: tuple[tuple[str, str], ...] = ()

    def till_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "kommun": self.kommun,
            "geografi_id": self.geografi_id,
            "version": self.version,
            "s3_prefix": self.s3_prefix,
            "torrkor": self.torrkor,
            "berakningsplats": self.berakningsplats,
            "antal_rutor": self.antal_rutor,
            "k1_byggda": self.k1_byggda,
            "k1_hoppade": self.k1_hoppade,
            "sankgraf_byggda": self.sankgraf_byggda,
            "sankgraf_hoppade": self.sankgraf_hoppade,
            "sankgraf_felade": self.sankgraf_felade,
            "sankgraf_fel": dict(self.sankgraf_fel),
            "horisont_byggda": self.horisont_byggda,
            "horisont_hoppade": self.horisont_hoppade,
            "rutindex_fil": str(self.rutindex_fil) if self.rutindex_fil is not None else None,
            "rutindex_sha256": self.rutindex_sha256,
            "manifest_fil": str(self.manifest_fil) if self.manifest_fil is not None else None,
            "manifest_sha256": self.manifest_sha256,
            "varningar": list(self.varningar),
            "rutor": {r.rut_id: r.till_rutindex_dict() for r in self.rutor},
        }


def validera_oppen_kommun(kommun: KommunKonfig) -> str:
    """K38 fail-closed-kontroll: tillåter enbart verifierat öppna kommuner (`dataklass == 'oppen'`).

    Läcker aldrig stängda kommuners namn, id eller sökvägar i felmeddelandet.
    """
    from geografi.planera import bedom_kommun_dataklass

    try:
        ren_id = _validera_segment_strikt(kommun.id, "kommun")
    except S3SyncFel as exc:
        raise StadsbatchK38Nekad(_K38_STADSBATCH_NEKAD) from exc

    dataklass, stangd_baskarta, _, _ = bedom_kommun_dataklass(kommun)
    if dataklass != "oppen" or stangd_baskarta or kommun.byggnader.kalla == "lokal_fil":
        raise StadsbatchK38Nekad(_K38_STADSBATCH_NEKAD)
    return ren_id


def generera_stadsrutor(
    karna_3011: tuple[float, float, float, float],
    *,
    rutstorlek_m: float = 500.0,
    upplosning_m: float = 1.0,
    omrade_polygon: Any | None = None,
) -> list[Ruta]:
    """Genererar sorterade, 500 m-snäppta `Ruta`-objekt i EPSG:3011 som täcker området."""
    from shapely.geometry import box

    from lantmateriet.omrade import rutor_for_omrade

    if rutstorlek_m <= 0.0 or not math.isfinite(rutstorlek_m):
        raise StadsbatchFel(f"rutstorlek_m måste vara > 0, fick {rutstorlek_m}.")
    if upplosning_m <= 0.0 or not math.isfinite(upplosning_m):
        raise StadsbatchFel(f"upplosning_m måste vara > 0, fick {upplosning_m}.")

    poly = omrade_polygon if omrade_polygon is not None else box(*karna_3011)
    koordinater = rutor_for_omrade(poly, rutstorlek_m)
    rutor = [Ruta(float(e), float(n), float(rutstorlek_m), 0.0, float(upplosning_m)) for e, n in koordinater]
    rutor.sort(key=lambda r: r.namn)
    return rutor


def _trad_hash_fran_filer(filer: Sequence[Mapping[str, Any]]) -> str:
    """Beräknar identisk trädhash som `geografi.modell.trad_hash` över manifestets sorterade fillista."""
    poster = sorted(
        ((str(p["fil"]), str(p["sha256"]).strip().lower()) for p in filer),
        key=lambda x: x[0],
    )
    return trad_hash(poster)


def _dsm_hash_fran_filer(filer: Sequence[Mapping[str, Any]]) -> str:
    """Trädhash över horisontpåverkande DSM-filer (`terrang.tif`, `byggnader.gpkg`, `vegetation.tif`)."""
    return _trad_hash_fran_filer(
        [p for p in filer if str(p.get("fil", "")) in _HORISONT_DSM_FILER]
    )


def _samla_tillatna_filer(
    rut_mapp: Path,
    tillatna: frozenset[str],
    *,
    rut_id: str,
) -> list[tuple[str, Path, str, int]]:
    poster: list[tuple[str, Path, str, int]] = []
    rot_abs = rut_mapp.resolve()
    for filnamn in sorted(tillatna):
        p = rut_mapp / filnamn
        if p.is_symlink():
            raise StadsbatchFel(f"Säkerhetsfel: symlänk i ruta {rut_id}/{filnamn}.")
        if p.is_file():
            if not p.resolve().is_relative_to(rot_abs):
                raise StadsbatchFel(f"Säkerhetsfel: fil pekar utanför ruta {rut_id}/{filnamn}.")
            poster.append((filnamn, p, sha256_fil(p).lower(), int(p.stat().st_size)))
    return poster


def _mat_nan_i_ruta(rut_mapp: Path) -> tuple[bool, float]:
    """Mäter andel icke-ändliga celler i rutans `terrang.tif` (eller `mark.tif` som reserv)."""
    from testsvit.k1_io import las_geotiff

    for namn in ("terrang.tif", "mark.tif"):
        fil = rut_mapp / namn
        if fil.is_file():
            z, _ = las_geotiff(fil)
            arr = np.asarray(z, dtype=np.float32)
            if arr.size == 0:
                return True, 1.0
            n_nan = int(np.count_nonzero(~np.isfinite(arr)))
            andel = float(n_nan) / float(arr.size)
            return n_nan > 0, round(andel, 6)
    return True, 1.0


def _alla_manifestfiler_finns(
    objektlagring: ObjektLagring,
    kommun_id: str,
    rut_id: str,
    sha_per_fil: Mapping[str, str],
    nyckel_fn: Callable[..., str],
    *,
    version: str | None = None,
) -> bool:
    if not sha_per_fil:
        return False
    return all(
        objektlagring.finns(nyckel_fn(kommun_id, rut_id, fil, version=version))
        for fil in sha_per_fil
    )


def _ladda_upp_json(
    objektlagring: ObjektLagring,
    nyckel: str,
    payload: Mapping[str, Any],
    *,
    filnamn: str,
) -> str:
    with tempfile.TemporaryDirectory(prefix="floden_sb_json_") as tmp_dir:
        lokal = Path(tmp_dir) / filnamn
        lokal.write_text(
            json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        sha = sha256_fil(lokal)
        objektlagring.ladda_upp_fil(lokal, nyckel, sha256=sha)
        return sha


def _ladda_ner_k1_ruta_fran_s3(
    objektlagring: ObjektLagring,
    kommun_id: str,
    rut_id: str,
    mal_mapp: Path,
    *,
    fil_filter: frozenset[str] | None = None,
    version: str | None = None,
) -> Path:
    """Laddar ner en K1-rutas filer från S3 med SHA-256-verifiering mot `k1_manifest.json`."""
    manifest_nyckel = k1_s3_nyckel(kommun_id, rut_id, K1_MANIFEST_FIL, version=version)
    fjarr, sha_per_fil = _las_fjarr_k1_manifest(objektlagring, manifest_nyckel)
    if fjarr is None or not sha_per_fil:
        raise StadsbatchFel(f"K1-manifest saknas i objektlagringen för {kommun_id}/{rut_id}.")
    mal_mapp.mkdir(parents=True, exist_ok=True)
    for filnamn, forvantad_sha in sorted(sha_per_fil.items()):
        if filnamn not in K1_TILLATNA_FILER:
            continue
        if fil_filter is not None and filnamn not in fil_filter:
            continue
        nyckel = k1_s3_nyckel(kommun_id, rut_id, filnamn, version=version)
        mal_fil = mal_mapp / filnamn
        objektlagring.ladda_ner_fil(nyckel, mal_fil)
        faktisk_sha = sha256_fil(mal_fil).lower()
        if faktisk_sha != forvantad_sha.lower():
            raise StadsbatchFel(
                f"SHA-256-avvikelse vid nedladdning av {nyckel}: "
                f"förväntade {forvantad_sha[:12]}, fick {faktisk_sha[:12]}."
            )
    return mal_mapp


def _skriv_json_atomiskt(fil: Path, payload: Mapping[str, Any]) -> str:
    fil.parent.mkdir(parents=True, exist_ok=True)
    tmp = fil.parent / f".{fil.name}.tmp"
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, fil)
    return sha256_fil(fil)


class _Fas2LruRutCache:
    """Storleksbegränsad lokal LRU-rutcache för Fas 2 så varje K1-ruta laddas ned högst 1 gång."""

    def __init__(
        self,
        cache_rot: Path,
        *,
        objektlagring: ObjektLagring,
        kommun_id: str,
        fil_filter: frozenset[str],
        max_rutor: int = STANDARD_FAS2_MAX_CACHE_RUTOR,
        k1_version: str | None = None,
    ) -> None:
        self._rot = cache_rot
        self._rot.mkdir(parents=True, exist_ok=True)
        self._objektlagring = objektlagring
        self._kommun_id = kommun_id
        self._fil_filter = fil_filter
        self._k1_version = k1_version
        self._max_rutor = max(1, int(max_rutor))
        self._poster: OrderedDict[str, tuple[Path, str]] = OrderedDict()
        self.s3_hamtningar = 0
        self.cache_traffar = 0

    def hamta(
        self,
        rut_id: str,
        k1_sha256: str,
        *,
        skyddade: frozenset[str] = frozenset(),
    ) -> Path:
        bef = self._poster.get(rut_id)
        if bef is not None and bef[1] == k1_sha256 and bef[0].is_dir():
            self._poster.move_to_end(rut_id)
            self.cache_traffar += 1
            return bef[0]

        mal = self._rot / rut_id
        tmp = self._rot / f".tmp_{rut_id}"
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        try:
            _ladda_ner_k1_ruta_fran_s3(
                self._objektlagring,
                self._kommun_id,
                rut_id,
                tmp,
                fil_filter=self._fil_filter,
                version=self._k1_version,
            )
            if mal.exists():
                shutil.rmtree(mal, ignore_errors=True)
            os.replace(tmp, mal)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

        self._poster[rut_id] = (mal, k1_sha256)
        self._poster.move_to_end(rut_id)
        self.s3_hamtningar += 1
        self._rensa(skyddade=skyddade | {rut_id})
        return mal

    def trimma(self) -> None:
        """Trimmar cachen till `max_rutor` efter att aktiv rutberäkning är klar."""
        self._rensa(skyddade=frozenset())

    def _rensa(self, *, skyddade: frozenset[str]) -> None:
        if len(self._poster) <= self._max_rutor:
            return
        for cand_id in list(self._poster.keys()):
            if len(self._poster) <= self._max_rutor:
                break
            if cand_id in skyddade:
                continue
            gammal_mapp, _ = self._poster.pop(cand_id)
            shutil.rmtree(gammal_mapp, ignore_errors=True)


def _ladda_upp_extra_lager_till_s3(
    objektlagring: ObjektLagring,
    *,
    kommun_id: str,
    geo_rot: Path,
    lager_namn: str,
    lager_post: Mapping[str, Any],
) -> int:
    """Laddar upp ett innehållsadresserat extra `_lager/<sha>/` + `lager_filer.json` (`floden-s3-lager/v1`)."""
    sha_raw = lager_post.get("sha256")
    if not isinstance(sha_raw, str):
        raise StadsbatchFel(f"Extra lagret '{lager_namn}' saknar giltig sha256 i manifestet.")
    sha = sha_raw.strip().lower()
    if not _SHA256_RE.match(sha):
        raise StadsbatchFel(f"Extra lagret '{lager_namn}' har ogiltig sha256: {sha_raw!r}.")

    mapp = lager_mapp(geo_rot, sha)
    mapp_abs = mapp.resolve()
    beraknad_sha = trad_hash(trad_filer(mapp)).lower()
    if beraknad_sha != sha:
        raise StadsbatchFel(
            f"Extra lagret '{lager_namn}' ({sha[:12]}) stämmer inte med trädhashen på disk ({beraknad_sha[:12]})."
        )

    filer_poster: list[tuple[str, Path, str, int]] = []
    for f in sorted(mapp.rglob("*")):
        rel = f.relative_to(mapp)
        if any(d.startswith(".") for d in rel.parts):
            continue
        if f.is_symlink():
            raise StadsbatchFel(f"Säkerhetsfel: symlänk i extra lagret '{lager_namn}'/{rel.as_posix()}.")
        if not f.is_file():
            continue
        if not f.resolve().is_relative_to(mapp_abs):
            raise StadsbatchFel(f"Säkerhetsfel: fil pekar utanför lagermappen i '{lager_namn}'.")
        rel_posix = rel.as_posix()
        filer_poster.append((rel_posix, f, sha256_fil(f).lower(), int(f.stat().st_size)))

    if not filer_poster:
        raise StadsbatchFel(f"Extra lagret '{lager_namn}' ({sha[:12]}) innehåller inga filer att ladda upp.")

    manifest_nyckel = f"geografi/{kommun_id}/lager/{sha}/{LAGER_FILER_FIL}"
    fjarr_sha_map: dict[str, str] = {}
    if objektlagring.finns(manifest_nyckel):
        with tempfile.TemporaryDirectory(prefix="floden_sb_lman_") as tmp_dir:
            lokal_man = Path(tmp_dir) / LAGER_FILER_FIL
            try:
                objektlagring.ladda_ner_fil(manifest_nyckel, lokal_man)
                fjarr_data = json.loads(lokal_man.read_text(encoding="utf-8"))
                if (
                    isinstance(fjarr_data, Mapping)
                    and fjarr_data.get("kontrakt") == KONTRAKT_S3_LAGER
                    and isinstance(fjarr_data.get("filer"), list)
                ):
                    for post in fjarr_data["filer"]:
                        if (
                            isinstance(post, Mapping)
                            and isinstance(post.get("rel_sokvag"), str)
                            and isinstance(post.get("sha256"), str)
                        ):
                            fjarr_sha_map[post["rel_sokvag"]] = post["sha256"].strip().lower()
            except (ObjektLagringFel, OSError, ValueError):
                fjarr_sha_map = {}

    uppladdade = 0
    for rel_posix, lokal_fil, fil_sha, _ in filer_poster:
        nyckel = f"geografi/{kommun_id}/lager/{sha}/{rel_posix}"
        if fjarr_sha_map.get(rel_posix) == fil_sha and objektlagring.finns(nyckel):
            continue
        objektlagring.ladda_upp_fil(lokal_fil, nyckel, sha256=fil_sha)
        uppladdade += 1

    lager_manifest: dict[str, Any] = {
        "kontrakt": KONTRAKT_S3_LAGER,
        "sha256": sha,
        "lager_namn": lager_namn,
        "filer": [
            {
                "rel_sokvag": rel_posix,
                "sha256": fil_sha,
                "storlek_bytes": storlek_bytes,
            }
            for rel_posix, _, fil_sha, storlek_bytes in filer_poster
        ],
    }
    _ladda_upp_json(objektlagring, manifest_nyckel, lager_manifest, filnamn=LAGER_FILER_FIL)
    return uppladdade


def _los_auto_nmd_fil(
    kommun: KommunKonfig,
    konfig: StadsbatchKonfig,
    *,
    cache: Path,
    filhamtare: Any,
    hamta_bytes: Any,
    skriv: Skriv,
    varningar: list[str],
    tillat_natverk: bool,
) -> Path | None:
    """Löser effektiv NMD-fil (explicit `--nmd-fil` eller kommunens `[filpaket.nmd]`) även vid återupptagen Fas 1."""
    if konfig.nmd_fil is not None:
        return Path(konfig.nmd_fil)
    fk = kommun.filpaket
    if fk is None or fk.nmd is None or not tillat_natverk:
        return None
    nmd_urlar = fk.nmd.urlar
    mock_saknar_nmd = (
        filhamtare is not None
        and hasattr(filhamtare, "filer")
        and isinstance(filhamtare.filer, Mapping)
        and bool(nmd_urlar)
        and nmd_urlar[0] not in filhamtare.filer
    )
    if mock_saknar_nmd:
        return None
    from kommuner.filkallor import hamta_nmd
    from kommuner.wfs import KommunKallaFel

    try:
        nmd_fil, _ = hamta_nmd(
            kommun, cache, hamtare=filhamtare, hamta_bytes=hamta_bytes, skriv=skriv
        )
        return nmd_fil
    except (KommunKallaFel, OSError, KeyError) as exc:
        varn = f"NMD (CC0) kunde inte hämtas ({exc}); fortsätter utan NMD."
        if varn not in varningar:
            varningar.append(varn)
        return None


def _los_gator_gpkg_fil(
    kommun: KommunKonfig,
    *,
    extent_3011: tuple[float, float, float, float],
    rutstorlek_m: float,
    cache: Path,
    ut_fil: Path,
    filhamtare: Any,
    hamta_bytes: Any,
    skriv: Skriv,
    varningar: list[str],
) -> Path | None:
    """Bygger `gator.gpkg` ur baskartan utan att läsa höjdmodellen (t.ex. vid 100 % återupptagen Fas 1)."""
    fk = kommun.filpaket
    if fk is None or fk.baskarta is None or fk.baskarta.vektorbakgrund is None or not fk.baskarta.vektorbakgrund.gator:
        return None
    baskarta_urlar = fk.baskarta.urlar
    mock_saknar_baskarta = (
        filhamtare is not None
        and hasattr(filhamtare, "filer")
        and isinstance(filhamtare.filer, Mapping)
        and bool(baskarta_urlar)
        and baskarta_urlar[0] not in filhamtare.filer
    )
    if mock_saknar_baskarta:
        return None
    from kommuner.baskarta import gator_till_gpkg
    from kommuner.filkallor import hamta_baskarta
    from kommuner.wfs import KommunKallaFel

    marg = 5.0
    hojd_extent = (
        math.floor(extent_3011[0] / rutstorlek_m) * rutstorlek_m - marg,
        math.floor(extent_3011[1] / rutstorlek_m) * rutstorlek_m - marg,
        math.ceil(extent_3011[2] / rutstorlek_m) * rutstorlek_m + marg,
        math.ceil(extent_3011[3] / rutstorlek_m) * rutstorlek_m + marg,
    )
    wfs_bbox = bbox_till_kommun(kommun.publicering_epsg, hojd_extent)
    try:
        bpaket = hamta_baskarta(
            kommun, cache, hamtare=filhamtare, hamta_bytes=hamta_bytes, skriv=skriv
        )
        gfil, n_gator, v_gat = gator_till_gpkg(
            [q.fil for q in bpaket],
            regler=fk.baskarta.vektorbakgrund.gator,
            bbox_publicering=wfs_bbox,
            epsg_publicering=fk.baskarta.epsg,
            ut=ut_fil,
        )
        varningar.extend(x for x in v_gat if x not in varningar)
        return gfil if (n_gator > 0 and gfil.is_file()) else None
    except (KommunKallaFel, OSError, KeyError, Exception) as exc:  # noqa: BLE001
        varn = f"Gator ur baskartan kunde inte läsas ({exc})."
        if varn not in varningar:
            varningar.append(varn)
        return None


def _las_ruta_z_for_vatten(hojdmodell: Any, ruta: Ruta) -> np.ndarray[Any, Any]:
    if hasattr(hojdmodell, "grund_z_med_diagnos"):
        z_ra, _, _ = hojdmodell.grund_z_med_diagnos(ruta)
        return np.asarray(z_ra, dtype=np.float32)
    z_ra, _ = hojdmodell.grund_z(ruta)
    return np.asarray(z_ra, dtype=np.float32)


def _forberakna_vattenytor_klustrade(
    rutor: Sequence[Ruta],
    *,
    hojdmodell: Any,
    strandlinjer: Sequence[Any],
    barriarlinjer: Sequence[Any],
    vatten_marginal_m: float,
    vatten_max_avstand_m: float,
    nmd_fil: Path | None,
    vatten_cache_mapp: Path,
    skriv: Skriv,
    bro_span: Sequence[Any] = (),
    huvudvattendrag_linjer: Sequence[Any] = (),
    recipient_min_yta_m2: float = 2_500.0,
    huvudvattendrag_avstand_m: float | None = None,
    ytter_bbox_3011: tuple[float, float, float, float] | None = None,
    kaj_koppling_linjer: Sequence[Any] = (),
) -> dict[str, Path | None]:
    """Klustrar anslutna vattenrutor i ett lättviktigt strömningssvep och beräknar globala vattenytor per kluster.

    Ger exakt samma hydrologiska kontinuitet över rutgränser (inkl. öppna vattenrutor utan egen
    strandlinje som gränsar till en strandruta) som `k1_filpaket.bygg_omrade_filpaket`, utan att
    hålla hela stadens torra höjdraster i RAM samtidigt.
    """
    from scipy.spatial import cKDTree

    from kommuner.k1_filpaket import nmd_raster_for_ruta
    from kommuner.vattenytor import (
        _applicera_bro_kontinuitet,
        _berakna_rut_kandidat,
        _punkter,
        vattenytor_for_rutor,
    )

    resultat: dict[str, Path | None] = {r.namn: None for r in rutor}
    if not rutor or not strandlinjer:
        return resultat

    px = float(rutor[0].upplosning_m)
    punkter = _punkter(strandlinjer, 0.5 * px)
    if len(punkter) == 0:
        return resultat
    punkter = punkter[np.all(np.isfinite(punkter), axis=1)]
    if len(punkter) == 0:
        return resultat

    ue0 = min(r.yttre_bbox[0] for r in rutor)
    un0 = min(r.yttre_bbox[1] for r in rutor)
    ue1 = max(r.yttre_bbox[2] for r in rutor)
    un1 = max(r.yttre_bbox[3] for r in rutor)
    marg = max(float(vatten_max_avstand_m), 5.0 * px) + 50.0
    punkter = punkter[
        (punkter[:, 0] > ue0 - marg)
        & (punkter[:, 0] < ue1 + marg)
        & (punkter[:, 1] > un0 - marg)
        & (punkter[:, 1] < un1 + marg)
    ]
    if len(punkter) == 0:
        return resultat

    trad = cKDTree(punkter[:, :2])
    har_nmd = nmd_fil is not None and nmd_fil.is_file()

    # Pass 1 (1 ruta i RAM åt gången): spara bara 4 enpixlars kantvektorer per kandidatruta.
    kandidat_rutor: list[Ruta] = []
    kanter: list[tuple[np.ndarray[Any, Any], np.ndarray[Any, Any], np.ndarray[Any, Any], np.ndarray[Any, Any]]] = []
    har_strand_lista: list[bool] = []

    for ruta in rutor:
        try:
            z_ra = _las_ruta_z_for_vatten(hojdmodell, ruta)
        except Exception:  # noqa: BLE001
            continue
        nmd_arr = nmd_raster_for_ruta(nmd_fil, ruta) if (har_nmd and nmd_fil is not None) else None
        rk = _berakna_rut_kandidat(
            ruta,
            z_ra,
            trad,
            punkter,
            marginal_m=float(vatten_marginal_m),
            barriar_linjer=barriarlinjer,
            nmd_arr=nmd_arr,
            bro_span=bro_span,
        )
        if bro_span and np.any(rk.kandidat):
            _applicera_bro_kontinuitet([(ruta, z_ra, rk)], bro_span)
        kandidat = rk.kandidat
        if not np.any(kandidat):
            continue
        kandidat_rutor.append(ruta)
        kanter.append(
            (
                kandidat[0, :].copy(),
                kandidat[-1, :].copy(),
                kandidat[:, 0].copy(),
                kandidat[:, -1].copy(),
            )
        )
        har_strand_lista.append(
            bool(np.any(kandidat & (rk.avst <= float(vatten_max_avstand_m))))
        )

    if not kandidat_rutor or not any(har_strand_lista):
        return resultat

    n_kand = len(kandidat_rutor)
    parent = list(range(n_kand))

    def _hitta(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _foga(a: int, b: int) -> None:
        ra, rb = _hitta(a), _hitta(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    tol = 1e-6 * max(1.0, px)
    for ia in range(n_kand):
        ea0, na0, ea1, na1 = kandidat_rutor[ia].yttre_bbox
        ka_n, ka_s, ka_v, ka_o = kanter[ia]
        for ib in range(ia + 1, n_kand):
            eb0, nb0, eb1, nb1 = kandidat_rutor[ib].yttre_bbox
            gem_e0, gem_e1 = max(ea0, eb0), min(ea1, eb1)
            gem_n0, gem_n1 = max(na0, nb0), min(na1, nb1)
            if gem_e1 > gem_e0 + tol and gem_n1 > gem_n0 + tol:
                _foga(ia, ib)
            elif gem_n1 > gem_n0 + tol and (abs(ea1 - eb0) <= tol or abs(eb1 - ea0) <= tol):
                ra0 = max(0, round((na1 - gem_n1) / px))
                ra1 = min(ka_o.size, round((na1 - gem_n0) / px))
                rb0 = max(0, round((nb1 - gem_n1) / px))
                rb1 = min(kanter[ib][2].size, round((nb1 - gem_n0) / px))
                if (ra1 - ra0) == (rb1 - rb0) > 0:
                    if abs(ea1 - eb0) <= tol:
                        if bool(np.any(ka_o[ra0:ra1] & kanter[ib][2][rb0:rb1])):
                            _foga(ia, ib)
                    elif bool(np.any(ka_v[ra0:ra1] & kanter[ib][3][rb0:rb1])):
                        _foga(ia, ib)
            elif gem_e1 > gem_e0 + tol and (abs(na1 - nb0) <= tol or abs(nb1 - na0) <= tol):
                ka0 = max(0, round((gem_e0 - ea0) / px))
                ka1 = min(ka_n.size, round((gem_e1 - ea0) / px))
                kb0 = max(0, round((gem_e0 - eb0) / px))
                kb1 = min(kanter[ib][0].size, round((gem_e1 - eb0) / px))
                if (ka1 - ka0) == (kb1 - kb0) > 0:
                    if abs(na1 - nb0) <= tol:
                        if bool(np.any(ka_n[ka0:ka1] & kanter[ib][1][kb0:kb1])):
                            _foga(ia, ib)
                    elif bool(np.any(ka_s[ka0:ka1] & kanter[ib][0][kb0:kb1])):
                        _foga(ia, ib)

    for sp in bro_span:
        pts = list(sp.linje) + list(sp.fotavtryck_xy)
        if not pts:
            continue
        pad_b = max(8.0, 0.5 * float(sp.bredd_m) + 5.0)
        be0 = min(p[0] for p in pts) - pad_b
        bn0 = min(p[1] for p in pts) - pad_b
        be1 = max(p[0] for p in pts) + pad_b
        bn1 = max(p[1] for p in pts) + pad_b
        bro_rutor = [
            ir
            for ir, r_k in enumerate(kandidat_rutor)
            if not (
                r_k.yttre_bbox[2] < be0
                or r_k.yttre_bbox[0] > be1
                or r_k.yttre_bbox[3] < bn0
                or r_k.yttre_bbox[1] > bn1
            )
        ]
        for j in range(1, len(bro_rutor)):
            _foga(bro_rutor[0], bro_rutor[j])

    kluster_map: dict[int, list[int]] = {}
    for i in range(n_kand):
        kluster_map.setdefault(_hitta(i), []).append(i)

    vatten_cache_mapp.mkdir(parents=True, exist_ok=True)
    aktiva_kluster = 0
    vatten_rutor_antal = 0
    for medlemmar in kluster_map.values():
        if not any(har_strand_lista[i] for i in medlemmar):
            continue
        aktiva_kluster += 1
        kluster_rutor = [kandidat_rutor[i] for i in medlemmar]
        laddade = [(r, _las_ruta_z_for_vatten(hojdmodell, r)) for r in kluster_rutor]
        nmd_lista = (
            [nmd_raster_for_ruta(nmd_fil, r) for r in kluster_rutor]
            if (har_nmd and nmd_fil is not None)
            else None
        )
        rec_lista: list[np.ndarray[Any, Any]] = []
        vatten_lista = vattenytor_for_rutor(
            laddade,
            strandlinjer,
            marginal_m=float(vatten_marginal_m),
            max_avstand_m=float(vatten_max_avstand_m),
            barriar_linjer=barriarlinjer,
            nmd_per_ruta=nmd_lista,
            bro_span=bro_span,
            recipient_min_yta_m2=recipient_min_yta_m2,
            huvudvattendrag_linjer=huvudvattendrag_linjer,
            huvudvattendrag_avstand_m=huvudvattendrag_avstand_m,
            ytter_bbox_3011=ytter_bbox_3011,
            recipient_ut=rec_lista,
            kaj_koppling_linjer=kaj_koppling_linjer,
        )
        for r, (vmask, vniva), rmask in zip(kluster_rutor, vatten_lista, rec_lista, strict=True):
            if vmask.any() or rmask.any():
                cache_fil = vatten_cache_mapp / f"{r.namn}.npz"
                np.savez_compressed(cache_fil, vmask=vmask, vniva=vniva, rec=rmask)
                resultat[r.namn] = cache_fil
                vatten_rutor_antal += 1
        del laddade, nmd_lista, vatten_lista, rec_lista

    if vatten_rutor_antal > 0:
        skriv(
            f"Stadsbatch: förberäknade skarvlösa vattenytor för {vatten_rutor_antal} rutor "
            f"i {aktiva_kluster} anslutna vattenkluster."
        )
    return resultat


def _bygg_k1_kallkontext(
    kommun: KommunKonfig,
    konfig: StadsbatchKonfig,
    *,
    rutor: Sequence[Ruta],
    extent: tuple[float, float, float, float],
    cache: Path,
    bygge: Path,
    nmd_fil: Path | None,
    filhamtare: Any,
    hamta_bytes: Any,
    skriv: Skriv,
    varningar: list[str],
) -> dict[str, Any]:
    """Laddar kommunens öppna höjdmodell, baskarta (byggnader/brytlinjer/träd/vatten) och NMD en gång."""
    from kommuner.baskarta import (
        brytlinjer_till_gpkg,
        gator_till_gpkg,
        tak_till_gpkg,
        trad_fran_baskarta,
    )
    from kommuner.filkallor import hamta_baskarta, hamta_hojdmodell
    from kommuner.vattenytor import (
        STANDARD_RECIPIENT_MIN_YTA_M2,
        las_barriarlinjer,
        las_broar_och_kaj,
        las_strandlinjer,
        skapa_bro_oppningar,
    )
    from kommuner.wfs import KommunKallaFel
    from lantmateriet.omrade import las_omrade
    from markmodell.byggnadskallor import las_byggnadskalla

    fk = kommun.filpaket
    if kommun.hojd.kalla != "filpaket" or fk is None:
        raise StadsbatchFel(
            "Automatiskt K1-bygge i stadsbatch kräver en kommun med [hojd] kalla='filpaket' "
            "(eller ange k1_kalla_rot / k1_rutbyggare)."
        )

    rutsteg = float(konfig.rutstorlek_m)
    marg = 5.0
    hojd_extent = (
        math.floor(extent[0] / rutsteg) * rutsteg - marg,
        math.floor(extent[1] / rutsteg) * rutsteg - marg,
        math.ceil(extent[2] / rutsteg) * rutsteg + marg,
        math.ceil(extent[3] / rutsteg) * rutsteg + marg,
    )
    try:
        hoj, hpaket = hamta_hojdmodell(
            kommun,
            cache,
            hojd_extent,
            extra_urlar=konfig.hojdmodell_urlar,
            extra_filer=konfig.hojdmodell_filer,
            hamtare=filhamtare,
            hamta_bytes=hamta_bytes,
            skriv=skriv,
        )
    except KommunKallaFel:
        hoj, hpaket = hamta_hojdmodell(
            kommun,
            cache,
            extent,
            extra_urlar=konfig.hojdmodell_urlar,
            extra_filer=konfig.hojdmodell_filer,
            hamtare=filhamtare,
            hamta_bytes=hamta_bytes,
            skriv=skriv,
        )

    wfs_bbox = bbox_till_kommun(kommun.publicering_epsg, hojd_extent)
    omr = las_omrade(
        skriv_omrade_gpkg(hojd_extent, bygge / "omrade.gpkg"),
        max_km2=max(100.0, (hojd_extent[2] - hojd_extent[0]) * (hojd_extent[3] - hojd_extent[1]) / 1e6 + 5.0),
    )

    kandidater: list[Any] = []
    bygg_sha: str | None = None
    bpaket: list[Any] = []
    brytlinjer: list[Any] = []
    strandlinjer: list[Any] = []
    barriarlinjer: list[Any] = []
    bro_span: list[Any] = []
    huvudvattendrag_linjer: list[Any] = []
    kaj_koppling_linjer: list[Any] = []
    recipient_min_yta_m2 = STANDARD_RECIPIENT_MIN_YTA_M2
    huvudvattendrag_avstand_m: float | None = None
    trad_punkter: list[tuple[float, float, str]] = []
    trad_kronradie_m = 3.5
    trad_hojd_m = 8.0
    gator_fil: Path | None = None

    if fk.baskarta is not None:
        bpaket = hamta_baskarta(
            kommun, cache, hamtare=filhamtare, hamta_bytes=hamta_bytes, skriv=skriv
        )
        bygg_fil, antal_bygg, v_bygg = tak_till_gpkg(
            [q.fil for q in bpaket],
            bbox_publicering=wfs_bbox,
            epsg_publicering=fk.baskarta.epsg,
            lager_monster=fk.baskarta.lager_monster,
            ut=bygge / "byggnader.gpkg",
            objekt_falt=fk.baskarta.objekt_falt,
            objekt_monster=fk.baskarta.objekt_monster,
        )
        varningar.extend(x for x in v_bygg if x not in varningar)
        bk = las_byggnadskalla(bygg_fil)
        kandidater = list(bk.kandidater)
        bygg_sha = bk.sha256
        varningar.extend(x for x in bk.varningar if x not in varningar)
        skriv(f"Stadsbatch: {antal_bygg} byggnadstakkonturer inlästa en gång.")

        if fk.baskarta.brytlinjer:
            try:
                _, bryt_lista, v_bryt = brytlinjer_till_gpkg(
                    [q.fil for q in bpaket],
                    regler=fk.baskarta.brytlinjer,
                    bbox_publicering=wfs_bbox,
                    epsg_publicering=fk.baskarta.epsg,
                    ut=bygge / "brytlinjer.gpkg",
                )
                brytlinjer = list(bryt_lista)
                varningar.extend(x for x in v_bryt if x not in varningar)
            except Exception as exc:  # noqa: BLE001
                varningar.append(f"Brytlinjer ur baskartan kunde inte läsas ({exc}); fortsätter utan.")

        vk = fk.baskarta.vatten
        if vk is not None:
            v_bbox: tuple[float, float, float, float] = (
                wfs_bbox[0] - 50.0,
                wfs_bbox[1] - 50.0,
                wfs_bbox[2] + 50.0,
                wfs_bbox[3] + 50.0,
            )
            try:
                strandlinjer, v_str = las_strandlinjer(
                    [q.fil for q in bpaket],
                    vk,
                    bbox_publicering=v_bbox,
                    epsg_publicering=fk.baskarta.epsg,
                )
                varningar.extend(x for x in v_str if x not in varningar)
                if vk.barriar_monster:
                    barriarlinjer = las_barriarlinjer(
                        [q.fil for q in bpaket],
                        vk,
                        bbox_publicering=v_bbox,
                        epsg_publicering=fk.baskarta.epsg,
                    )
            except Exception as exc:  # noqa: BLE001
                varningar.append(f"Vattenytor ur baskartan kunde inte läsas ({exc}); fortsätter utan.")

        bk_broar = fk.baskarta.broar
        if bk_broar is not None:
            recipient_min_yta_m2 = float(bk_broar.recipient_min_yta_m2)
            huvudvattendrag_avstand_m = float(bk_broar.huvudvattendrag_avstand_m)
            bro_bbox: tuple[float, float, float, float] = (
                wfs_bbox[0] - 50.0,
                wfs_bbox[1] - 50.0,
                wfs_bbox[2] + 50.0,
                wfs_bbox[3] + 50.0,
            )
            try:
                bro_span, huvudvattendrag_linjer, kaj_koppling_linjer, v_bro = las_broar_och_kaj(
                    [q.fil for q in bpaket],
                    bk_broar,
                    bbox_publicering=bro_bbox,
                    epsg_publicering=fk.baskarta.epsg,
                )
                varningar.extend(x for x in v_bro if x not in varningar)
            except Exception as exc:  # noqa: BLE001
                varningar.append(f"Broar/huvudvattendrag ur baskartan kunde inte läsas ({exc}); fortsätter utan.")

        vb = fk.baskarta.vektorbakgrund
        if vb is not None and vb.trad is not None:
            try:
                trad_punkter, v_trad = trad_fran_baskarta(
                    [q.fil for q in bpaket],
                    trad_konfig=vb.trad,
                    bbox_publicering=wfs_bbox,
                    epsg_publicering=fk.baskarta.epsg,
                )
                trad_kronradie_m = float(vb.trad.kronradie_m)
                trad_hojd_m = float(vb.trad.antagen_hojd_m)
                varningar.extend(x for x in v_trad if x not in varningar)
            except Exception as exc:  # noqa: BLE001
                varningar.append(f"Träd ur baskartan kunde inte läsas ({exc}); fortsätter utan.")

        if vb is not None and vb.gator:
            try:
                byggd_gator, n_gator, v_gat = gator_till_gpkg(
                    [q.fil for q in bpaket],
                    regler=vb.gator,
                    bbox_publicering=wfs_bbox,
                    epsg_publicering=fk.baskarta.epsg,
                    ut=bygge / "gator.gpkg",
                )
                varningar.extend(x for x in v_gat if x not in varningar)
                if n_gator > 0 and byggd_gator.is_file():
                    gator_fil = byggd_gator
            except Exception as exc:  # noqa: BLE001
                varningar.append(f"Gator ur baskartan kunde inte läsas ({exc}).")

    eff_nmd_fil = nmd_fil
    if eff_nmd_fil is None:
        eff_nmd_fil = _los_auto_nmd_fil(
            kommun,
            konfig,
            cache=cache,
            filhamtare=filhamtare,
            hamta_bytes=hamta_bytes,
            skriv=skriv,
            varningar=varningar,
            tillat_natverk=True,
        )

    vatten_marginal_m = (
        float(fk.baskarta.vatten.marginal_m) if (fk.baskarta and fk.baskarta.vatten) else 0.2
    )
    vatten_max_avstand_m = (
        float(fk.baskarta.vatten.max_avstand_m) if (fk.baskarta and fk.baskarta.vatten) else 2.0
    )
    vatten_per_ruta: dict[str, Path | None] = (
        _forberakna_vattenytor_klustrade(
            rutor,
            hojdmodell=hoj,
            strandlinjer=strandlinjer,
            barriarlinjer=barriarlinjer,
            vatten_marginal_m=vatten_marginal_m,
            vatten_max_avstand_m=vatten_max_avstand_m,
            nmd_fil=eff_nmd_fil,
            vatten_cache_mapp=bygge / "vatten_cache",
            skriv=skriv,
            bro_span=bro_span,
            huvudvattendrag_linjer=huvudvattendrag_linjer,
            recipient_min_yta_m2=recipient_min_yta_m2,
            huvudvattendrag_avstand_m=huvudvattendrag_avstand_m,
            ytter_bbox_3011=extent,
            kaj_koppling_linjer=kaj_koppling_linjer,
        )
        if strandlinjer
        else {r.namn: None for r in rutor}
    )
    oppningar: list[Any] = []
    if bro_span and any(v is not None for v in vatten_per_ruta.values()):
        rut_by_namn = {r.namn: r for r in rutor}
        rutor_och_vatten: list[tuple[Ruta, np.ndarray[Any, Any], np.ndarray[Any, Any]]] = []
        for rnamn, cpath in vatten_per_ruta.items():
            if cpath is None or not Path(cpath).is_file():
                continue
            r_obj = rut_by_namn[rnamn]
            re0, rn0, re1, rn1 = r_obj.yttre_bbox
            if not any(
                not (
                    max(p[0] for p in sp.linje) + max(5.0, sp.bredd_m) < re0
                    or min(p[0] for p in sp.linje) - max(5.0, sp.bredd_m) > re1
                    or max(p[1] for p in sp.linje) + max(5.0, sp.bredd_m) < rn0
                    or min(p[1] for p in sp.linje) - max(5.0, sp.bredd_m) > rn1
                )
                for sp in bro_span
            ):
                continue
            with np.load(cpath) as npz:
                rutor_och_vatten.append(
                    (
                        r_obj,
                        np.asarray(npz["vmask"], dtype=bool),
                        np.asarray(npz["vniva"], dtype=np.float32),
                    )
                )
        if rutor_och_vatten:
            oppningar = skapa_bro_oppningar(bro_span, rutor_och_vatten)
            if oppningar:
                skriv(f"Stadsbatch: skapade {len(oppningar)} automatiska broöppningar.")

    return {
        "hojdmodell": hoj,
        "hojd_paket": hpaket,
        "baskarta_paket": bpaket,
        "omrade": omr,
        "kandidater": kandidater,
        "bygg_sha": bygg_sha,
        "brytlinjer": brytlinjer,
        "strandlinjer": strandlinjer,
        "barriarlinjer": barriarlinjer,
        "bro_span": bro_span,
        "huvudvattendrag_linjer": huvudvattendrag_linjer,
        "kaj_koppling_linjer": kaj_koppling_linjer,
        "recipient_min_yta_m2": recipient_min_yta_m2,
        "huvudvattendrag_avstand_m": huvudvattendrag_avstand_m,
        "oppningar": oppningar,
        "extent": extent,
        "vatten_marginal_m": vatten_marginal_m,
        "vatten_max_avstand_m": vatten_max_avstand_m,
        "vatten_per_ruta": vatten_per_ruta,
        "trad_punkter": trad_punkter,
        "trad_kronradie_m": trad_kronradie_m,
        "trad_hojd_m": trad_hojd_m,
        "nmd_fil": eff_nmd_fil,
        "gator_fil": gator_fil,
    }


def _komplettera_nmd_recipienter(
    slag_grund: np.ndarray[Any, Any] | None,
    rec_mask: np.ndarray[Any, Any] | None,
    *,
    ruta: Ruta,
    recipient_min_yta_m2: float = 2_500.0,
    ytter_bbox_3011: tuple[float, float, float, float] | None = None,
) -> np.ndarray[Any, Any] | None:
    """Kompletterar `recipient_mask` över samlad vattenmask (`strandlinjer | NMD-vatten`).

    Stora öppna vattendrag/hav ur NMD (`markslag == 8`, t.ex. Göta älv) som inte täcktes av
    baskartans strandlinjekluster klassas som öppna recipienter (`HAV_NOD_ID`) när komponenten
    ansluter till befintlig recipient, har yta >= `recipient_min_yta_m2` eller når domänens
    ytterrand. Isolerade smådammar (< 2 500 m²) förblir stängda (`False`).
    """
    from scipy.ndimage import label as nd_label

    from markmodell.hinder_oppningar import VATTEN

    if slag_grund is None:
        return rec_mask
    vatten_mask = np.asarray(slag_grund == VATTEN, dtype=bool)
    if not bool(np.any(vatten_mask)):
        return rec_mask

    ut_rec = (
        np.array(rec_mask, dtype=bool, copy=True)
        if rec_mask is not None
        else np.zeros(vatten_mask.shape, dtype=bool)
    )
    etiketter, antal = nd_label(vatten_mask)
    if antal == 0:
        return ut_rec

    px = float(ruta.upplosning_m)
    min_celler = max(1, int(math.ceil(float(recipient_min_yta_m2) / (px * px))))
    storlekar = np.bincount(etiketter.ravel(), minlength=antal + 1)

    godkanda = np.zeros(antal + 1, dtype=bool)
    godkanda[1:] = storlekar[1:] >= min_celler

    if bool(np.any(ut_rec)):
        traff_ids = np.unique(etiketter[ut_rec & vatten_mask])
        godkanda[traff_ids[traff_ids > 0]] = True

    if ytter_bbox_3011 is not None and vatten_mask.shape[0] > 0 and vatten_mask.shape[1] > 0:
        e0, n0, e1, n1 = ruta.yttre_bbox
        ye0, yn0, ye1, yn1 = ytter_bbox_3011
        tol = 1.5 * px
        if e0 <= ye0 + tol:
            ids = np.unique(etiketter[:, 0])
            godkanda[ids[ids > 0]] = True
        if e1 >= ye1 - tol:
            ids = np.unique(etiketter[:, -1])
            godkanda[ids[ids > 0]] = True
        if n0 <= yn0 + tol:
            ids = np.unique(etiketter[-1, :])
            godkanda[ids[ids > 0]] = True
        if n1 >= yn1 - tol:
            ids = np.unique(etiketter[0, :])
            godkanda[ids[ids > 0]] = True

    ut_rec |= godkanda[etiketter]
    return ut_rec


def _bygg_enskild_filpaket_ruta(
    ruta: Ruta,
    ut_rot: Path,
    kontext: Mapping[str, Any],
) -> Path:
    """Bygger en enskild K1 v2-ruta ur kommunens filpaket i konstant minne."""
    from kommuner.baskarta import rasterisera_trad_vegetation
    from kommuner.k1_filpaket import nmd_raster_for_ruta, nmd_till_k1_markslag
    from kommuner.vattenytor import vattenytor_for_rutor
    from markmodell.hinder_oppningar import HARDGJORT, VATTEN
    from markmodell.pipeline import bygg_markmodell_ruta
    from markmodell.recept import KallPost

    hojdmodell = kontext["hojdmodell"]
    if hasattr(hojdmodell, "grund_z_med_diagnos"):
        z_ra, _, _ = hojdmodell.grund_z_med_diagnos(ruta)
    else:
        z_ra, _ = hojdmodell.grund_z(ruta)

    yb = ruta.yttre_bbox
    ruta_kand = [
        k
        for k in kontext["kandidater"]
        if not (
            max(p[0] for p in k.polygon) < yb[0]
            or min(p[0] for p in k.polygon) > yb[2]
            or max(p[1] for p in k.polygon) < yb[1]
            or min(p[1] for p in k.polygon) > yb[3]
        )
    ]
    ruta_bryt = [
        b
        for b in kontext["brytlinjer"]
        if not (
            max(p[0] for p in b.punkter) < yb[0]
            or min(p[0] for p in b.punkter) > yb[2]
            or max(p[1] for p in b.punkter) < yb[1]
            or min(p[1] for p in b.punkter) > yb[3]
        )
    ]

    nmd_fil: Path | None = kontext["nmd_fil"]
    nmd_arr = nmd_raster_for_ruta(nmd_fil, ruta) if nmd_fil is not None and nmd_fil.is_file() else None
    slag_grund = nmd_till_k1_markslag(nmd_arr) if nmd_arr is not None else None

    strandlinjer = kontext["strandlinjer"]
    vatten_karta = kontext.get("vatten_per_ruta")
    vatten_par: tuple[np.ndarray[Any, Any], np.ndarray[Any, Any]] | None = None
    rec_mask: np.ndarray[Any, Any] | None = None
    if isinstance(vatten_karta, Mapping) and ruta.namn in vatten_karta:
        cache_fil = vatten_karta[ruta.namn]
        if cache_fil is not None and Path(cache_fil).is_file():
            with np.load(cache_fil) as npz:
                vatten_par = (
                    np.asarray(npz["vmask"], dtype=bool),
                    np.asarray(npz["vniva"], dtype=np.float32),
                )
                if "rec" in npz:
                    rec_mask = np.asarray(npz["rec"], dtype=bool)
    elif strandlinjer:
        rec_ut: list[np.ndarray[Any, Any]] = []
        vatten_lista = vattenytor_for_rutor(
            [(ruta, z_ra)],
            strandlinjer,
            marginal_m=float(kontext["vatten_marginal_m"]),
            max_avstand_m=float(kontext["vatten_max_avstand_m"]),
            barriar_linjer=kontext["barriarlinjer"],
            nmd_per_ruta=[nmd_arr] if nmd_fil is not None else None,
            bro_span=kontext.get("bro_span", ()),
            recipient_min_yta_m2=float(kontext.get("recipient_min_yta_m2", 2_500.0)),
            huvudvattendrag_linjer=kontext.get("huvudvattendrag_linjer", ()),
            huvudvattendrag_avstand_m=kontext.get("huvudvattendrag_avstand_m"),
            ytter_bbox_3011=kontext.get("extent"),
            recipient_ut=rec_ut,
            kaj_koppling_linjer=kontext.get("kaj_koppling_linjer", ()),
        )
        if vatten_lista:
            vatten_par = vatten_lista[0]
            if rec_ut:
                rec_mask = rec_ut[0]

    if vatten_par is not None:
        vmask, vniva = vatten_par
        if vmask.any():
            z_ra = np.array(z_ra, dtype=np.float32, copy=True)
            z_ra[vmask] = vniva[vmask]
            if slag_grund is None:
                slag_grund = np.where(vmask, VATTEN, HARDGJORT).astype(np.uint8)
            else:
                slag_grund = slag_grund.copy()
                slag_grund[vmask] = VATTEN
    rec_mask = _komplettera_nmd_recipienter(
        slag_grund,
        rec_mask,
        ruta=ruta,
        recipient_min_yta_m2=float(kontext.get("recipient_min_yta_m2", 2_500.0)),
        ytter_bbox_3011=kontext.get("extent"),
    )
    if rec_mask is None and strandlinjer and slag_grund is not None and bool(np.any(slag_grund == VATTEN)):
        rec_mask = np.zeros(z_ra.shape, dtype=bool)

    ruta_oppningar = [
        opp
        for opp in kontext.get("oppningar", ())
        if not (
            max(p[0] for p in opp.linje) < yb[0]
            or min(p[0] for p in opp.linje) > yb[2]
            or max(p[1] for p in opp.linje) < yb[1]
            or min(p[1] for p in opp.linje) > yb[3]
        )
    ]

    trad_punkter = kontext["trad_punkter"]
    veg_px = max(1.0, float(ruta.upplosning_m))
    veg_hojd = (
        rasterisera_trad_vegetation(
            trad_punkter,
            ruta,
            kronradie_m=float(kontext["trad_kronradie_m"]),
            antagen_hojd_m=float(kontext["trad_hojd_m"]),
            upplosning_m=veg_px,
        )
        if trad_punkter
        else None
    )

    omr = kontext["omrade"]
    bygg_sha = kontext["bygg_sha"]
    nmd_sha = sha256_fil(nmd_fil) if nmd_fil is not None and nmd_fil.is_file() else None
    kallor = [
        KallPost("omrade", omr.fil.name, omr.sha256),
        *(KallPost("hojdmodell_filpaket", p.namn, p.sha256) for p in kontext["hojd_paket"]),
        *(KallPost("baskarta_filpaket", p.namn, p.sha256) for p in kontext["baskarta_paket"]),
        *([KallPost("byggnader_gpkg", "byggnader.gpkg", bygg_sha)] if bygg_sha else []),
        *([KallPost("nmd_markslag", nmd_fil.name, nmd_sha)] if nmd_fil is not None and nmd_sha else []),
    ]

    bygg_markmodell_ruta(
        ruta,
        ut_rot,
        grund_z=z_ra,
        brytlinjer=ruta_bryt,
        byggnadskandidater=ruta_kand,
        oppningar=ruta_oppningar,
        byggnadshojd_fran_laser=False,
        extra_kallor=kallor,
        markslag_grund=slag_grund,
        vegetation_hojd_m=veg_hojd,
        vegetation_upplosning_m=veg_px,
        recipient_mask=rec_mask,
    )
    return ut_rot / ruta.namn


def _bygg_extra_oppna_lager(
    *,
    kommun: KommunKonfig,
    konfig: StadsbatchKonfig,
    geo_rot: Path,
    bygge: Path,
    karna_3011: tuple[float, float, float, float],
    extent_3011: tuple[float, float, float, float],
    nmd_fil: Path | None,
    gator_fil: Path | None,
    varningar: list[str],
    skriv: Skriv,
    vader_hamtare: Any | None = None,
    luft_hamtare: Any | None = None,
    skyddad_natur_hamtare: Any | None = None,
    skogsstyrelsen_hamtare: Any | None = None,
    vmi_hamtare: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bygger valfria öppna K46-tilläggslager (NMD, VMI, skyddad natur, väder/luft, trafik)."""
    from data_inlasning.cache import DataInlasningFel
    from geografi.markunderlag import bygg_markunderlag

    extra_lager: dict[str, Any] = {}
    extra_kallor: dict[str, Any] = {}
    fk = kommun.filpaket

    def _varn(v: str) -> None:
        if v and v not in varningar:
            varningar.append(v)

    # 1. VMI läns-ZIP + NMD markunderlag
    vmi_fil = konfig.vmi_fil
    vmi_zip_sha: str | None = None
    eff_vmi_lan = (konfig.vmi_lan or "").strip() or (
        fk.vmi.vmi_lan if (konfig.hamta_skyddad_natur and fk is not None and fk.vmi is not None) else ""
    )
    if vmi_fil is None and eff_vmi_lan:
        from data_inlasning.skyddad_natur import SkyddadNaturFel, hamta_vmi_lan_zip

        vmi_filnamn = (
            fk.vmi.filnamn
            if (not konfig.vmi_lan and fk is not None and fk.vmi is not None and fk.vmi.filnamn)
            else None
        )
        try:
            vmi_post = hamta_vmi_lan_zip(
                eff_vmi_lan,
                geo_rot / "_filcache" / "vmi",
                hamtare=vmi_hamtare if vmi_hamtare is not None else skyddad_natur_hamtare,
                filnamn=vmi_filnamn,
            )
            vmi_zip_sha = vmi_post.sha256
            if vmi_post.gis_fil is not None and vmi_post.gis_fil.is_file():
                vmi_fil = vmi_post.gis_fil
                skriv(f"VMI ({eff_vmi_lan}): hämtad/cachad ({vmi_post.sha256[:12]}).")
        except (SkyddadNaturFel, DataInlasningFel, OSError) as exc:
            _varn(f"VMI ({eff_vmi_lan}) kunde inte hämtas ({exc}); fortsätter utan VMI.")

    if nmd_fil is not None or vmi_fil is not None:
        mark_lager, mark_kallor, mark_varn = bygg_markunderlag(
            geo_rot,
            bygge,
            karna_3011,
            nmd_fil=nmd_fil,
            vmi_fil=vmi_fil,
            troskel_m=3000.0,
            villkor_kontrollerade=True,
        )
        extra_lager.update(mark_lager)
        extra_kallor.update(mark_kallor)
        for mv in mark_varn:
            _varn(mv)

    # 2. Skyddad natur (NV WFS + Skogsstyrelsen + VMI)
    if konfig.hamta_skyddad_natur:
        from data_inlasning.skyddad_natur import (
            SkyddadNaturFel,
            hamta_skogsstyrelsen_naturvarden,
            hamta_skyddad_natur_wfs,
        )
        from geografi.ekologi_skrivbord import bygg_skyddad_natur_lager

        skydd_omraden: tuple[Any, ...] = ()
        skog_objekt: tuple[Any, ...] = ()
        sn_kallor_sha: dict[str, str] = {}
        if vmi_zip_sha:
            sn_kallor_sha["vmi_lan_zip"] = vmi_zip_sha
        try:
            nv_res = hamta_skyddad_natur_wfs(
                karna_3011, buffert_m=1000.0, hamtare=skyddad_natur_hamtare
            )
            skydd_omraden = nv_res.omraden
            sn_kallor_sha.update(nv_res.kallor_sha256)
            for nv_v in nv_res.varningar:
                _varn(nv_v)
        except (SkyddadNaturFel, DataInlasningFel, OSError) as exc:
            _varn(f"Naturvårdsverket WFS misslyckades ({exc}); fortsätter med tomt skyddslager.")
        try:
            sks_res = hamta_skogsstyrelsen_naturvarden(
                karna_3011,
                buffert_m=1000.0,
                hamtare=skogsstyrelsen_hamtare if skogsstyrelsen_hamtare is not None else skyddad_natur_hamtare,
            )
            skog_objekt = sks_res.objekt
            sn_kallor_sha.update(sks_res.kallor_sha256)
            for sks_v in sks_res.varningar:
                _varn(sks_v)
        except (SkyddadNaturFel, DataInlasningFel, OSError) as exc:
            _varn(f"Skogsstyrelsen ArcGIS REST misslyckades ({exc}); fortsätter utan skogliga objekt.")

        vmi_sam: dict[str, Any] | None = None
        if vmi_fil is not None and vmi_fil.is_file():
            try:
                vmi_sam = _sammanfatta_vmi_fil(vmi_fil, karna_3011, buffert_m=1000.0)
            except Exception as exc:  # noqa: BLE001
                _varn(f"Kunde inte summera VMI mot kärnan ({exc}).")
        sn_lager, sn_kalla, sn_varn = bygg_skyddad_natur_lager(
            geo_rot,
            bygge,
            karna_3011,
            skyddade_omraden=skydd_omraden,
            skogliga_varden=skog_objekt,
            vmi_sammanfattning=vmi_sam,
            buffert_m=1000.0,
            kallor_sha256=sn_kallor_sha,
            villkor_kontrollerade=True,
        )
        extra_lager["skyddad_natur"] = sn_lager
        extra_kallor["skyddad_natur"] = sn_kalla
        for sv in sn_varn:
            _varn(sv)

    # 3. Väder & bakgrundsluft (SMHI MetObs + STRÅNG + Göteborg Femman)
    if konfig.hamta_vader_luft or konfig.luft_bakgrund_fil is not None:
        from data_inlasning.smhi_luft_strang import (
            SmhiLuftStrangFel,
            hamta_datavardluft_bakgrund,
            hamta_goteborg_luft_bakgrund,
            hamta_smhi_vaderpaket,
            las_bakgrund_luft_fil,
        )
        from geografi.vader_lager import bygg_vader_lager

        smhi_cache = geo_rot / "_filcache" / "smhi"
        vader_paket: Any = None
        try:
            vader_paket = hamta_smhi_vaderpaket(
                karna_3011, cache_mapp=smhi_cache, hamtare=vader_hamtare
            )
            for pv in vader_paket.varningar:
                _varn(pv)
        except (SmhiLuftStrangFel, DataInlasningFel, OSError) as exc:
            _varn(f"SMHI väderpaket kunde inte hämtas ({exc}); fortsätter utan lager.vader_luft.")

        if vader_paket is not None:
            bakgrund_res: Any = None
            if konfig.luft_bakgrund_fil is not None:
                try:
                    bakgrund_res = las_bakgrund_luft_fil(konfig.luft_bakgrund_fil)
                except (SmhiLuftStrangFel, DataInlasningFel, OSError) as exc:
                    _varn(f"Bakgrundsluftfilen kunde inte läsas ({exc}).")
            else:
                eff_luft_hamtare = luft_hamtare if luft_hamtare is not None else vader_hamtare
                bakgrund_res = hamta_datavardluft_bakgrund(
                    karna_3011, cache_mapp=smhi_cache, hamtare=eff_luft_hamtare
                )
                if (bakgrund_res is None or not bakgrund_res.tillganglig) and kommun.id == "goteborg":
                    gbg_bakgrund = hamta_goteborg_luft_bakgrund(
                        karna_3011,
                        ar=vader_paket.ar,
                        cache_mapp=geo_rot / "_filcache" / "goteborg",
                        hamtare=eff_luft_hamtare,
                    )
                    if gbg_bakgrund.tillganglig:
                        bakgrund_res = gbg_bakgrund
            vl_lager, vl_kallor, vl_varn = bygg_vader_lager(
                geo_rot,
                bygge,
                karna_3011,
                vindros=vader_paket.vindros,
                utci_sommar=vader_paket.utci_sommar,
                bakgrund_luft=bakgrund_res,
                vader_timserie_csv=vader_paket.vader_timserie_csv,
                villkor_kontrollerade=True,
                station_avstand_km=vader_paket.station_avstand_km,
                ar=vader_paket.ar,
                period=vader_paket.period,
                strang=vader_paket.strang,
                kallor_sha256=vader_paket.kallor_sha256,
            )
            extra_lager.update(vl_lager)
            extra_kallor.update(vl_kallor)
            for vr in vl_varn:
                _varn(vr)

    # 3b. Baskartans gator.gpkg som eget innehållsadresserat lager (för framtida S3-trafikkomplettering)
    if gator_fil is not None and gator_fil.is_file():
        gator_bygge = bygge / "gator"
        if gator_bygge.exists():
            shutil.rmtree(gator_bygge)
        gator_bygge.mkdir(parents=True, exist_ok=True)
        shutil.copy2(gator_fil, gator_bygge / "gator.gpkg")
        lag_gator = lagra(geo_rot, gator_bygge)
        gator_lic = (
            fk.baskarta.licens
            if (fk is not None and fk.baskarta is not None)
            else kommun.byggnader.licens
        )
        skriv_oppenhet_toml(
            lag_gator.mapp,
            oppen=True,
            licens=gator_lic,
            kalla=f"{kommun.namn} baskarta (gator.gpkg).",
            anledning="Öppna gatuvektorer ur kommunens baskarta (K38).",
        )
        extra_lager["gator"] = {
            "sha256": lag_gator.sha256,
            "filer": [{"fil": f, "sha256": s} for f, s in lag_gator.filer],
        }
        extra_kallor["gator"] = {
            "kalla": f"{kommun.namn} baskarta (gator.gpkg)",
            "licens": gator_lic,
        }

    # 4. Trafik (öppen kommunal trafikfil + gator.gpkg utan påhittat ÅDT)
    eff_trafik_fil = konfig.trafik_fil
    trafik_fil_fran_kommun = False
    kommun_trafik_licens = "CC0-1.0"
    if eff_trafik_fil is None and konfig.trafik_fran_baskarta:
        eff_trafik_fil, k_tlic = _los_kommun_referens_trafik_fil(
            kommun, konfig_rot=konfig.kommun_rot
        )
        if eff_trafik_fil is not None:
            trafik_fil_fran_kommun = True
            kommun_trafik_licens = k_tlic or "CC0-1.0"

    if eff_trafik_fil is not None or (konfig.trafik_fran_baskarta and gator_fil is not None):
        from dataclasses import replace as dc_replace

        from data_inlasning.trafikverket import las_kommunal_trafik_fil, las_lastkajen_trafik_gpkg
        from geografi.trafik_lager import bygg_trafik_lager

        fil_lankar: list[Any] = []
        gator_lankar: list[Any] = []
        trafik_kalla_delar: list[str] = []

        if (
            (konfig.trafik_fran_baskarta or (eff_trafik_fil is not None and Path(eff_trafik_fil).suffix.lower() == ".csv"))
            and gator_fil is not None
            and gator_fil.is_file()
        ):
            try:
                gator_lankar = _lankar_fran_gator_gpkg(gator_fil, extent_3011)
            except Exception as exc:  # noqa: BLE001
                _varn(f"Kunde inte bygga väglänkar ur gator.gpkg ({exc}).")

        if eff_trafik_fil is not None and not (
            trafik_fil_fran_kommun
            and Path(eff_trafik_fil).suffix.lower() == ".csv"
            and not gator_lankar
        ):
            tf = Path(eff_trafik_fil)
            try:
                if tf.suffix.lower() == ".csv":
                    if gator_lankar:
                        gator_lankar = las_kommunal_trafik_fil(
                            tf,
                            vagnat_lankar=gator_lankar,
                            bbox_3011=extent_3011,
                            kall_epsg=kommun.publicering_epsg,
                        )
                    else:
                        fil_lankar = las_kommunal_trafik_fil(
                            tf,
                            vagnat_lankar=None,
                            bbox_3011=extent_3011,
                            kall_epsg=kommun.publicering_epsg,
                        )
                else:
                    try:
                        fil_lankar = las_lastkajen_trafik_gpkg(
                            tf, bbox_3011=extent_3011, kall_epsg=kommun.publicering_epsg
                        )
                    except DataInlasningFel:
                        if gator_lankar:
                            gator_lankar = las_kommunal_trafik_fil(
                                tf,
                                vagnat_lankar=gator_lankar,
                                bbox_3011=extent_3011,
                                kall_epsg=kommun.publicering_epsg,
                            )
                        else:
                            raise
                trafik_kalla_delar.append(f"Trafikfil ({tf.name})")
            except (DataInlasningFel, OSError) as exc:
                _varn(f"Trafikfilen '{tf.name}' kunde inte läsas ({exc}).")

        if gator_lankar:
            trafik_kalla_delar.append(f"{kommun.namn} baskarta (gator.gpkg, utan ÅDT)")

        sedda_ids: set[str] = set()
        trafik_lankar: list[Any] = []
        for lk in (*fil_lankar, *gator_lankar):
            lid = lk.lank_id
            if lid in sedda_ids:
                n_sfx = 2
                while f"{lid}__{n_sfx}" in sedda_ids:
                    n_sfx += 1
                lk = dc_replace(lk, lank_id=f"{lid}__{n_sfx}")
            sedda_ids.add(lk.lank_id)
            trafik_lankar.append(lk)

        if trafik_lankar:
            t_lager, t_kalla, t_varn = bygg_trafik_lager(
                geo_rot,
                bygge,
                karna_3011,
                lankar=trafik_lankar,
                kalla_beskrivning=" + ".join(dict.fromkeys(trafik_kalla_delar)) or "Trafikunderlag",
                licens=kommun_trafik_licens if trafik_fil_fran_kommun else "CC0-1.0",
                villkor_kontrollerade=True,
                buffert_m=0.0,
            )
            extra_lager["trafik"] = t_lager
            extra_kallor["trafik"] = t_kalla
            for tr in t_varn:
                _varn(tr)

    return extra_lager, extra_kallor


def kor_stadsbatch(
    konfig: StadsbatchKonfig,
    *,
    objektlagring: ObjektLagring,
    skriv: Skriv = print,
    k1_rutbyggare: K1RutByggare | None = None,
    filhamtare: Any = None,
    hamta_bytes: Any = None,
    vader_hamtare: Any | None = None,
    luft_hamtare: Any | None = None,
    skyddad_natur_hamtare: Any | None = None,
    skogsstyrelsen_hamtare: Any | None = None,
    vmi_hamtare: Any | None = None,
) -> StadsbatchResultat:
    """Kör återupptagbar 2-fas stadsgeografi-förberäkning + S3-uppladdning + `rutindex.json` + K46 `manifest.json`."""
    from gemensamt.gpu import berakningsplats, hamta_backend
    from karna.paverkan import dagsljus_paverkansradie_m
    from sankgraf.typer import InstangtOmradeFel, skriv_sankgraf_k2
    from vatten.blaytor import bygg_graf, k1_filer, las_k1
    from vatten.losare import _k1_sha256_for_indata

    # 1. K38 fail-closed & parametervalidering
    try:
        kommun = (
            las_kommun(konfig.kommun_id, rot=konfig.kommun_rot)
            if konfig.kommun_rot is not None
            else las_kommun(konfig.kommun_id)
        )
    except KommunKonfigFel as exc:
        raise StadsbatchK38Nekad(_K38_STADSBATCH_NEKAD) from exc

    kommun_id = validera_oppen_kommun(kommun)
    try:
        geografi_id = validera_geografi_id(konfig.geografi_id)
        _validera_segment_strikt(geografi_id, "geografi_id")
    except (GeografiFel, S3SyncFel) as exc:
        raise StadsbatchK38Nekad(_K38_STADSBATCH_NEKAD) from exc

    if not _VERSION_RE.match(konfig.version):
        raise StadsbatchFel(
            f"Ogiltig version {konfig.version!r}; stadsbatch kräver oföränderligt versionsnummer 'v1', 'v2', ..."
        )
    if konfig.enhet not in ("auto", "cuda", "cpu"):
        raise StadsbatchFel(f"Ogiltig enhet {konfig.enhet!r}; ange 'auto', 'cuda' eller 'cpu'.")
    if konfig.max_rutor is not None and (isinstance(konfig.max_rutor, bool) or int(konfig.max_rutor) < 1):
        raise StadsbatchFel("max_rutor måste vara ett heltal >= 1.")
    if isinstance(konfig.max_cache_rutor, bool) or int(konfig.max_cache_rutor) < 1:
        raise StadsbatchFel("max_cache_rutor måste vara ett heltal >= 1.")

    for fil_opt, etikett in (
        (konfig.nmd_fil, "NMD"),
        (konfig.vmi_fil, "VMI"),
        (konfig.trafik_fil, "Trafik"),
        (konfig.luft_bakgrund_fil, "Bakgrundsluft"),
        (konfig.omrade_fil, "Områdesfil"),
    ):
        if fil_opt is not None and not Path(fil_opt).is_file():
            raise StadsbatchFel(f"{etikett}-filen {fil_opt} finns inte.")

    # 2. Område och 500 m-rutnät i EPSG:3011
    gdef = kommun.geografier.get(geografi_id)
    omrade_poly: Any | None = None
    karna_3011: tuple[float, float, float, float]
    if konfig.omrade_fil is not None:
        from lantmateriet.omrade import las_omrade

        omr_obj = las_omrade(konfig.omrade_fil, max_km2=2500.0)
        ob = omr_obj.bbox
        karna_3011 = (float(ob[0]), float(ob[1]), float(ob[2]), float(ob[3]))
        omrade_poly = omr_obj.polygon
        omrade_namn = konfig.omrade_fil.stem
        geografi_namn = gdef.namn if gdef is not None else f"{kommun.namn} – {omrade_namn}"
        motivering = f"Stadsgeografi genererad ur områdesfilen {konfig.omrade_fil.name}."
        skalfel_langd_pct = 0.0
        skalfel_yta_pct = 0.0
    else:
        vald_omr = konfig.omrade_namn or (gdef.omrade if gdef is not None else kommun.standard_omrade)
        omr_def = kommun.omrade(vald_omr)
        yta = beraekna_yta(kommun, omr_def)
        karna_3011 = yta.studie_3011
        omrade_namn = vald_omr
        geografi_namn = gdef.namn if gdef is not None else f"{kommun.namn} – {omr_def.namn}"
        motivering = omr_def.motivering
        skalfel_langd_pct = round(yta.skalfel_procent, 4)
        skalfel_yta_pct = round((yta.skalfaktor_langd**2 - 1.0) * 100.0, 4)

    upplosning_m = float(
        konfig.upplosning_m if konfig.upplosning_m is not None else kommun.lantmateriet.upplosning_m
    )
    azimutriktningar = int(
        konfig.azimutriktningar
        if konfig.azimutriktningar is not None
        else kommun.dagsljus["azimutriktningar"]
    )
    hojd_max_m = float(
        konfig.hojd_max_m if konfig.hojd_max_m is not None else kommun.dagsljus["hojd_max_m"]
    )
    h_min_grader = float(
        konfig.h_min_grader if konfig.h_min_grader is not None else kommun.dagsljus["h_min_grader"]
    )
    dagsljus_cell_m = float(
        konfig.dagsljus_cell_m
        if konfig.dagsljus_cell_m is not None
        else kommun.dagsljus["cellstorlek_m"]
    )
    radie_m = dagsljus_paverkansradie_m(hojd_max_m, h_min_grader)

    rutor = generera_stadsrutor(
        karna_3011,
        rutstorlek_m=konfig.rutstorlek_m,
        upplosning_m=upplosning_m,
        omrade_polygon=omrade_poly,
    )
    if konfig.max_rutor is not None:
        rutor = rutor[: int(konfig.max_rutor)]
    if not rutor:
        raise StadsbatchFel("Inga 500 m-rutor täcker det valda området.")

    s3_prefix = f"geografi/{kommun_id}/"
    ref = f"{geografi_id}@{konfig.version}"
    xp, enhet_namn = hamta_backend(konfig.enhet)
    plats = berakningsplats(enhet_namn, np.float32)
    varningar: list[str] = []

    if konfig.torrkor:
        skriv(
            f"[torrkör] {ref} ({kommun_id}, område '{omrade_namn}'): {len(rutor)} rutor "
            f"({konfig.rutstorlek_m:g} m), beräkningsplats={plats}, S3-prefix={s3_prefix}."
        )
        torr_poster = tuple(
            RutBatchPost(
                rut_id=r.namn,
                bbox_3011=r.inre_bbox,
                k1_sha256="",
                sankgraf_k2_sha256=None,
                horisont_sha256=None,
                har_nan_i_karna=False,
                nan_andel_karna=0.0,
                k1_byggd=False,
                sankgraf_byggd=False,
                horisont_byggd=False,
            )
            for r in rutor
        )
        return StadsbatchResultat(
            ref=ref,
            kommun=kommun_id,
            geografi_id=geografi_id,
            version=konfig.version,
            s3_prefix=s3_prefix,
            torrkor=True,
            berakningsplats=plats,
            antal_rutor=len(rutor),
            k1_byggda=0,
            k1_hoppade=0,
            sankgraf_byggda=0,
            sankgraf_hoppade=0,
            horisont_byggda=0,
            horisont_hoppade=0,
            rutindex_fil=None,
            rutindex_sha256=None,
            manifest_fil=None,
            manifest_sha256=None,
            rutor=torr_poster,
            varningar=(),
        )

    geo_rot = Path(konfig.geo_rot)
    geo_rot.mkdir(parents=True, exist_ok=True)
    extent_3011: tuple[float, float, float, float] = (
        min(r.inre_bbox[0] for r in rutor),
        min(r.inre_bbox[1] for r in rutor),
        max(r.inre_bbox[2] for r in rutor),
        max(r.inre_bbox[3] for r in rutor),
    )

    bygge_kontext_mapp = Path(tempfile.mkdtemp(prefix=f"floden_stadsbatch_{geografi_id}_"))
    try:
        kallkontext: dict[str, Any] | None = None
        k1_fran_filpaket = k1_rutbyggare is None and konfig.k1_kalla_rot is None
        eff_nmd_fil = _los_auto_nmd_fil(
            kommun,
            konfig,
            cache=geo_rot / "_filcache",
            filhamtare=filhamtare,
            hamta_bytes=hamta_bytes,
            skriv=skriv,
            varningar=varningar,
            tillat_natverk=k1_fran_filpaket or (filhamtare is not None),
        )
        nmd_sha: str | None = (
            sha256_fil(eff_nmd_fil).lower() if eff_nmd_fil is not None and eff_nmd_fil.is_file() else None
        )

        # Initiera filpaket-kontext bara om minst en ruta saknar K1 i S3 (och ingen k1_rutbyggare/k1_kalla_rot getts)
        def _sakerstall_kallkontext() -> dict[str, Any]:
            nonlocal kallkontext, eff_nmd_fil, nmd_sha
            if kallkontext is None:
                kallkontext = _bygg_k1_kallkontext(
                    kommun,
                    konfig,
                    rutor=rutor,
                    extent=extent_3011,
                    cache=geo_rot / "_filcache",
                    bygge=bygge_kontext_mapp / "kallor",
                    nmd_fil=eff_nmd_fil,
                    filhamtare=filhamtare,
                    hamta_bytes=hamta_bytes,
                    skriv=skriv,
                    varningar=varningar,
                )
                if eff_nmd_fil is None and kallkontext.get("nmd_fil") is not None:
                    eff_nmd_fil = Path(kallkontext["nmd_fil"])
                    if eff_nmd_fil.is_file():
                        nmd_sha = sha256_fil(eff_nmd_fil).lower()
            return kallkontext

        # -----------------------------------------------------------------
        # FAS 1: K1 v2 (med inbränd NMD) + Rust sankgraf_k2 -> S3 per ruta
        # -----------------------------------------------------------------
        if konfig.tillat_horisont_vid_dem_diff and konfig.horisont_fran_version is None:
            raise StadsbatchFel(
                "--tillat-horisont-vid-dem-diff kräver --ateranvand-horisont <version>."
            )
        k1_s3_ver: str | None = konfig.version if konfig.versionerade_s3_nycklar else None
        sg_s3_ver: str | None = konfig.version if konfig.versionerade_s3_nycklar else None

        prior_hor_rutor: dict[str, str] = {}
        prior_ver: str | None = None
        prior_k1_s3_ver: str | None = None
        prior_hor_s3_ver: str | None = None
        if konfig.bygg_horisont and konfig.horisont_fran_version is not None:
            prior_ver = str(konfig.horisont_fran_version).strip()
            if not _VERSION_RE.match(prior_ver):
                raise StadsbatchFel(
                    f"Ogiltig horisont_fran_version '{konfig.horisont_fran_version}' (forvantade t.ex. 'v5')."
                )
            prior_idx_data: dict[str, Any] | None = None
            lokal_prior_idx = versionsmapp(geo_rot, geografi_id, prior_ver) / RUTINDEX_FIL
            if lokal_prior_idx.is_file():
                prior_idx_data = json.loads(lokal_prior_idx.read_text(encoding="utf-8"))
            else:
                s3_prior_nyckel = (
                    f"geografi/{kommun_id}/manifest/{geografi_id}/{prior_ver}/{RUTINDEX_FIL}"
                )
                try:
                    if objektlagring.finns(s3_prior_nyckel):
                        with tempfile.TemporaryDirectory(prefix="floden_hor_prior_") as tmp_d:
                            lokal_idx = Path(tmp_d) / RUTINDEX_FIL
                            objektlagring.ladda_ner_fil(s3_prior_nyckel, lokal_idx)
                            prior_idx_data = json.loads(lokal_idx.read_text(encoding="utf-8"))
                except (ObjektLagringFel, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise StadsbatchFel(
                        f"Kunde inte läsa rutindex.json för --ateranvand-horisont='{prior_ver}': {exc}"
                    ) from exc
            if not isinstance(prior_idx_data, Mapping) or not isinstance(
                prior_idx_data.get("rutor"), Mapping
            ):
                raise StadsbatchFel(
                    f"Kunde inte hitta giltigt rutindex.json för --ateranvand-horisont='{prior_ver}'."
                )
            prior_lager_ver = prior_idx_data.get("s3_lager_versioner")
            if isinstance(prior_lager_ver, Mapping):
                p_k1_v = prior_lager_ver.get("k1")
                if isinstance(p_k1_v, str) and p_k1_v.strip():
                    prior_k1_s3_ver = p_k1_v.strip()
                p_hor_v = prior_lager_ver.get("horisont")
                if isinstance(p_hor_v, str) and p_hor_v.strip():
                    prior_hor_s3_ver = p_hor_v.strip()
            for p_rid, p_post in prior_idx_data["rutor"].items():
                if isinstance(p_post, Mapping):
                    p_sha = p_post.get("horisont_sha256")
                    if isinstance(p_sha, str) and _SHA256_RE.match(p_sha.strip().lower()):
                        prior_hor_rutor[str(p_rid)] = p_sha.strip().lower()

        skriv(f"Fas 1/3: K1 v2 + Rust sankgraf_k2 för {len(rutor)} rutor ({ref}) ...")
        fas1_info: dict[str, dict[str, Any]] = {}
        k1_byggda = 0
        k1_hoppade = 0
        sg_byggda = 0
        sg_hoppade = 0
        sankgraf_fel_per_ruta: dict[str, str] = {}

        for idx, ruta in enumerate(rutor, start=1):
            rut_id = _validera_segment_strikt(ruta.namn, "rut_id")
            k1_man_nyckel = k1_s3_nyckel(kommun_id, rut_id, K1_MANIFEST_FIL, version=k1_s3_ver)
            fjarr_k1, fjarr_k1_sha = _las_fjarr_k1_manifest(objektlagring, k1_man_nyckel)
            if prior_ver is not None and prior_k1_s3_ver != k1_s3_ver:
                prior_k1_man_nyckel = k1_s3_nyckel(
                    kommun_id, rut_id, K1_MANIFEST_FIL, version=prior_k1_s3_ver
                )
                prior_fjarr_k1, _ = _las_fjarr_k1_manifest(objektlagring, prior_k1_man_nyckel)
                fjarr_k1_sha_fore = (
                    _trad_hash_fran_filer(prior_fjarr_k1.get("filer", []))
                    if prior_fjarr_k1 is not None
                    else None
                )
                fjarr_dsm_sha_fore = (
                    _dsm_hash_fran_filer(prior_fjarr_k1.get("filer", []))
                    if prior_fjarr_k1 is not None
                    else None
                )
            else:
                fjarr_k1_sha_fore = (
                    _trad_hash_fran_filer(fjarr_k1.get("filer", [])) if fjarr_k1 is not None else None
                )
                fjarr_dsm_sha_fore = (
                    _dsm_hash_fran_filer(fjarr_k1.get("filer", [])) if fjarr_k1 is not None else None
                )
            fjarr_k1_giltig = (
                not konfig.tvinga_omrakning
                and fjarr_k1 is not None
                and "mark.tif" in fjarr_k1_sha
                and _alla_manifestfiler_finns(
                    objektlagring, kommun_id, rut_id, fjarr_k1_sha, k1_s3_nyckel, version=k1_s3_ver
                )
            )
            if (
                fjarr_k1_giltig
                and nmd_sha is not None
                and fjarr_k1 is not None
                and fjarr_k1.get("nmd_sha256") != nmd_sha
            ):
                fjarr_k1_giltig = False

            # Om k1_kalla_rot används utan ny NMD, upptäck även ändrade lokala K1-filer via SHA-256
            if fjarr_k1_giltig and konfig.k1_kalla_rot is not None and nmd_sha is None:
                lokal_kalla = Path(konfig.k1_kalla_rot) / rut_id
                if lokal_kalla.is_dir():
                    lokala_check = _samla_tillatna_filer(lokal_kalla, K1_TILLATNA_FILER, rut_id=rut_id)
                    lokal_sha_map = {n: s for n, _, s, _ in lokala_check}
                    if lokal_sha_map != fjarr_k1_sha:
                        fjarr_k1_giltig = False

            rut_tmp = Path(tempfile.mkdtemp(prefix=f"floden_sb_f1_{rut_id}_"))
            try:
                lokal_k1_mapp: Path | None = None
                nmd_andrade = 0
                if fjarr_k1_giltig and fjarr_k1 is not None:
                    k1_sha = _trad_hash_fran_filer(fjarr_k1.get("filer", []))
                    k1_dsm_sha = _dsm_hash_fran_filer(fjarr_k1.get("filer", []))
                    har_nan = bool(fjarr_k1.get("har_nan_i_karna", False))
                    nan_andel = float(fjarr_k1.get("nan_andel_karna", 0.0))
                    k1_byggd = False
                    k1_hoppade += 1
                else:
                    k1_arb = rut_tmp / "k1_arb"
                    k1_arb.mkdir(parents=True, exist_ok=True)
                    if k1_rutbyggare is not None:
                        lokal_k1_mapp = Path(k1_rutbyggare(ruta, k1_arb))
                    elif konfig.k1_kalla_rot is not None:
                        kalla_ruta = Path(konfig.k1_kalla_rot) / rut_id
                        if not kalla_ruta.is_dir():
                            raise StadsbatchFel(
                                f"K1-rutan '{rut_id}' saknas i k1_kalla_rot ({konfig.k1_kalla_rot})."
                            )
                        lokal_k1_mapp = k1_arb / rut_id
                        shutil.copytree(kalla_ruta, lokal_k1_mapp)
                    else:
                        kontext = _sakerstall_kallkontext()
                        lokal_k1_mapp = _bygg_enskild_filpaket_ruta(ruta, k1_arb, kontext)

                    # Filpaket-vägen bränner redan in NMD (inkl. kod 41 -> BERG=6) via markslag_grund;
                    # bränn bara in NMD i efterhand för extern k1_rutbyggare eller k1_kalla_rot.
                    if not k1_fran_filpaket and eff_nmd_fil is not None and eff_nmd_fil.is_file():
                        nmd_andrade = brann_in_nmd_i_ruta_markslag(lokal_k1_mapp, eff_nmd_fil)

                    lokala_k1 = _samla_tillatna_filer(lokal_k1_mapp, K1_TILLATNA_FILER, rut_id=rut_id)
                    if "mark.tif" not in {f for f, _, _, _ in lokala_k1}:
                        raise StadsbatchFel(f"K1-rutan {rut_id} saknar obligatorisk fil 'mark.tif'.")

                    har_nan, nan_andel = _mat_nan_i_ruta(lokal_k1_mapp)
                    for filnamn, lokal_fil, sha, _ in lokala_k1:
                        nyckel = k1_s3_nyckel(kommun_id, rut_id, filnamn, version=k1_s3_ver)
                        if fjarr_k1_sha.get(filnamn) == sha and objektlagring.finns(nyckel):
                            continue
                        objektlagring.ladda_upp_fil(lokal_fil, nyckel, sha256=sha)

                    k1_filer_poster = [
                        {"fil": namn, "sha256": sha, "storlek_byte": storlek}
                        for namn, _, sha, storlek in lokala_k1
                    ]
                    k1_sha = _trad_hash_fran_filer(k1_filer_poster)
                    k1_dsm_sha = _dsm_hash_fran_filer(k1_filer_poster)
                    k1_manifest: dict[str, Any] = {
                        "kontrakt": K1_MANIFEST_KONTRAKT,
                        "dataklass": "oppen",
                        "kommun": kommun_id,
                        "rut_id": rut_id,
                        "geografi_ref": ref,
                        "k1_sha256": k1_sha,
                        "k1_dsm_sha256": k1_dsm_sha,
                        "har_nan_i_karna": har_nan,
                        "nan_andel_karna": nan_andel,
                        **({"nmd_sha256": nmd_sha} if nmd_sha is not None else {}),
                        "filer": k1_filer_poster,
                    }
                    _ladda_upp_json(objektlagring, k1_man_nyckel, k1_manifest, filnamn=K1_MANIFEST_FIL)
                    k1_byggd = True
                    k1_byggda += 1

                # Rust sankgraf_k2 för rutan (återupptagbar via SHA-256; kraschar inte hela batchen vid InstangtOmradeFel/RutaFel)
                sg_sha: str | None = None
                sg_byggd = False
                sg_fel: str | None = None
                if konfig.bygg_sankgraf:
                    sg_man_nyckel = sankgraf_k2_s3_nyckel(
                        kommun_id, rut_id, SANKGRAF_K2_MANIFEST_FIL, version=sg_s3_ver
                    )
                    fjarr_sg, fjarr_sg_sha = _las_fjarr_k1_manifest(objektlagring, sg_man_nyckel)
                    fjarr_sg_giltig = (
                        not konfig.tvinga_omrakning
                        and fjarr_sg is not None
                        and "sankgraf.json" in fjarr_sg_sha
                        and fjarr_sg.get("k1_sha256") == k1_sha
                        and fjarr_sg.get("persistens_faktor") == konfig.persistens_faktor
                        and "antal_noder" in fjarr_sg
                        and "antal_lovnoder" in fjarr_sg
                        and "max_sankvolym_m3" in fjarr_sg
                        and _alla_manifestfiler_finns(
                            objektlagring,
                            kommun_id,
                            rut_id,
                            fjarr_sg_sha,
                            sankgraf_k2_s3_nyckel,
                            version=sg_s3_ver,
                        )
                    )
                    if fjarr_sg_giltig and fjarr_sg is not None:
                        sg_sha = _trad_hash_fran_filer(fjarr_sg.get("filer", []))
                        sg_hoppade += 1
                    else:
                        if lokal_k1_mapp is None:
                            lokal_k1_mapp = _ladda_ner_k1_ruta_fran_s3(
                                objektlagring,
                                kommun_id,
                                rut_id,
                                rut_tmp / "k1_dl" / rut_id,
                                version=k1_s3_ver,
                            )
                        filer_map = k1_filer(lokal_k1_mapp)
                        k1_data = las_k1(filer_map)
                        try:
                            graf = bygg_graf(k1_data, konfig.persistens_faktor)
                        except (InstangtOmradeFel, RutaFel) as exc:
                            sg_fel = f"{type(exc).__name__}: {exc}"
                            sankgraf_fel_per_ruta[rut_id] = sg_fel
                            varn = f"Sänkgraf hoppades över för {rut_id} ({sg_fel})."
                            varningar.append(varn)
                            skriv(f"  VARNING: {varn}")
                        else:
                            sg_ut = rut_tmp / "sankgraf_k2" / rut_id
                            skriv_sankgraf_k2(graf, sg_ut, start="1970-01-01T00:00:00Z")

                            lokala_sg = _samla_tillatna_filer(
                                sg_ut, SANKGRAF_K2_TILLATNA_FILER, rut_id=rut_id
                            )
                            for filnamn, lokal_fil, sha, _ in lokala_sg:
                                nyckel = sankgraf_k2_s3_nyckel(
                                    kommun_id, rut_id, filnamn, version=sg_s3_ver
                                )
                                if fjarr_sg_sha.get(filnamn) == sha and objektlagring.finns(nyckel):
                                    continue
                                objektlagring.ladda_upp_fil(lokal_fil, nyckel, sha256=sha)

                            sg_filer_poster = [
                                {"fil": namn, "sha256": sha, "storlek_byte": storlek}
                                for namn, _, sha, storlek in lokala_sg
                            ]
                            sg_sha = _trad_hash_fran_filer(sg_filer_poster)
                            sg_manifest: dict[str, Any] = {
                                "kontrakt": SANKGRAF_K2_MANIFEST_KONTRAKT,
                                "dataklass": "oppen",
                                "kommun": kommun_id,
                                "rut_id": rut_id,
                                "geografi_ref": ref,
                                "k1_sha256": k1_sha,
                                "k1_filer_sha256": _k1_sha256_for_indata(filer_map),
                                "persistens_faktor": konfig.persistens_faktor,
                                "sankgraf_k2_sha256": sg_sha,
                                "antal_noder": int(len(graf.noder)),
                                "antal_lovnoder": int(len(graf.lovnoder())),
                                "max_sankvolym_m3": float(
                                    max((float(n.max_volym_m3) for n in graf.noder.values()), default=0.0)
                                ),
                                "filer": sg_filer_poster,
                            }
                            _ladda_upp_json(
                                objektlagring, sg_man_nyckel, sg_manifest, filnamn=SANKGRAF_K2_MANIFEST_FIL
                            )
                            sg_byggd = True
                            sg_byggda += 1

                fas1_info[rut_id] = {
                    "ruta": ruta,
                    "bbox_3011": ruta.inre_bbox,
                    "k1_sha256": k1_sha,
                    "k1_dsm_sha256": k1_dsm_sha,
                    "fjarr_k1_sha256_fore": fjarr_k1_sha_fore,
                    "fjarr_dsm_sha256_fore": fjarr_dsm_sha_fore,
                    "sankgraf_k2_sha256": sg_sha,
                    "sankgraf_k2_fel": sg_fel,
                    "har_nan_i_karna": har_nan,
                    "nan_andel_karna": nan_andel,
                    "k1_byggd": k1_byggd,
                    "sankgraf_byggd": sg_byggd,
                    "nmd_andrade_celler": nmd_andrade,
                }
                if idx == 1 or idx % 10 == 0 or idx == len(rutor):
                    sg_status = (
                        "byggd"
                        if sg_byggd
                        else ("fel/hoppad" if sg_fel is not None else ("hoppad" if konfig.bygg_sankgraf else "av"))
                    )
                    skriv(
                        f"  Fas 1 [{idx}/{len(rutor)}] {rut_id}: "
                        f"k1={'byggd' if k1_byggd else 'hoppad'}, "
                        f"sankgraf={sg_status}"
                    )
            finally:
                if not konfig.behall_radata:
                    shutil.rmtree(rut_tmp, ignore_errors=True)

        # -----------------------------------------------------------------
        # FAS 2: Horisont (GPU/CPU) per ruta -> S3 (Euklidiska grannar + LRU-rutcache)
        # -----------------------------------------------------------------
        hor_byggda = 0
        hor_hoppade = 0
        hor_dem_diff_rutor = 0
        ateranvanda_platser: set[str] = set()
        ateranvanda_rutor_meta: dict[str, tuple[dict[str, Any], dict[str, str]]] = {}
        hor_per_ruta: dict[str, tuple[str | None, bool]] = {}
        hor_s3_ver_skriv: str | None = konfig.version if konfig.versionerade_s3_nycklar else None
        hor_s3_ver_slut: str | None = hor_s3_ver_skriv
        paverkansradie_m = dagsljus_paverkansradie_med_cell_m(hojd_max_m, h_min_grader, dagsljus_cell_m)

        if prior_ver is not None:
            skriv(
                f"Fas 2/3: Återanvänder verifierad horisont (K={azimutriktningar}) från "
                f"{geografi_id}@{prior_ver} ({len(prior_hor_rutor)} rutor i index"
                + (", tillåt DEM-diff" if konfig.tillat_horisont_vid_dem_diff else "")
                + ") ..."
            )

        if konfig.bygg_horisont:
            skriv(
                f"Fas 2/3: Horisont (K={azimutriktningar}, radie={radie_m:.0f} m / "
                f"påverkansradie={paverkansradie_m:.1f} m, LRU={konfig.max_cache_rutor}, {plats}) "
                f"för {len(rutor)} rutor ..."
            )
            k1_fil_filter = frozenset(
                {
                    "terrang.tif",
                    "byggnader.gpkg",
                    "mark.tif",
                    "markslag.tif",
                    "osakerhet.tif",
                    "recept.json",
                    "vegetation.tif",
                }
            )
            alla_ids = [r.namn for r in rutor]
            alla_bbox = {rid: fas1_info[rid]["bbox_3011"] for rid in alla_ids}
            alla_ids_svep = sorted(
                alla_ids, key=lambda rid: (alla_bbox[rid][0], alla_bbox[rid][1], rid)
            )
            fas2_rot = Path(tempfile.mkdtemp(prefix=f"floden_sb_f2_cache_{geografi_id}_"))
            try:
                rut_cache = _Fas2LruRutCache(
                    fas2_rot / "k1_cache",
                    objektlagring=objektlagring,
                    kommun_id=kommun_id,
                    fil_filter=k1_fil_filter,
                    max_rutor=konfig.max_cache_rutor,
                    k1_version=k1_s3_ver,
                )
                for idx, rut_id in enumerate(alla_ids_svep, start=1):
                    info = fas1_info[rut_id]
                    grann_ids = hitta_dagsljus_grannrutor_euklidiskt(
                        rut_id,
                        alla_bbox[rut_id],
                        alla_bbox,
                        paverkansradie_m,
                    )
                    forvantad_grann_sha = {
                        tid: str(fas1_info[tid]["k1_sha256"]) for tid in sorted((rut_id, *grann_ids))
                    }
                    forvantad_dsm_grann_sha = {
                        tid: str(fas1_info[tid]["k1_dsm_sha256"])
                        for tid in sorted((rut_id, *grann_ids))
                    }
                    hor_man_nyckel = horisont_s3_nyckel(
                        kommun_id, rut_id, HORISONT_MANIFEST_FIL, version=hor_s3_ver_skriv
                    )
                    fjarr_hor, fjarr_hor_sha = _las_fjarr_k1_manifest(objektlagring, hor_man_nyckel)
                    if prior_ver is not None and prior_hor_s3_ver != hor_s3_ver_skriv:
                        prior_hor_man_nyckel = horisont_s3_nyckel(
                            kommun_id, rut_id, HORISONT_MANIFEST_FIL, version=prior_hor_s3_ver
                        )
                        prior_fjarr_hor, prior_fjarr_hor_sha = _las_fjarr_k1_manifest(
                            objektlagring, prior_hor_man_nyckel
                        )
                    else:
                        prior_hor_man_nyckel = hor_man_nyckel
                        prior_fjarr_hor, prior_fjarr_hor_sha = fjarr_hor, fjarr_hor_sha

                    def _hor_params_matchar(
                        hor_obj: dict[str, Any] | None,
                        hor_sha_map: dict[str, str],
                        hor_ver: str | None,
                        *,
                        akt_rut_id: str = rut_id,
                    ) -> bool:
                        return (
                            hor_obj is not None
                            and "horisont.npz" in hor_sha_map
                            and "horisont.json" in hor_sha_map
                            and hor_obj.get("azimutriktningar") == azimutriktningar
                            and float(hor_obj.get("hojd_max_m", -1.0)) == hojd_max_m
                            and float(hor_obj.get("h_min_grader", -1.0)) == h_min_grader
                            and float(hor_obj.get("cellstorlek_m", -1.0)) == dagsljus_cell_m
                            and str(hor_obj.get("omsampling", "")) == konfig.omsampling
                            and bool(hor_obj.get("vegetation", False)) == bool(konfig.vegetation)
                            and _alla_manifestfiler_finns(
                                objektlagring,
                                kommun_id,
                                akt_rut_id,
                                hor_sha_map,
                                horisont_s3_nyckel,
                                version=hor_ver,
                            )
                        )

                    hor_params_match = _hor_params_matchar(fjarr_hor, fjarr_hor_sha, hor_s3_ver_skriv)
                    prior_hor_params_match = (
                        hor_params_match
                        if prior_hor_s3_ver == hor_s3_ver_skriv
                        else _hor_params_matchar(
                            prior_fjarr_hor, prior_fjarr_hor_sha, prior_hor_s3_ver
                        )
                    )
                    dsm_matchar_for_carryover = False
                    if prior_fjarr_hor is not None:
                        if "k1_dsm_grannar_sha256" in prior_fjarr_hor:
                            dsm_matchar_for_carryover = (
                                prior_fjarr_hor.get("k1_dsm_sha256") == info["k1_dsm_sha256"]
                                and prior_fjarr_hor.get("k1_dsm_grannar_sha256")
                                == forvantad_dsm_grann_sha
                            )
                        else:
                            fjarr_k1_grannar = prior_fjarr_hor.get("k1_grannar_sha256")
                            if isinstance(fjarr_k1_grannar, Mapping) and set(
                                fjarr_k1_grannar
                            ) == set(forvantad_grann_sha):
                                dsm_matchar_for_carryover = all(
                                    fjarr_k1_grannar.get(tid)
                                    == fas1_info[tid]["fjarr_k1_sha256_fore"]
                                    and fas1_info[tid]["fjarr_dsm_sha256_fore"]
                                    == fas1_info[tid]["k1_dsm_sha256"]
                                    for tid in forvantad_grann_sha
                                )
                    prior_sha = prior_hor_rutor.get(rut_id)
                    if (
                        prior_ver is not None
                        and prior_sha is not None
                        and prior_hor_params_match
                        and (dsm_matchar_for_carryover or konfig.tillat_horisont_vid_dem_diff)
                        and prior_fjarr_hor is not None
                        and _trad_hash_fran_filer(prior_fjarr_hor.get("filer", [])) == prior_sha
                    ):
                        if not dsm_matchar_for_carryover:
                            hor_dem_diff_rutor += 1
                        p_plats = str(prior_fjarr_hor.get("berakningsplats", "")).strip()
                        if p_plats:
                            ateranvanda_platser.add(p_plats)
                        if (
                            not konfig.versionerade_s3_nycklar
                            and dsm_matchar_for_carryover
                            and (
                                prior_fjarr_hor.get("k1_dsm_sha256") != info["k1_dsm_sha256"]
                                or prior_fjarr_hor.get("k1_dsm_grannar_sha256")
                                != forvantad_dsm_grann_sha
                            )
                        ):
                            uppdaterad_hor = dict(prior_fjarr_hor)
                            uppdaterad_hor["k1_dsm_sha256"] = info["k1_dsm_sha256"]
                            uppdaterad_hor["k1_dsm_grannar_sha256"] = forvantad_dsm_grann_sha
                            _ladda_upp_json(
                                objektlagring,
                                prior_hor_man_nyckel,
                                uppdaterad_hor,
                                filnamn=HORISONT_MANIFEST_FIL,
                            )
                        ateranvanda_rutor_meta[rut_id] = (prior_fjarr_hor, prior_fjarr_hor_sha)
                        hor_per_ruta[rut_id] = (prior_sha, False)
                        hor_hoppade += 1
                        continue
                    fjarr_hor_giltig = (
                        not konfig.tvinga_omrakning
                        and hor_params_match
                        and fjarr_hor is not None
                        and fjarr_hor.get("k1_sha256") == info["k1_sha256"]
                        and fjarr_hor.get("k1_grannar_sha256") == forvantad_grann_sha
                    )
                    if fjarr_hor_giltig and fjarr_hor is not None:
                        hor_sha = _trad_hash_fran_filer(fjarr_hor.get("filer", []))
                        hor_per_ruta[rut_id] = (hor_sha, False)
                        hor_hoppade += 1
                        continue

                    skyddade = frozenset((rut_id, *grann_ids))
                    hor_ut = fas2_rot / "horisont_ut" / rut_id
                    if hor_ut.exists():
                        shutil.rmtree(hor_ut, ignore_errors=True)
                    try:
                        egen_mapp = rut_cache.hamta(
                            rut_id, str(info["k1_sha256"]), skyddade=skyddade
                        )
                        egen_ref = _EnkelRutRef(
                            ruta_id=rut_id, mapp=egen_mapp, bbox_3011=info["bbox_3011"]
                        )
                        grann_refs: list[_EnkelRutRef] = []
                        for gid in grann_ids:
                            gmapp = rut_cache.hamta(
                                gid, str(fas1_info[gid]["k1_sha256"]), skyddade=skyddade
                            )
                            grann_refs.append(
                                _EnkelRutRef(
                                    ruta_id=gid, mapp=gmapp, bbox_3011=fas1_info[gid]["bbox_3011"]
                                )
                            )

                        try:
                            berakna_horisont_for_ruta(
                                egen_ref,
                                grann_refs,
                                hor_ut,
                                azimutriktningar=azimutriktningar,
                                hojd_max_m=hojd_max_m,
                                h_min_grader=h_min_grader,
                                cellstorlek_m=dagsljus_cell_m,
                                omsampling=konfig.omsampling,
                                vegetation=konfig.vegetation,
                                enhet=konfig.enhet,
                                xp=xp,
                                enhet_namn=enhet_namn,
                            )
                        except RutaFel as exc:
                            varn = f"Horisont hoppades över för {rut_id} (saknar giltig markhöjd: {exc})."
                            varningar.append(varn)
                            skriv(f"  VARNING: {varn}")
                            hor_per_ruta[rut_id] = (None, False)
                            continue

                        lokala_hor = _samla_tillatna_filer(
                            hor_ut, HORISONT_TILLATNA_FILER, rut_id=rut_id
                        )
                        for filnamn, lokal_fil, sha, _ in lokala_hor:
                            nyckel = horisont_s3_nyckel(
                                kommun_id, rut_id, filnamn, version=hor_s3_ver_skriv
                            )
                            if fjarr_hor_sha.get(filnamn) == sha and objektlagring.finns(nyckel):
                                continue
                            objektlagring.ladda_upp_fil(lokal_fil, nyckel, sha256=sha)

                        hor_filer_poster = [
                            {"fil": namn, "sha256": sha, "storlek_byte": storlek}
                            for namn, _, sha, storlek in lokala_hor
                        ]
                        hor_sha = _trad_hash_fran_filer(hor_filer_poster)
                        hor_manifest: dict[str, Any] = {
                            "kontrakt": HORISONT_MANIFEST_KONTRAKT,
                            "dataklass": "oppen",
                            "kommun": kommun_id,
                            "rut_id": rut_id,
                            "geografi_ref": ref,
                            "k1_sha256": info["k1_sha256"],
                            "k1_grannar_sha256": forvantad_grann_sha,
                            "k1_dsm_sha256": info["k1_dsm_sha256"],
                            "k1_dsm_grannar_sha256": forvantad_dsm_grann_sha,
                            "horisont_sha256": hor_sha,
                            "azimutriktningar": azimutriktningar,
                            "hojd_max_m": hojd_max_m,
                            "h_min_grader": h_min_grader,
                            "cellstorlek_m": dagsljus_cell_m,
                            "omsampling": konfig.omsampling,
                            "vegetation": bool(konfig.vegetation),
                            "berakningsplats": plats,
                            "filer": hor_filer_poster,
                        }
                        _ladda_upp_json(
                            objektlagring, hor_man_nyckel, hor_manifest, filnamn=HORISONT_MANIFEST_FIL
                        )
                        hor_per_ruta[rut_id] = (hor_sha, True)
                        hor_byggda += 1
                        if idx == 1 or idx % 10 == 0 or idx == len(alla_ids_svep):
                            skriv(
                                f"  Fas 2 [{idx}/{len(alla_ids_svep)}] {rut_id}: horisont byggd "
                                f"({len(grann_refs)} grannar, {plats}, "
                                f"cacheträffar={rut_cache.cache_traffar}, s3={rut_cache.s3_hamtningar})"
                            )
                    finally:
                        rut_cache.trimma()
                        if not konfig.behall_radata:
                            shutil.rmtree(hor_ut, ignore_errors=True)
                if prior_ver is not None and hor_byggda == 0 and ateranvanda_rutor_meta:
                    hor_s3_ver_slut = prior_hor_s3_ver
                elif (
                    konfig.versionerade_s3_nycklar
                    and hor_byggda > 0
                    and ateranvanda_rutor_meta
                    and prior_hor_s3_ver != hor_s3_ver_skriv
                ):
                    for cp_rid, (cp_man, cp_sha_map) in sorted(ateranvanda_rutor_meta.items()):
                        cp_tmp = fas2_rot / "hor_kopia" / cp_rid
                        cp_tmp.mkdir(parents=True, exist_ok=True)
                        try:
                            for filnamn, sha in sorted(cp_sha_map.items()):
                                kalla_nyckel = horisont_s3_nyckel(
                                    kommun_id, cp_rid, filnamn, version=prior_hor_s3_ver
                                )
                                mal_nyckel = horisont_s3_nyckel(
                                    kommun_id, cp_rid, filnamn, version=hor_s3_ver_skriv
                                )
                                if objektlagring.finns(mal_nyckel):
                                    continue
                                lokal_cp = cp_tmp / filnamn
                                objektlagring.ladda_ner_fil(kalla_nyckel, lokal_cp)
                                objektlagring.ladda_upp_fil(lokal_cp, mal_nyckel, sha256=sha)
                            mal_man_nyckel = horisont_s3_nyckel(
                                kommun_id, cp_rid, HORISONT_MANIFEST_FIL, version=hor_s3_ver_skriv
                            )
                            _ladda_upp_json(
                                objektlagring,
                                mal_man_nyckel,
                                cp_man,
                                filnamn=HORISONT_MANIFEST_FIL,
                            )
                        finally:
                            shutil.rmtree(cp_tmp, ignore_errors=True)
            finally:
                if not konfig.behall_radata:
                    shutil.rmtree(fas2_rot, ignore_errors=True)
        else:
            for r in rutor:
                hor_per_ruta[r.namn] = (None, False)

        # -----------------------------------------------------------------
        # FAS 3: rutindex.json + K46 manifest.json (+ öppna tilläggslager) -> S3 & lokalt
        # -----------------------------------------------------------------
        skriv(f"Fas 3/3: Skriver rutindex.json och K46 manifest.json för {ref} ...")
        rut_poster: list[RutBatchPost] = []
        osakra_rutor: list[dict[str, Any]] = []
        underkanda_rutor: list[str] = []
        for r in rutor:
            rut_id = r.namn
            info = fas1_info[rut_id]
            post_hor_sha, hor_byggd = hor_per_ruta.get(rut_id, (None, False))
            post = RutBatchPost(
                rut_id=rut_id,
                bbox_3011=info["bbox_3011"],
                k1_sha256=str(info["k1_sha256"]),
                sankgraf_k2_sha256=info["sankgraf_k2_sha256"],
                horisont_sha256=post_hor_sha,
                har_nan_i_karna=bool(info["har_nan_i_karna"]),
                nan_andel_karna=float(info["nan_andel_karna"]),
                k1_byggd=bool(info["k1_byggd"]),
                sankgraf_byggd=bool(info["sankgraf_byggd"]),
                horisont_byggd=bool(hor_byggd),
                nmd_andrade_celler=int(info["nmd_andrade_celler"]),
                sankgraf_k2_fel=info["sankgraf_k2_fel"],
            )
            rut_poster.append(post)
            if post.har_nan_i_karna:
                osakra_rutor.append(
                    {
                        "ruta": rut_id,
                        "nan_andel": round(post.nan_andel_karna, 6),
                        "nan_procent": round(100.0 * post.nan_andel_karna, 2),
                    }
                )
            if not post.godkand_for_projekt:
                underkanda_rutor.append(rut_id)

        antal_underkanda_rutor = len(underkanda_rutor)
        antal_godkanda_rutor = len(rut_poster) - antal_underkanda_rutor
        grind_godkand = antal_godkanda_rutor > 0

        if osakra_rutor:
            varningar.append(
                f"{len(osakra_rutor)} av {len(rut_poster)} rutor har partiella höjdluckor (NaN) "
                "och visas med rött osäkerhetsraster utan att höjder gissas."
            )
        if underkanda_rutor:
            varningar.append(
                f"{antal_underkanda_rutor} av {len(rut_poster)} rutor har >= 50 % NaN och "
                f"blockeras per ruta vid projektskapande ({', '.join(underkanda_rutor[:5])}); "
                f"{antal_godkanda_rutor} rutor är godkända."
            )

        s3_lager_versioner: dict[str, str] = {}
        if k1_s3_ver is not None:
            s3_lager_versioner["k1"] = k1_s3_ver
        if konfig.bygg_sankgraf and sg_s3_ver is not None:
            s3_lager_versioner["sankgraf_k2"] = sg_s3_ver
        if konfig.bygg_horisont and hor_s3_ver_slut is not None:
            s3_lager_versioner["horisont"] = hor_s3_ver_slut

        rutindex_payload: dict[str, Any] = {
            "kontrakt": KONTRAKT_RUTINDEX,
            "kommun": kommun_id,
            "epsg": 3011,
            "rutstorlek_m": float(konfig.rutstorlek_m),
            "s3_prefix": s3_prefix,
            **({"s3_lager_versioner": s3_lager_versioner} if s3_lager_versioner else {}),
            "rutor": {p.rut_id: p.till_rutindex_dict() for p in rut_poster},
        }
        vmapp = versionsmapp(geo_rot, geografi_id, konfig.version)
        vmapp.mkdir(parents=True, exist_ok=True)
        rutindex_fil = vmapp / RUTINDEX_FIL
        rutindex_sha = _skriv_json_atomiskt(rutindex_fil, rutindex_payload)

        # Valfria öppna tilläggslager (NMD, VMI, skyddad_natur, vader_luft, gator, trafik)
        eff_stads_trafik_fil = konfig.trafik_fil
        if eff_stads_trafik_fil is None and konfig.trafik_fran_baskarta:
            eff_stads_trafik_fil, _ = _los_kommun_referens_trafik_fil(
                kommun, konfig_rot=konfig.kommun_rot
            )
        gator_fil: Path | None = kallkontext.get("gator_fil") if kallkontext is not None else None
        ska_losa_gator = (
            k1_fran_filpaket
            or konfig.trafik_fran_baskarta
            or (eff_stads_trafik_fil is not None and Path(eff_stads_trafik_fil).suffix.lower() == ".csv")
        )
        if kallkontext is None and gator_fil is None and ska_losa_gator:
            gator_fil = _los_gator_gpkg_fil(
                kommun,
                extent_3011=extent_3011,
                rutstorlek_m=float(konfig.rutstorlek_m),
                cache=geo_rot / "_filcache",
                ut_fil=bygge_kontext_mapp / "extra_lager" / "gator.gpkg",
                filhamtare=filhamtare,
                hamta_bytes=hamta_bytes,
                skriv=skriv,
                varningar=varningar,
            )

        extra_lager, extra_kallor = _bygg_extra_oppna_lager(
            kommun=kommun,
            konfig=konfig,
            geo_rot=geo_rot,
            bygge=bygge_kontext_mapp / "extra_lager",
            karna_3011=karna_3011,
            extent_3011=extent_3011,
            nmd_fil=eff_nmd_fil,
            gator_fil=gator_fil,
            varningar=varningar,
            skriv=skriv,
            vader_hamtare=vader_hamtare,
            luft_hamtare=luft_hamtare,
            skyddad_natur_hamtare=skyddad_natur_hamtare,
            skogsstyrelsen_hamtare=skogsstyrelsen_hamtare,
            vmi_hamtare=vmi_hamtare,
        )

        fk = kommun.filpaket
        hojd_lic = (
            fk.hojdmodell.licens
            if (fk is not None and fk.hojdmodell is not None)
            else kommun.lantmateriet.licens
        )
        bygg_lic = (
            fk.baskarta.licens
            if (fk is not None and fk.baskarta is not None)
            else kommun.byggnader.licens
        )
        licens = _strangaste_licens([hojd_lic, bygg_lic])
        max_nan = max((p.nan_andel_karna for p in rut_poster), default=0.0)
        antal_sg = sum(1 for p in rut_poster if p.sankgraf_k2_sha256 is not None)
        antal_hor = sum(1 for p in rut_poster if p.horisont_sha256 is not None)

        if konfig.tillat_horisont_vid_dem_diff and hor_dem_diff_rutor > 0 and prior_ver is not None:
            varningar.append(
                f"Horisont (K={azimutriktningar}) återanvändes från {geografi_id}@{prior_ver} "
                f"för {hor_dem_diff_rutor} rutor trots uppdaterad markmodell (t.ex. vatten-/brojustering)."
            )
        hor_plats = (
            next(iter(ateranvanda_platser))
            if (hor_byggda == 0 and len(ateranvanda_platser) == 1)
            else plats
        )
        manifest: dict[str, Any] = {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": geografi_id,
            "version": konfig.version,
            "status": STATUS_PUBLICERAD,
            "namn": geografi_namn,
            "kommun": kommun_id,
            "koordinater": {
                "publicering_epsg": kommun.publicering_epsg,
                "intern_epsg": 3011,
                "skalfel_langd_procent": skalfel_langd_pct,
                "skalfel_yta_procent": skalfel_yta_pct,
            },
            "karna_3011": [float(v) for v in karna_3011],
            "gransen_3011": [float(v) for v in extent_3011],
            "buffert": {
                "dagsljus_paverkansradie_m": round(radie_m, 1),
                "skyfall_tillrinning_krav_m": 0.0,
                "vald_m": 0,
                "max_m": float(gdef.max_buffert_m) if gdef is not None else 1500.0,
                "tillrinning_nar_kanten": False,
            },
            "parametrar": {
                "hojd_max_m": hojd_max_m,
                "h_min_grader": h_min_grader,
                "upplosning_m": upplosning_m,
                "dagsljus_cellstorlek_m": dagsljus_cell_m,
                "dagsljus_azimutriktningar": azimutriktningar,
                "ruta_storlek_m": float(konfig.rutstorlek_m),
                "byggnadskalla": kommun.byggnader.kalla,
                "hojdkalla": kommun.hojd.kalla,
                "villkor_kontrollerade": True,
                "lagring": "s3",
            },
            "lager": {
                "k1_rutnat": {
                    "lagring": "s3",
                    "kommun": kommun_id,
                    "s3_prefix": s3_prefix,
                    "rutindex_fil": RUTINDEX_FIL,
                    "rutindex_sha256": rutindex_sha,
                    "sha256": rutindex_sha,
                    "antal_rutor": len(rut_poster),
                    "rutor": [p.rut_id for p in rut_poster],
                },
                **extra_lager,
            },
            "forberakningar": {
                "tillrinning": {
                    "metod": "stadsgeografi_rutnat",
                    "cell_m": float(gdef.tillrinning_cell_m) if gdef is not None else float(upplosning_m),
                    "yta_m2": round(
                        (extent_3011[2] - extent_3011[0]) * (extent_3011[3] - extent_3011[1]), 1
                    ),
                    "antal_rutor": len(rut_poster),
                    "krav_buffert_m": 0.0,
                    "nar_kanten": False,
                },
                "hojdmodell_kvalitet": {
                    "max_nan_andel": round(max_nan, 6),
                    "antal_osakra_rutor": len(osakra_rutor),
                    "osakra_rutor": osakra_rutor,
                },
                "sankgraf": {
                    "forberaknad": antal_sg > 0,
                    "lagring": "s3",
                    "antal_rutor": antal_sg,
                    "antal_felade": len(sankgraf_fel_per_ruta),
                    "felade_rutor": dict(sorted(sankgraf_fel_per_ruta.items())),
                    "persistens_faktor": konfig.persistens_faktor,
                },
                "horisont": {
                    "forberaknad": antal_hor > 0,
                    "lagring": "s3",
                    "antal_rutor": antal_hor,
                    "azimutriktningar": azimutriktningar,
                    "hojd_max_m": hojd_max_m,
                    "h_min_grader": h_min_grader,
                    "cellstorlek_m": dagsljus_cell_m,
                    "berakningsplats": hor_plats,
                    **(
                        {"horisont_fran_version": prior_ver}
                        if prior_ver is not None
                        else {}
                    ),
                    **(
                        {
                            "horisont_ateranvand_vid_dem_diff": True,
                            "horisont_dem_diff_rutor": hor_dem_diff_rutor,
                        }
                        if (konfig.tillat_horisont_vid_dem_diff and hor_dem_diff_rutor > 0)
                        else {}
                    ),
                },
            },
            "flaggor": {
                "hojdmodell_hog_nan": max_nan >= MAX_TILLATEN_KARNA_NAN_ANDEL,
                "kvalitetsgrind_godkand": grind_godkand,
            },
            "kvalitetsgrind": {
                "godkand": grind_godkand,
                "per_ruta": True,
                "antal_rutor": len(rut_poster),
                "antal_godkanda_rutor": antal_godkanda_rutor,
                "antal_underkanda_rutor": antal_underkanda_rutor,
                "underkanda_rutor": underkanda_rutor,
                "osakra_rutor": osakra_rutor,
                "katastrofala_rutor": underkanda_rutor,
            },
            "kallor": {
                "hojd": {
                    "kalla": kommun.hojd.kalla,
                    "licens": hojd_lic,
                    "anmarkning": (
                        fk.hojdmodell.licens_anmarkning
                        if (fk is not None and fk.hojdmodell is not None)
                        else kommun.lantmateriet.licens_anmarkning
                    ),
                },
                "byggnader": {
                    "kalla": kommun.byggnader.kalla,
                    "licens": bygg_lic,
                    "anmarkning": (
                        fk.baskarta.licens_anmarkning
                        if (fk is not None and fk.baskarta is not None)
                        else kommun.byggnader.licens_anmarkning
                    ),
                },
                **extra_kallor,
            },
            "motivering_karna": motivering,
            "oppen_for_mcp": True,
            "varningar": varningar,
        }
        manifest_fil, manifest_sha = skriv_manifest(geo_rot, manifest)
        oppenhet_fil = skriv_oppenhet_toml(
            vmapp,
            oppen=True,
            licens=licens,
            kalla=f"Härlett ur öppna geodata för {kommun.namn} (S3-stadsgeografi).",
            anledning="Verifierat öppen kommun (K38) och öppna källor förberäknade till S3.",
        )
        oppenhet_sha = sha256_fil(oppenhet_fil)
        arkivera_publicerade_versioner(geo_rot, geografi_id, utom_version=konfig.version)

        # Ladda upp extra _lager/<sha>/ + oppenhet.toml + rutindex.json + manifest.json till S3
        try:
            for lager_namn, lager_post in sorted(manifest["lager"].items()):
                if lager_namn == "k1_rutnat":
                    continue
                if not isinstance(lager_post, Mapping) or "sha256" not in lager_post:
                    continue
                _ladda_upp_extra_lager_till_s3(
                    objektlagring,
                    kommun_id=kommun_id,
                    geo_rot=geo_rot,
                    lager_namn=lager_namn,
                    lager_post=lager_post,
                )
            objektlagring.ladda_upp_fil(
                oppenhet_fil,
                f"geografi/{kommun_id}/manifest/{geografi_id}/{konfig.version}/oppenhet.toml",
                sha256=oppenhet_sha,
            )
            objektlagring.ladda_upp_fil(
                rutindex_fil,
                f"geografi/{kommun_id}/rutindex.json",
                sha256=rutindex_sha,
            )
            objektlagring.ladda_upp_fil(
                rutindex_fil,
                f"geografi/{kommun_id}/manifest/{geografi_id}/{konfig.version}/{RUTINDEX_FIL}",
                sha256=rutindex_sha,
            )
            objektlagring.ladda_upp_fil(
                manifest_fil,
                f"geografi/{kommun_id}/manifest/{geografi_id}/{konfig.version}/{MANIFEST_NAMN}",
                sha256=manifest_sha,
            )
        except ObjektLagringFel as exc:
            raise StadsbatchFel(f"Kunde inte ladda upp manifestpaketet till objektlagringen: {exc}") from exc

        skriv(
            f"Klart {ref}: {len(rut_poster)} rutor "
            f"(K1 {k1_byggda} byggda / {k1_hoppade} hoppade, "
            f"sänkgraf {sg_byggda} / {sg_hoppade}"
            + (f" / {len(sankgraf_fel_per_ruta)} fel" if sankgraf_fel_per_ruta else "")
            + f", horisont {hor_byggda} / {hor_hoppade}), "
            f"rutindex {rutindex_sha[:12]}, manifest {manifest_sha[:12]}."
        )
        return StadsbatchResultat(
            ref=ref,
            kommun=kommun_id,
            geografi_id=geografi_id,
            version=konfig.version,
            s3_prefix=s3_prefix,
            torrkor=False,
            berakningsplats=plats,
            antal_rutor=len(rut_poster),
            k1_byggda=k1_byggda,
            k1_hoppade=k1_hoppade,
            sankgraf_byggda=sg_byggda,
            sankgraf_hoppade=sg_hoppade,
            horisont_byggda=hor_byggda,
            horisont_hoppade=hor_hoppade,
            rutindex_fil=rutindex_fil,
            rutindex_sha256=rutindex_sha,
            manifest_fil=manifest_fil,
            manifest_sha256=manifest_sha,
            rutor=tuple(rut_poster),
            varningar=tuple(varningar),
            sankgraf_felade=len(sankgraf_fel_per_ruta),
            sankgraf_fel=tuple(sorted(sankgraf_fel_per_ruta.items())),
        )
    finally:
        if not konfig.behall_radata:
            shutil.rmtree(bygge_kontext_mapp, ignore_errors=True)


__all__ = [
    "KONTRAKT_RUTINDEX",
    "KONTRAKT_S3_LAGER",
    "LAGER_FILER_FIL",
    "RUTINDEX_FIL",
    "STANDARD_FAS2_MAX_CACHE_RUTOR",
    "RutBatchPost",
    "StadsbatchFel",
    "StadsbatchK38Nekad",
    "StadsbatchKonfig",
    "StadsbatchResultat",
    "generera_stadsrutor",
    "kor_stadsbatch",
    "validera_oppen_kommun",
]
