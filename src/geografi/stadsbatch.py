# ruff: noqa: E501
"""Återupptagbar tvåfas stadsgeografi-byggare (`K1 v2` + `sankgraf_k2` + GPU/CPU `horisont` -> S3).

Bygger och laddar upp en sammanhängande öppen stadsgeografi (t.ex. `goteborg-centrum`, 5 × 5 km = 100 rutor)
rut-för-rut med konstant minnes- och diskfotavtryck:

- **K38 fail-closed:** Vägrar alltid kommuner som inte är verifierat öppna (`dataklass == "oppen"`,
  ej stängd/lokal baskarta) och läcker aldrig stängda kommuners namn eller sökvägar.
- **Fas 1 (`K1 v2` + inbränd NMD + Rust `sankgraf_k2`):** För varje `500 × 500 m`-ruta som saknas
  eller har ändrad SHA-256 i S3 byggs K1 v2 (med inbränd NMD-grönyta `4/5/7` utan att röra byggnad `9`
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
    _sammanfatta_vmi_fil,
    berakna_horisont_for_ruta,
    brann_in_nmd_i_ruta_markslag,
)
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    MANIFEST_NAMN,
    STANDARD_GEOROT,
    STATUS_PUBLICERAD,
    GeografiFel,
    arkivera_publicerade_versioner,
    skriv_manifest,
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
RUTINDEX_FIL = "rutindex.json"
_VERSION_RE = re.compile(r"^v[1-9][0-9]*$")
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

    def till_rutindex_dict(self) -> dict[str, Any]:
        """Returnerar exakt rutpost enligt kontraktet `floden-rutindex/v1`."""
        return {
            "bbox_3011": [float(v) for v in self.bbox_3011],
            "k1_sha256": self.k1_sha256,
            "sankgraf_k2_sha256": self.sankgraf_k2_sha256,
            "horisont_sha256": self.horisont_sha256,
            "har_nan_i_karna": bool(self.har_nan_i_karna),
            "nan_andel_karna": round(float(self.nan_andel_karna), 6),
        }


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
    nyckel_fn: Callable[[str, str, str], str],
) -> bool:
    if not sha_per_fil:
        return False
    return all(objektlagring.finns(nyckel_fn(kommun_id, rut_id, fil)) for fil in sha_per_fil)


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
) -> Path:
    """Laddar ner en K1-rutas filer från S3 med SHA-256-verifiering mot `k1_manifest.json`."""
    manifest_nyckel = k1_s3_nyckel(kommun_id, rut_id, K1_MANIFEST_FIL)
    fjarr, sha_per_fil = _las_fjarr_k1_manifest(objektlagring, manifest_nyckel)
    if fjarr is None or not sha_per_fil:
        raise StadsbatchFel(f"K1-manifest saknas i objektlagringen för {kommun_id}/{rut_id}.")
    mal_mapp.mkdir(parents=True, exist_ok=True)
    for filnamn, forvantad_sha in sorted(sha_per_fil.items()):
        if filnamn not in K1_TILLATNA_FILER:
            continue
        if fil_filter is not None and filnamn not in fil_filter:
            continue
        nyckel = k1_s3_nyckel(kommun_id, rut_id, filnamn)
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


def _bygg_k1_kallkontext(
    kommun: KommunKonfig,
    konfig: StadsbatchKonfig,
    *,
    extent: tuple[float, float, float, float],
    cache: Path,
    bygge: Path,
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
    from kommuner.filkallor import hamta_baskarta, hamta_hojdmodell, hamta_nmd
    from kommuner.vattenytor import las_barriarlinjer, las_strandlinjer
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

        if vb is not None and vb.gator and konfig.trafik_fran_baskarta:
            try:
                gator_fil, _, v_gat = gator_till_gpkg(
                    [q.fil for q in bpaket],
                    regler=vb.gator,
                    bbox_publicering=wfs_bbox,
                    epsg_publicering=fk.baskarta.epsg,
                    ut=bygge / "gator.gpkg",
                )
                varningar.extend(x for x in v_gat if x not in varningar)
            except Exception as exc:  # noqa: BLE001
                varningar.append(f"Gator ur baskartan kunde inte läsas ({exc}).")

    eff_nmd_fil = konfig.nmd_fil
    if eff_nmd_fil is None and fk.nmd is not None:
        nmd_urlar = fk.nmd.urlar
        mock_saknar_nmd = (
            filhamtare is not None
            and hasattr(filhamtare, "filer")
            and isinstance(filhamtare.filer, Mapping)
            and bool(nmd_urlar)
            and nmd_urlar[0] not in filhamtare.filer
        )
        if not mock_saknar_nmd:
            try:
                eff_nmd_fil, _ = hamta_nmd(
                    kommun, cache, hamtare=filhamtare, hamta_bytes=hamta_bytes, skriv=skriv
                )
            except (KommunKallaFel, OSError, KeyError) as exc:
                varningar.append(f"NMD (CC0) kunde inte hämtas ({exc}); fortsätter utan NMD.")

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
        "vatten_marginal_m": float(fk.baskarta.vatten.marginal_m) if (fk.baskarta and fk.baskarta.vatten) else 0.2,
        "vatten_max_avstand_m": float(fk.baskarta.vatten.max_avstand_m) if (fk.baskarta and fk.baskarta.vatten) else 2.0,
        "trad_punkter": trad_punkter,
        "trad_kronradie_m": trad_kronradie_m,
        "trad_hojd_m": trad_hojd_m,
        "nmd_fil": eff_nmd_fil,
        "gator_fil": gator_fil,
    }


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
    if strandlinjer:
        vatten_lista = vattenytor_for_rutor(
            [(ruta, z_ra)],
            strandlinjer,
            marginal_m=float(kontext["vatten_marginal_m"]),
            max_avstand_m=float(kontext["vatten_max_avstand_m"]),
            barriar_linjer=kontext["barriarlinjer"],
            nmd_per_ruta=[nmd_arr] if nmd_fil is not None else None,
        )
        if vatten_lista:
            vmask, vniva = vatten_lista[0]
            if vmask.any():
                z_ra = np.array(z_ra, dtype=np.float32, copy=True)
                z_ra[vmask] = vniva[vmask]
                if slag_grund is None:
                    slag_grund = np.where(vmask, VATTEN, HARDGJORT).astype(np.uint8)
                else:
                    slag_grund = slag_grund.copy()
                    slag_grund[vmask] = VATTEN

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
        byggnadshojd_fran_laser=False,
        extra_kallor=kallor,
        markslag_grund=slag_grund,
        vegetation_hojd_m=veg_hojd,
        vegetation_upplosning_m=veg_px,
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

    # 4. Trafik (öppen kommunal trafikfil eller gator.gpkg utan påhittat ÅDT)
    if konfig.trafik_fil is not None or (konfig.trafik_fran_baskarta and gator_fil is not None):
        from data_inlasning.trafikverket import las_kommunal_trafik_fil, las_lastkajen_trafik_gpkg
        from geografi.trafik_lager import bygg_trafik_lager

        trafik_lankar: list[Any] = []
        trafik_kalla_delar: list[str] = []
        if konfig.trafik_fil is not None:
            tf = Path(konfig.trafik_fil)
            try:
                if tf.suffix.lower() == ".csv":
                    bas = _lankar_fran_gator_gpkg(gator_fil, extent_3011) if gator_fil is not None and gator_fil.is_file() else None
                    trafik_lankar = las_kommunal_trafik_fil(
                        tf,
                        vagnat_lankar=bas if bas else None,
                        bbox_3011=extent_3011,
                        kall_epsg=kommun.publicering_epsg,
                    )
                else:
                    trafik_lankar = las_lastkajen_trafik_gpkg(
                        tf, bbox_3011=extent_3011, kall_epsg=kommun.publicering_epsg
                    )
                trafik_kalla_delar.append(f"Trafikfil ({tf.name})")
            except (DataInlasningFel, OSError) as exc:
                _varn(f"Trafikfilen '{tf.name}' kunde inte läsas ({exc}).")
        elif konfig.trafik_fran_baskarta and gator_fil is not None and gator_fil.is_file():
            try:
                trafik_lankar = _lankar_fran_gator_gpkg(gator_fil, extent_3011)
                trafik_kalla_delar.append(f"{kommun.namn} baskarta (gator.gpkg, utan ÅDT)")
            except Exception as exc:  # noqa: BLE001
                _varn(f"Kunde inte bygga väglänkar ur gator.gpkg ({exc}).")

        if trafik_lankar:
            t_lager, t_kalla, t_varn = bygg_trafik_lager(
                geo_rot,
                bygge,
                karna_3011,
                lankar=trafik_lankar,
                kalla_beskrivning=" + ".join(trafik_kalla_delar) or "Trafikunderlag",
                licens="CC0-1.0",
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
    from sankgraf.typer import skriv_sankgraf_k2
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
        eff_nmd_fil: Path | None = konfig.nmd_fil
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
                    extent=extent_3011,
                    cache=geo_rot / "_filcache",
                    bygge=bygge_kontext_mapp / "kallor",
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
        skriv(f"Fas 1/3: K1 v2 + Rust sankgraf_k2 för {len(rutor)} rutor ({ref}) ...")
        fas1_info: dict[str, dict[str, Any]] = {}
        k1_byggda = 0
        k1_hoppade = 0
        sg_byggda = 0
        sg_hoppade = 0

        for idx, ruta in enumerate(rutor, start=1):
            rut_id = _validera_segment_strikt(ruta.namn, "rut_id")
            k1_man_nyckel = k1_s3_nyckel(kommun_id, rut_id, K1_MANIFEST_FIL)
            fjarr_k1, fjarr_k1_sha = _las_fjarr_k1_manifest(objektlagring, k1_man_nyckel)
            fjarr_k1_giltig = (
                fjarr_k1 is not None
                and "mark.tif" in fjarr_k1_sha
                and _alla_manifestfiler_finns(objektlagring, kommun_id, rut_id, fjarr_k1_sha, k1_s3_nyckel)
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

                    if eff_nmd_fil is not None and eff_nmd_fil.is_file():
                        nmd_andrade = brann_in_nmd_i_ruta_markslag(lokal_k1_mapp, eff_nmd_fil)

                    lokala_k1 = _samla_tillatna_filer(lokal_k1_mapp, K1_TILLATNA_FILER, rut_id=rut_id)
                    if "mark.tif" not in {f for f, _, _, _ in lokala_k1}:
                        raise StadsbatchFel(f"K1-rutan {rut_id} saknar obligatorisk fil 'mark.tif'.")

                    har_nan, nan_andel = _mat_nan_i_ruta(lokal_k1_mapp)
                    for filnamn, lokal_fil, sha, _ in lokala_k1:
                        nyckel = k1_s3_nyckel(kommun_id, rut_id, filnamn)
                        if fjarr_k1_sha.get(filnamn) == sha and objektlagring.finns(nyckel):
                            continue
                        objektlagring.ladda_upp_fil(lokal_fil, nyckel, sha256=sha)

                    k1_filer_poster = [
                        {"fil": namn, "sha256": sha, "storlek_byte": storlek}
                        for namn, _, sha, storlek in lokala_k1
                    ]
                    k1_sha = _trad_hash_fran_filer(k1_filer_poster)
                    k1_manifest: dict[str, Any] = {
                        "kontrakt": K1_MANIFEST_KONTRAKT,
                        "dataklass": "oppen",
                        "kommun": kommun_id,
                        "rut_id": rut_id,
                        "geografi_ref": ref,
                        "k1_sha256": k1_sha,
                        "har_nan_i_karna": har_nan,
                        "nan_andel_karna": nan_andel,
                        **({"nmd_sha256": nmd_sha} if nmd_sha is not None else {}),
                        "filer": k1_filer_poster,
                    }
                    _ladda_upp_json(objektlagring, k1_man_nyckel, k1_manifest, filnamn=K1_MANIFEST_FIL)
                    k1_byggd = True
                    k1_byggda += 1

                # Rust sankgraf_k2 för rutan (återupptagbar via SHA-256)
                sg_sha: str | None = None
                sg_byggd = False
                if konfig.bygg_sankgraf:
                    sg_man_nyckel = sankgraf_k2_s3_nyckel(kommun_id, rut_id, SANKGRAF_K2_MANIFEST_FIL)
                    fjarr_sg, fjarr_sg_sha = _las_fjarr_k1_manifest(objektlagring, sg_man_nyckel)
                    fjarr_sg_giltig = (
                        fjarr_sg is not None
                        and "sankgraf.json" in fjarr_sg_sha
                        and fjarr_sg.get("k1_sha256") == k1_sha
                        and fjarr_sg.get("persistens_faktor") == konfig.persistens_faktor
                        and _alla_manifestfiler_finns(
                            objektlagring, kommun_id, rut_id, fjarr_sg_sha, sankgraf_k2_s3_nyckel
                        )
                    )
                    if fjarr_sg_giltig and fjarr_sg is not None:
                        sg_sha = _trad_hash_fran_filer(fjarr_sg.get("filer", []))
                        sg_hoppade += 1
                    else:
                        if lokal_k1_mapp is None:
                            lokal_k1_mapp = _ladda_ner_k1_ruta_fran_s3(
                                objektlagring, kommun_id, rut_id, rut_tmp / "k1_dl" / rut_id
                            )
                        filer_map = k1_filer(lokal_k1_mapp)
                        k1_data = las_k1(filer_map)
                        graf = bygg_graf(k1_data, konfig.persistens_faktor)
                        sg_ut = rut_tmp / "sankgraf_k2" / rut_id
                        skriv_sankgraf_k2(graf, sg_ut, start="1970-01-01T00:00:00Z")

                        lokala_sg = _samla_tillatna_filer(
                            sg_ut, SANKGRAF_K2_TILLATNA_FILER, rut_id=rut_id
                        )
                        for filnamn, lokal_fil, sha, _ in lokala_sg:
                            nyckel = sankgraf_k2_s3_nyckel(kommun_id, rut_id, filnamn)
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
                            "antal_noder": len(graf.noder),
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
                    "sankgraf_k2_sha256": sg_sha,
                    "har_nan_i_karna": har_nan,
                    "nan_andel_karna": nan_andel,
                    "k1_byggd": k1_byggd,
                    "sankgraf_byggd": sg_byggd,
                    "nmd_andrade_celler": nmd_andrade,
                }
                if idx == 1 or idx % 10 == 0 or idx == len(rutor):
                    skriv(
                        f"  Fas 1 [{idx}/{len(rutor)}] {rut_id}: "
                        f"k1={'byggd' if k1_byggd else 'hoppad'}, "
                        f"sankgraf={'byggd' if sg_byggd else ('hoppad' if konfig.bygg_sankgraf else 'av')}"
                    )
            finally:
                if not konfig.behall_radata:
                    shutil.rmtree(rut_tmp, ignore_errors=True)

        # -----------------------------------------------------------------
        # FAS 2: Horisont (GPU/CPU) per ruta -> S3 (laddar bara grannar ±radie_m)
        # -----------------------------------------------------------------
        hor_byggda = 0
        hor_hoppade = 0
        hor_per_ruta: dict[str, tuple[str | None, bool]] = {}

        if konfig.bygg_horisont:
            skriv(
                f"Fas 2/3: Horisont (K={azimutriktningar}, radie={radie_m:.0f} m, {plats}) "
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
            for idx, rut_id in enumerate(alla_ids, start=1):
                info = fas1_info[rut_id]
                e0, n0, e1, n1 = info["bbox_3011"]
                grann_ids = [
                    gid
                    for gid in alla_ids
                    if gid != rut_id
                    and fas1_info[gid]["bbox_3011"][2] >= e0 - radie_m
                    and fas1_info[gid]["bbox_3011"][0] <= e1 + radie_m
                    and fas1_info[gid]["bbox_3011"][3] >= n0 - radie_m
                    and fas1_info[gid]["bbox_3011"][1] <= n1 + radie_m
                ]
                forvantad_grann_sha = {
                    tid: str(fas1_info[tid]["k1_sha256"]) for tid in sorted((rut_id, *grann_ids))
                }
                hor_man_nyckel = horisont_s3_nyckel(kommun_id, rut_id, HORISONT_MANIFEST_FIL)
                fjarr_hor, fjarr_hor_sha = _las_fjarr_k1_manifest(objektlagring, hor_man_nyckel)
                fjarr_hor_giltig = (
                    fjarr_hor is not None
                    and "horisont.npz" in fjarr_hor_sha
                    and "horisont.json" in fjarr_hor_sha
                    and fjarr_hor.get("k1_sha256") == info["k1_sha256"]
                    and fjarr_hor.get("k1_grannar_sha256") == forvantad_grann_sha
                    and fjarr_hor.get("azimutriktningar") == azimutriktningar
                    and float(fjarr_hor.get("hojd_max_m", -1.0)) == hojd_max_m
                    and float(fjarr_hor.get("h_min_grader", -1.0)) == h_min_grader
                    and float(fjarr_hor.get("cellstorlek_m", -1.0)) == dagsljus_cell_m
                    and str(fjarr_hor.get("omsampling", "")) == konfig.omsampling
                    and bool(fjarr_hor.get("vegetation", False)) == bool(konfig.vegetation)
                    and _alla_manifestfiler_finns(
                        objektlagring, kommun_id, rut_id, fjarr_hor_sha, horisont_s3_nyckel
                    )
                )
                if fjarr_hor_giltig and fjarr_hor is not None:
                    hor_sha = _trad_hash_fran_filer(fjarr_hor.get("filer", []))
                    hor_per_ruta[rut_id] = (hor_sha, False)
                    hor_hoppade += 1
                    continue

                hor_tmp = Path(tempfile.mkdtemp(prefix=f"floden_sb_f2_{rut_id}_"))
                try:
                    k1_dl_rot = hor_tmp / "k1"
                    egen_mapp = _ladda_ner_k1_ruta_fran_s3(
                        objektlagring,
                        kommun_id,
                        rut_id,
                        k1_dl_rot / rut_id,
                        fil_filter=k1_fil_filter,
                    )
                    egen_ref = _EnkelRutRef(
                        ruta_id=rut_id, mapp=egen_mapp, bbox_3011=info["bbox_3011"]
                    )
                    grann_refs: list[_EnkelRutRef] = []
                    for gid in grann_ids:
                        gmapp = _ladda_ner_k1_ruta_fran_s3(
                            objektlagring,
                            kommun_id,
                            gid,
                            k1_dl_rot / gid,
                            fil_filter=k1_fil_filter,
                        )
                        grann_refs.append(
                            _EnkelRutRef(
                                ruta_id=gid, mapp=gmapp, bbox_3011=fas1_info[gid]["bbox_3011"]
                            )
                        )

                    hor_ut = hor_tmp / "horisont" / rut_id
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
                        nyckel = horisont_s3_nyckel(kommun_id, rut_id, filnamn)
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
                    if idx == 1 or idx % 10 == 0 or idx == len(alla_ids):
                        skriv(
                            f"  Fas 2 [{idx}/{len(alla_ids)}] {rut_id}: horisont byggd "
                            f"({len(grann_refs)} grannar, {plats})"
                        )
                finally:
                    if not konfig.behall_radata:
                        shutil.rmtree(hor_tmp, ignore_errors=True)
        else:
            for r in rutor:
                hor_per_ruta[r.namn] = (None, False)

        # -----------------------------------------------------------------
        # FAS 3: rutindex.json + K46 manifest.json (+ öppna tilläggslager) -> S3 & lokalt
        # -----------------------------------------------------------------
        skriv(f"Fas 3/3: Skriver rutindex.json och K46 manifest.json för {ref} ...")
        rut_poster: list[RutBatchPost] = []
        osakra_rutor: list[dict[str, Any]] = []
        katastrofala_rutor: list[str] = []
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
                if post.nan_andel_karna >= MAX_TILLATEN_KARNA_NAN_ANDEL:
                    katastrofala_rutor.append(rut_id)

        if osakra_rutor:
            varningar.append(
                f"{len(osakra_rutor)} av {len(rut_poster)} rutor har partiella höjdluckor (NaN) "
                "och visas med rött osäkerhetsraster utan att höjder gissas."
            )

        rutindex_payload: dict[str, Any] = {
            "kontrakt": KONTRAKT_RUTINDEX,
            "kommun": kommun_id,
            "epsg": 3011,
            "rutstorlek_m": float(konfig.rutstorlek_m),
            "s3_prefix": s3_prefix,
            "rutor": {p.rut_id: p.till_rutindex_dict() for p in rut_poster},
        }
        vmapp = versionsmapp(geo_rot, geografi_id, konfig.version)
        vmapp.mkdir(parents=True, exist_ok=True)
        rutindex_fil = vmapp / RUTINDEX_FIL
        rutindex_sha = _skriv_json_atomiskt(rutindex_fil, rutindex_payload)

        # Valfria öppna tilläggslager (NMD, VMI, skyddad_natur, vader_luft, trafik)
        gator_fil = kallkontext.get("gator_fil") if kallkontext is not None else None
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
                "hojdmodell_kvalitet": {
                    "max_nan_andel": round(max_nan, 6),
                    "antal_osakra_rutor": len(osakra_rutor),
                    "osakra_rutor": osakra_rutor,
                },
                "sankgraf": {
                    "forberaknad": antal_sg > 0,
                    "lagring": "s3",
                    "antal_rutor": antal_sg,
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
                    "berakningsplats": plats,
                },
            },
            "flaggor": {
                "hojdmodell_hog_nan": max_nan >= MAX_TILLATEN_KARNA_NAN_ANDEL,
                "kvalitetsgrind_godkand": len(katastrofala_rutor) == 0,
            },
            "kvalitetsgrind": {
                "godkand": len(katastrofala_rutor) == 0,
                "antal_rutor": len(rut_poster),
                "osakra_rutor": osakra_rutor,
                "katastrofala_rutor": katastrofala_rutor,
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
        skriv_oppenhet_toml(
            vmapp,
            oppen=True,
            licens=licens,
            kalla=f"Härlett ur öppna geodata för {kommun.namn} (S3-stadsgeografi).",
            anledning="Verifierat öppen kommun (K38) och öppna källor förberäknade till S3.",
        )
        arkivera_publicerade_versioner(geo_rot, geografi_id, utom_version=konfig.version)

        # Ladda upp rutindex.json + manifest.json till S3 (både versionsspecifikt och kanoniskt index)
        try:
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
            f"sänkgraf {sg_byggda} / {sg_hoppade}, "
            f"horisont {hor_byggda} / {hor_hoppade}), "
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
        )
    finally:
        if not konfig.behall_radata:
            shutil.rmtree(bygge_kontext_mapp, ignore_errors=True)


__all__ = [
    "KONTRAKT_RUTINDEX",
    "RUTINDEX_FIL",
    "RutBatchPost",
    "StadsbatchFel",
    "StadsbatchK38Nekad",
    "StadsbatchKonfig",
    "StadsbatchResultat",
    "generera_stadsrutor",
    "kor_stadsbatch",
    "validera_oppen_kommun",
]
