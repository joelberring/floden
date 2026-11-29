# ruff: noqa: E501
"""K38 fail-closed hämtning och registrering av Colab-byggd S3-stadsgeografi (P0-3).

Hämtar ett komplett stadsgeografi-manifestpaket från `ObjektLagring` (Hetzner S3 eller
`LokalLagring` i tester) till en ren lokal `geo_rot` (t.ex. på CX23-servern):

1. `geografi/{kommun}/manifest/{geografi_id}/{version}/manifest.json`
2. `geografi/{kommun}/manifest/{geografi_id}/{version}/oppenhet.toml` (K38 fail-closed)
3. `geografi/{kommun}/manifest/{geografi_id}/{version}/rutindex.json` (SHA-256 mot `manifest`)
4. För varje extra lokalt lager i `manifest["lager"]` (utom `k1_rutnat` och `lagring == "s3"`):
   `geografi/{kommun}/lager/{sha}/lager_filer.json` (`kontrakt == "floden-s3-lager/v1"`)
   samt varje listad fil till `<geo_rot>/_lager/{sha}/{rel_sokvag}` (atomiskt via tempkatalog,
   strikt path-traversal-validering, per-fil SHA-256 och hel-lager `trad_hash`).

Committar versionsmappen atomiskt till `<geo_rot>/<geografi_id>/<version>/`, verifierar med
`las_manifest(..., verifiera=True)` och sätter `status.json` till `"publicerad"` (om
`publicera=True`, samt arkiverar eventuella äldre publicerade versioner).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from floden_mcp.oppenhet import KANDA_OPPNA_LICENSER
from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import (
    ObjektLagring,
    ObjektLagringFel,
    las_lagring_konfig,
    skapa_lagring,
)
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    LAGERMAPP,
    MANIFEST_NAMN,
    STATUS_PUBLICERAD,
    GeografiFel,
    _skriv_status_sidofil,
    arkivera_publicerade_versioner,
    las_manifest,
    trad_filer,
    trad_hash,
    validera_geografi_id,
    versionsmapp,
)
from geografi.rutindex import (
    LAGRING_S3,
    RUTINDEX_FILNAMN,
    ar_s3_geografi,
    las_rutindex,
)
from geografi.s3_sync import (
    K38SyncNekad,
    S3SyncFel,
    _validera_segment_strikt,
)

KONTRAKT_S3_LAGER = "floden-s3-lager/v1"
LAGER_FILER_FILNAMN = "lager_filer.json"
_VERSION_RE = re.compile(r"^v[1-9][0-9]*$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_FILNAMN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
_LICENS_NORMALISERING = {
    "CC0": "CC0-1.0",
    "CC-0": "CC0-1.0",
}
_K38_HAMTA_NEKAD = (
    "Nekad (K38): S3-stadsgeografin uppfyller inte kraven för öppen hämtning "
    "(kräver oppen_for_mcp=true, giltig oppenhet.toml med öppen licens och öppen kommun/byggnadskälla)."
)


class S3HamtaFel(GeografiFel):
    """Fel vid hämtning, verifiering eller registrering av en S3-stadsgeografi."""


class K38HamtaNekad(S3HamtaFel, K38SyncNekad):
    """K38 fail-closed-avvisning vid försök att hämta icke-öppen stadsgeografi från S3."""


@dataclass(frozen=True)
class HamtaS3Resultat:
    """Resultat från `hamta_stadsgeografi_fran_s3`."""

    ref: str
    geografi_id: str
    version: str
    kommun: str
    manifest_fil: Path
    manifest_sha256: str
    rutindex_fil: Path
    rutindex_sha256: str
    oppenhet_fil: Path
    status: str
    antal_rutor: int
    hamtade_lager: tuple[str, ...]
    cache_traffade_lager: tuple[str, ...]
    arkiverade_versioner: tuple[str, ...]
    oppen_for_mcp: bool

    def till_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "geografi_id": self.geografi_id,
            "version": self.version,
            "kommun": self.kommun,
            "manifest_fil": str(self.manifest_fil),
            "manifest_sha256": self.manifest_sha256,
            "rutindex_fil": str(self.rutindex_fil),
            "rutindex_sha256": self.rutindex_sha256,
            "oppenhet_fil": str(self.oppenhet_fil),
            "status": self.status,
            "antal_rutor": self.antal_rutor,
            "hamtade_lager": list(self.hamtade_lager),
            "cache_traffade_lager": list(self.cache_traffade_lager),
            "arkiverade_versioner": list(self.arkiverade_versioner),
            "oppen_for_mcp": self.oppen_for_mcp,
        }


def _normalisera_spdx(licens: str) -> str:
    ren = licens.strip()
    return _LICENS_NORMALISERING.get(ren, ren)


def _validera_sha256(varde: Any, namn: str) -> str:
    if not isinstance(varde, str) or not _SHA256_RE.match(varde.strip()):
        raise S3HamtaFel(f"Ogiltig SHA-256 för {namn}.")
    return varde.strip().lower()


def _validera_rel_sokvag(varde: Any, lager_namn: str) -> str:
    """Strikt path-traversal-validering av relativ sökväg i `lager_filer.json`."""
    if not isinstance(varde, str) or not varde.strip():
        raise S3HamtaFel(f"Ogiltig rel_sokvag i lager_filer.json för '{lager_namn}'.")
    if "\x00" in varde or "\\" in varde:
        raise S3HamtaFel(
            f"Säkerhetsfel: ogiltiga tecken i rel_sokvag {varde!r} för '{lager_namn}'."
        )
    ren = varde.strip()
    if ren.startswith("/") or ren.endswith("/"):
        raise S3HamtaFel(
            f"Säkerhetsfel: absolut eller avslutande snedstreck i rel_sokvag {varde!r} för '{lager_namn}'."
        )
    segment = ren.split("/")
    for seg in segment:
        if not seg or seg in (".", "..") or seg.startswith(".") or not _FILNAMN_RE.match(seg):
            raise S3HamtaFel(
                f"Säkerhetsfel: otillåtet sökvägssegment {seg!r} i rel_sokvag {varde!r} för '{lager_namn}'."
            )
    return "/".join(segment)


def _validera_oppenhet_toml(fil: Path, *, sammanhang: str) -> tuple[bool, str]:
    """Fail-closed K38-validering av en hämtad `oppenhet.toml`."""
    if fil.is_symlink() or not fil.is_file():
        raise K38HamtaNekad(_K38_HAMTA_NEKAD)
    try:
        with fil.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise K38HamtaNekad(f"{_K38_HAMTA_NEKAD} (ogiltig oppenhet.toml i {sammanhang})") from exc
    if not isinstance(data, Mapping) or data.get("oppen") is not True:
        raise K38HamtaNekad(_K38_HAMTA_NEKAD)
    lic_raw = data.get("licens")
    if not isinstance(lic_raw, str) or not lic_raw.strip():
        raise K38HamtaNekad(_K38_HAMTA_NEKAD)
    lic = _normalisera_spdx(lic_raw)
    if lic not in KANDA_OPPNA_LICENSER:
        raise K38HamtaNekad(_K38_HAMTA_NEKAD)
    return True, lic


def _kontrollera_k38_kommun(kommun: str) -> None:
    """Nekar direkt om `kommun` finns i kommunkonfigurationen och inte är öppen (K38)."""
    from geografi.planera import bedom_kommun_dataklass
    from kommuner.konfig import KommunKonfigFel, las_kommun

    try:
        kfg = las_kommun(kommun)
    except KommunKonfigFel:
        return
    dataklass, stangd_baskarta, _, _ = bedom_kommun_dataklass(kfg)
    if dataklass != "oppen" or stangd_baskarta or kfg.byggnader.kalla == "lokal_fil":
        raise K38HamtaNekad(_K38_HAMTA_NEKAD)


def _kontrollera_k38_manifest(manifest: Mapping[str, Any]) -> None:
    if manifest.get("oppen_for_mcp") is not True:
        raise K38HamtaNekad(_K38_HAMTA_NEKAD)
    kallor = manifest.get("kallor")
    bygg = kallor.get("byggnader") if isinstance(kallor, Mapping) else None
    if isinstance(bygg, Mapping) and bool(bygg.get("stangd", False)):
        raise K38HamtaNekad(_K38_HAMTA_NEKAD)
    parametrar = manifest.get("parametrar")
    p_bygg = str(parametrar.get("byggnadskalla", "")).strip() if isinstance(parametrar, Mapping) else ""
    k_bygg = str(bygg.get("kalla", "")).strip() if isinstance(bygg, Mapping) else ""
    if p_bygg == "lokal_fil" or k_bygg == "lokal_fil":
        raise K38HamtaNekad(_K38_HAMTA_NEKAD)


def _ersatt_katalog_atomiskt(tmp_mapp: Path, mal_mapp: Path) -> None:
    """Ersätter `mal_mapp` med `tmp_mapp` atomiskt med återställning vid fel."""
    gammal: Path | None = None
    if mal_mapp.exists() or mal_mapp.is_symlink():
        gammal = mal_mapp.parent / f".floden_old_{mal_mapp.name}_{os.getpid()}_{threading.get_ident()}"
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


def _hamta_extra_lager(
    *,
    objektlagring: ObjektLagring,
    kommun: str,
    lager_namn: str,
    forvantad_sha: str,
    lager_rot: Path,
) -> bool:
    """Hämtar och SHA-256-verifierar ett extra `_lager/<sha>/` via `floden-s3-lager/v1`.

    Returnerar `True` om lagret laddades ned från S3, `False` vid lokal cacheträff.
    """
    mal_mapp = lager_rot / forvantad_sha
    if mal_mapp.is_symlink():
        raise S3HamtaFel(f"Säkerhetsfel: lagermappen för '{lager_namn}' får inte vara en symlänk.")
    if mal_mapp.is_dir():
        try:
            bef_filer = trad_filer(mal_mapp)
            if bef_filer and trad_hash(bef_filer).lower() == forvantad_sha:
                opp_bef = mal_mapp / "oppenhet.toml"
                if opp_bef.is_file():
                    _validera_oppenhet_toml(opp_bef, sammanhang=f"lager.{lager_namn}")
                    return False
        except K38HamtaNekad:
            raise
        except OSError:
            pass

    lager_rot.mkdir(parents=True, exist_ok=True)
    tmp_mapp = Path(tempfile.mkdtemp(prefix=f".floden_dl_lager_{lager_namn}_", dir=str(lager_rot)))
    try:
        tmp_abs = tmp_mapp.resolve()
        meta_nyckel = f"geografi/{kommun}/lager/{forvantad_sha}/{LAGER_FILER_FILNAMN}"
        tmp_meta = tmp_mapp / f".{LAGER_FILER_FILNAMN}"
        try:
            objektlagring.ladda_ner_fil(meta_nyckel, tmp_meta)
            meta = json.loads(tmp_meta.read_text(encoding="utf-8"))
        except (ObjektLagringFel, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise S3HamtaFel(
                f"Kunde inte hämta {LAGER_FILER_FILNAMN} för lagret '{lager_namn}' ({meta_nyckel}): {exc}"
            ) from exc
        finally:
            tmp_meta.unlink(missing_ok=True)

        if not isinstance(meta, Mapping):
            raise S3HamtaFel(f"Ogiltig {LAGER_FILER_FILNAMN} (ej JSON-objekt) för '{lager_namn}'.")
        if meta.get("kontrakt") != KONTRAKT_S3_LAGER:
            raise S3HamtaFel(
                f"Ogiltigt kontrakt i {LAGER_FILER_FILNAMN} för '{lager_namn}': "
                f"förväntade {KONTRAKT_S3_LAGER!r}, fick {meta.get('kontrakt')!r}."
            )
        meta_sha = _validera_sha256(meta.get("sha256"), f"{lager_namn}.lager_filer.sha256")
        if meta_sha != forvantad_sha:
            raise S3HamtaFel(
                f"SHA-256-avvikelse i {LAGER_FILER_FILNAMN} för '{lager_namn}': "
                f"förväntade {forvantad_sha[:12]}…, fick {meta_sha[:12]}…."
            )

        filer_raw = meta.get("filer")
        if not isinstance(filer_raw, list) or not filer_raw:
            raise S3HamtaFel(f"{LAGER_FILER_FILNAMN} för '{lager_namn}' saknar fillista.")

        sedda_rel: set[str] = set()
        for post in filer_raw:
            if not isinstance(post, Mapping):
                raise S3HamtaFel(f"Ogiltig filpost i {LAGER_FILER_FILNAMN} för '{lager_namn}'.")
            rel = _validera_rel_sokvag(post.get("rel_sokvag"), lager_namn)
            if rel in sedda_rel:
                raise S3HamtaFel(
                    f"Duplicerad rel_sokvag {rel!r} i {LAGER_FILER_FILNAMN} för '{lager_namn}'."
                )
            sedda_rel.add(rel)
            fil_forv_sha = _validera_sha256(post.get("sha256"), f"{lager_namn}/{rel}")
            forv_storlek = post.get("storlek_bytes")
            if forv_storlek is not None and (
                isinstance(forv_storlek, bool)
                or not isinstance(forv_storlek, int)
                or forv_storlek < 0
            ):
                raise S3HamtaFel(
                    f"Ogiltig storlek_bytes för {lager_namn}/{rel}: {forv_storlek!r}."
                )

            mal_fil = tmp_mapp / rel
            mal_fil.parent.mkdir(parents=True, exist_ok=True)
            if not mal_fil.resolve().is_relative_to(tmp_abs):
                raise S3HamtaFel(
                    f"Säkerhetsfel: målsökvägen för {lager_namn}/{rel} pekar utanför lagret."
                )
            fil_nyckel = f"geografi/{kommun}/lager/{forvantad_sha}/{rel}"
            try:
                objektlagring.ladda_ner_fil(fil_nyckel, mal_fil)
            except ObjektLagringFel as exc:
                raise S3HamtaFel(
                    f"Kunde inte hämta lagerfil {fil_nyckel} för '{lager_namn}': {exc}"
                ) from exc
            if mal_fil.is_symlink() or not mal_fil.is_file():
                raise S3HamtaFel(
                    f"Säkerhetsfel: nedladdad lagerfil {lager_namn}/{rel} är symlänk eller saknas."
                )
            if forv_storlek is not None and int(mal_fil.stat().st_size) != forv_storlek:
                raise S3HamtaFel(
                    f"Storleksavvikelse för {fil_nyckel}: förväntade {forv_storlek} B, "
                    f"fick {mal_fil.stat().st_size} B."
                )
            faktisk_fil_sha = sha256_fil(mal_fil).lower()
            if faktisk_fil_sha != fil_forv_sha:
                raise S3HamtaFel(
                    f"SHA-256-avvikelse för {fil_nyckel}: "
                    f"förväntade {fil_forv_sha[:12]}…, fick {faktisk_fil_sha[:12]}…."
                )

        # Hel-lager integritetskontroll: exakt samma trad_hash som geografi.modell.las_manifest(verifiera=True).
        faktiska_trad_filer = trad_filer(tmp_mapp)
        if not faktiska_trad_filer:
            raise S3HamtaFel(f"Nedladdat lager '{lager_namn}' innehöll inga mätbara datafiler.")
        beraknad_lager_sha = trad_hash(faktiska_trad_filer).lower()
        if beraknad_lager_sha != forvantad_sha:
            raise S3HamtaFel(
                f"Hel-lager SHA-256-avvikelse för '{lager_namn}': "
                f"förväntade {forvantad_sha[:12]}…, fick {beraknad_lager_sha[:12]}…."
            )

        # Om lagret bär oppenhet.toml måste den vara öppen (fail-closed K38).
        opp_lager = tmp_mapp / "oppenhet.toml"
        if opp_lager.is_file():
            _validera_oppenhet_toml(opp_lager, sammanhang=f"lager.{lager_namn}")

        _ersatt_katalog_atomiskt(tmp_mapp, mal_mapp)
        return True
    except BaseException:
        shutil.rmtree(tmp_mapp, ignore_errors=True)
        raise


def hamta_stadsgeografi_fran_s3(
    geografi_id: str,
    version: str,
    *,
    kommun: str,
    geo_rot: str | Path,
    lagring: ObjektLagring | None = None,
    konfig: Mapping[str, Any] | None = None,
    skriv_over: bool = False,
    publicera: bool = True,
) -> HamtaS3Resultat:
    """Hämtar och registrerar en Colab-byggd S3-stadsgeografi från `ObjektLagring` till lokal `geo_rot`.

    - K38 fail-closed: kräver att `oppenhet.toml` finns i S3 och bekräftar öppenhet + öppen
      licens, att `manifest["oppen_for_mcp"] is True`, att byggnadskällan inte är stängd och
      att kommunen (om känd i kommunkonfigurationen) är öppen.
    - Verifierar `rutindex.json` SHA-256 mot `manifest["lager"]["k1_rutnat"]["rutindex_sha256"]`.
    - Hämtar och SHA-256-verifierar alla lokala tilläggslager (`_lager/<sha>/`) via
      `floden-s3-lager/v1` (`lager_filer.json`) med strikt path-traversal-skydd.
    - Committar versionsmappen atomiskt, verifierar slutresultatet med
      `las_manifest(geo_rot, ref, verifiera=True)` och sätter `status.json` till `publicerad`
      (när `publicera=True`).
    """
    ren_id = validera_geografi_id(geografi_id.strip())
    ren_ver = version.strip()
    if not _VERSION_RE.match(ren_ver):
        raise S3HamtaFel(
            f"Ogiltig version {version!r}; förväntade formatet v<nummer>, t.ex. 'v1'."
        )
    try:
        ren_kommun = _validera_segment_strikt(kommun, "kommun")
    except K38SyncNekad as exc:
        raise K38HamtaNekad(_K38_HAMTA_NEKAD) from exc
    except S3SyncFel as exc:
        raise S3HamtaFel(str(exc)) from exc

    _kontrollera_k38_kommun(ren_kommun)

    grot = Path(geo_rot)
    if grot.is_symlink():
        raise S3HamtaFel(f"geo_rot får inte vara en symlänk: {grot}")
    grot.mkdir(parents=True, exist_ok=True)
    grot_abs = grot.resolve()

    ref = f"{ren_id}@{ren_ver}"
    mal_vmapp = versionsmapp(grot_abs, ren_id, ren_ver)
    if not mal_vmapp.resolve().is_relative_to(grot_abs):
        raise S3HamtaFel(f"Säkerhetsfel: versionsmappen för {ref} ligger utanför geo_rot.")
    if (mal_vmapp / MANIFEST_NAMN).is_file() and not skriv_over:
        raise S3HamtaFel(
            f"Geografin {ref} finns redan i {grot_abs}. Ange skriv_over=True (--skriv-over) för att ersätta den."
        )

    if lagring is None:
        try:
            obj = skapa_lagring(las_lagring_konfig(konfig))
        except ObjektLagringFel as exc:
            raise S3HamtaFel(f"Kunde inte öppna S3/objektlagring: {exc}") from exc
    else:
        obj = lagring

    id_mapp = grot_abs / ren_id
    id_mapp.mkdir(parents=True, exist_ok=True)
    tmp_vmapp = Path(tempfile.mkdtemp(prefix=f".floden_hamta_{ren_ver}_", dir=str(id_mapp)))
    try:
        # 1. Hämta och validera manifest.json
        man_nyckel = f"geografi/{ren_kommun}/manifest/{ren_id}/{ren_ver}/{MANIFEST_NAMN}"
        tmp_man = tmp_vmapp / MANIFEST_NAMN
        try:
            obj.ladda_ner_fil(man_nyckel, tmp_man)
            manifest = json.loads(tmp_man.read_text(encoding="utf-8"))
        except (ObjektLagringFel, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise S3HamtaFel(
                f"Kunde inte hämta manifest.json för {ref} ({man_nyckel}): {exc}"
            ) from exc

        if not isinstance(manifest, Mapping) or manifest.get("kontrakt") != KONTRAKT_GEOGRAFI:
            raise S3HamtaFel(
                f"Ogiltigt geografimanifest för {ref}: förväntade kontrakt {KONTRAKT_GEOGRAFI!r}."
            )
        if str(manifest.get("id", "")).strip() != ren_id or str(manifest.get("version", "")).strip() != ren_ver:
            raise S3HamtaFel(
                f"Manifestets id/version ({manifest.get('id')!r}@{manifest.get('version')!r}) "
                f"matchar inte begärd referens {ref}."
            )
        if not ar_s3_geografi(manifest):
            raise S3HamtaFel(
                f"Manifestet för {ref} är inte en S3-stadsgeografi (lager.k1_rutnat.lagring != 's3')."
            )
        man_kommun = str(manifest.get("kommun", "")).strip()
        if man_kommun and man_kommun != ren_kommun:
            raise S3HamtaFel(
                f"Manifestets kommun ({man_kommun!r}) matchar inte angiven kommun ({ren_kommun!r})."
            )

        # 2. K38 fail-closed: både manifestet OCH oppenhet.toml i S3 måste bekräfta öppenhet!
        _kontrollera_k38_manifest(manifest)

        opp_nyckel = f"geografi/{ren_kommun}/manifest/{ren_id}/{ren_ver}/oppenhet.toml"
        tmp_opp = tmp_vmapp / "oppenhet.toml"
        try:
            obj.ladda_ner_fil(opp_nyckel, tmp_opp)
        except ObjektLagringFel as exc:
            raise K38HamtaNekad(
                f"{_K38_HAMTA_NEKAD} (oppenhet.toml saknas i S3 på {opp_nyckel})"
            ) from exc
        _validera_oppenhet_toml(tmp_opp, sammanhang=ref)

        # 3. Hämta och SHA-256-verifiera rutindex.json
        lager_obj = manifest.get("lager")
        if not isinstance(lager_obj, Mapping):
            raise S3HamtaFel(f"Manifestet för {ref} saknar lagersektion.")
        k1_info = lager_obj.get("k1_rutnat")
        if not isinstance(k1_info, Mapping):
            raise S3HamtaFel(f"Manifestet för {ref} saknar lager.k1_rutnat.")
        k1_kommun = str(k1_info.get("kommun", "")).strip()
        if k1_kommun and k1_kommun != ren_kommun:
            raise S3HamtaFel(
                f"lager.k1_rutnat.kommun ({k1_kommun!r}) matchar inte angiven kommun ({ren_kommun!r})."
            )
        ri_namn_raw = k1_info.get("rutindex_fil", RUTINDEX_FILNAMN)
        if (
            not isinstance(ri_namn_raw, str)
            or "/" in ri_namn_raw
            or "\\" in ri_namn_raw
            or ".." in ri_namn_raw
            or not _FILNAMN_RE.match(ri_namn_raw.strip())
        ):
            raise S3HamtaFel(f"Ogiltigt rutindex_fil i manifestet för {ref}: {ri_namn_raw!r}.")
        ri_namn = ri_namn_raw.strip()
        forv_ri_sha = _validera_sha256(
            k1_info.get("rutindex_sha256"), f"{ref}.lager.k1_rutnat.rutindex_sha256"
        )
        ri_nyckel = f"geografi/{ren_kommun}/manifest/{ren_id}/{ren_ver}/{ri_namn}"
        tmp_ri = tmp_vmapp / ri_namn
        try:
            obj.ladda_ner_fil(ri_nyckel, tmp_ri)
        except ObjektLagringFel as exc:
            raise S3HamtaFel(
                f"Kunde inte hämta {ri_namn} för {ref} ({ri_nyckel}): {exc}"
            ) from exc
        rut_index = las_rutindex(tmp_ri, forvantad_sha256=forv_ri_sha)
        if rut_index.kommun != ren_kommun:
            raise S3HamtaFel(
                f"rutindex.json har kommun {rut_index.kommun!r}, förväntade {ren_kommun!r}."
            )

        # 4. Hämta och verifiera alla extra tilläggslager till <geo_rot>/_lager/<sha>/
        lager_rot = grot_abs / LAGERMAPP
        hamtade_lager: list[str] = []
        cache_traffade: list[str] = []
        for lager_namn in sorted(lager_obj):
            if lager_namn == "k1_rutnat":
                continue
            post = lager_obj[lager_namn]
            if not isinstance(post, Mapping):
                raise S3HamtaFel(f"Ogiltigt lagerobjekt '{lager_namn}' i manifestet för {ref}.")
            if str(post.get("lagring", "")).strip().lower() == LAGRING_S3:
                continue
            sha_raw = post.get("sha256")
            if sha_raw is None:
                continue
            sha = _validera_sha256(sha_raw, f"{ref}.lager.{lager_namn}.sha256")
            laddad = _hamta_extra_lager(
                objektlagring=obj,
                kommun=ren_kommun,
                lager_namn=str(lager_namn),
                forvantad_sha=sha,
                lager_rot=lager_rot,
            )
            if laddad:
                hamtade_lager.append(str(lager_namn))
            else:
                cache_traffade.append(str(lager_namn))

        # 5. Sätt status.json före atomisk commit om publicera=True
        if publicera:
            _skriv_status_sidofil(tmp_vmapp, STATUS_PUBLICERAD)

        # 6. Atomisk commit till <geo_rot>/<geografi_id>/<version>/ + slutverifiering
        _ersatt_katalog_atomiskt(tmp_vmapp, mal_vmapp)
        try:
            ver_manifest, man_sha = las_manifest(grot_abs, ref, verifiera=True)
        except GeografiFel as exc:
            shutil.rmtree(mal_vmapp, ignore_errors=True)
            raise S3HamtaFel(
                f"Slutverifiering av hämtad S3-stadsgeografi {ref} misslyckades: {exc}"
            ) from exc

        arkiverade: list[str] = []
        if publicera:
            arkiverade = arkivera_publicerade_versioner(grot_abs, ren_id, utom_version=ren_ver)

        return HamtaS3Resultat(
            ref=ref,
            geografi_id=ren_id,
            version=ren_ver,
            kommun=ren_kommun,
            manifest_fil=mal_vmapp / MANIFEST_NAMN,
            manifest_sha256=man_sha,
            rutindex_fil=mal_vmapp / ri_namn,
            rutindex_sha256=forv_ri_sha,
            oppenhet_fil=mal_vmapp / "oppenhet.toml",
            status=str(ver_manifest.get("status", STATUS_PUBLICERAD)),
            antal_rutor=len(rut_index.rutor),
            hamtade_lager=tuple(hamtade_lager),
            cache_traffade_lager=tuple(cache_traffade),
            arkiverade_versioner=tuple(arkiverade),
            oppen_for_mcp=bool(ver_manifest.get("oppen_for_mcp")),
        )
    except BaseException:
        shutil.rmtree(tmp_vmapp, ignore_errors=True)
        raise


__all__ = [
    "HamtaS3Resultat",
    "K38HamtaNekad",
    "KONTRAKT_S3_LAGER",
    "LAGER_FILER_FILNAMN",
    "S3HamtaFel",
    "hamta_stadsgeografi_fran_s3",
]
