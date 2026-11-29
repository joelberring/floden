# ruff: noqa: E501
"""Geografi som objekt: manifest (K46) och innehållsadresserat lager.

Lagret ligger i `<geo-rot>/_lager/<sha256>/` där sha256 är trädhashen över lagrets filer (relativ sökväg
och sha256 per fil, sorterade; `oppenhet.toml`, körloggar (`run.json`) och dolda filer räknas inte). Två versioner av en geografi
som delar ett lager (samma innehåll) pekar på samma mapp och lagrar det bara en gång. Versionens manifest
`<geo-rot>/<id>/<version>/manifest.json` har inga tider, inga nycklar och inga sökvägar utanför geo-roten,
så att samma mappning ger samma manifest byte för byte.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gemensamt.hash import sha256_bytes, sha256_fil

KONTRAKT_GEOGRAFI = "floden-geografi/v1"
MANIFEST_NAMN = "manifest.json"
STATUS_FILNAMN = "status.json"
LAGERMAPP = "_lager"
STANDARD_GEOROT = "data/lokal/geo"
UTKAST_VERSION = "utkast"
STATUS_UTKAST = "utkast"
STATUS_PUBLICERAD = "publicerad"
STATUS_ARKIVERAD = "arkiverad"
GILTIGA_STATUSAR: frozenset[str] = frozenset({STATUS_UTKAST, STATUS_PUBLICERAD, STATUS_ARKIVERAD})
_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
_VERSION_RE = re.compile(r"^v[1-9][0-9]*$")


class GeografiFel(Exception):
    """Geografin saknas, är ogiltig eller manifestet stämmer inte med lagren."""


def validera_geografi_id(id_: str) -> str:
    """Validerar geografins id (`[a-z][a-z0-9-]{1,40}`)."""
    if not isinstance(id_, str) or not _ID_RE.match(id_):
        raise GeografiFel(f"Ogiltigt geografi-id '{id_}'. Använd små bokstäver, siffror och bindestreck.")
    return id_


def ar_utkast_version(version: str) -> bool:
    """Sant om versionsnamnet avser den om-mappningsbara utkastplatsen (`utkast`)."""
    return version == UTKAST_VERSION


def manifest_status(manifest: Mapping[str, Any]) -> str:
    """Returnerar giltig livscykelstatus ur ett K46-manifest.

    Äldre manifest utan `status`-fält tolkas som `"publicerad"` (eller `"utkast"` om
    `version == "utkast"`) för 100 % bakåtkompatibilitet.
    """
    raa = manifest.get("status")
    if raa is None:
        return STATUS_UTKAST if manifest.get("version") == UTKAST_VERSION else STATUS_PUBLICERAD
    if not isinstance(raa, str) or raa not in GILTIGA_STATUSAR:
        raise GeografiFel(
            f"Ogiltig geografistatus {raa!r}; tillåtna värden: {', '.join(sorted(GILTIGA_STATUSAR))}."
        )
    return raa


def tolka_ref(ref: str, *, tillat_utkast: bool = True) -> tuple[str, str]:
    """`goteborg-test@v1` -> (`goteborg-test`, `v1`), samt `goteborg-test@utkast` när utkast tillåts."""
    id_, sep, version = ref.partition("@")
    giltig_ver = bool(_VERSION_RE.match(version)) or (tillat_utkast and version == UTKAST_VERSION)
    if sep != "@" or not _ID_RE.match(id_) or not giltig_ver:
        ex = "<id>@v<nummer> eller <id>@utkast" if tillat_utkast else "<id>@v<nummer>"
        raise GeografiFel(f"Ogiltig geografireferens '{ref}'. Formatet är {ex}, t.ex. goteborg-test@v1.")
    return id_, version


OMATADE_FILNAMN = frozenset({"oppenhet.toml", "run.json"})
"""Filer som inte ingår i trädhashen: öppenhetsfilen (ändras utan att innehållet ändras) och körloggen `run.json` (K0:
starttid och körtid, så samma markmodell skulle annars få olika hash varje gång; datafilernas sha256 står i den och
ingår i trädhashen via filerna själva)."""


def trad_filer(mapp: Path) -> list[tuple[str, str]]:
    """(relativ sökväg, sha256) för alla filer, sorterade; hoppar över dolda filer, oppenhet.toml och run.json."""
    ut: list[tuple[str, str]] = []
    for f in sorted(mapp.rglob("*")):
        rel = f.relative_to(mapp)
        if not f.is_file() or f.is_symlink() or any(d.startswith(".") for d in rel.parts) or f.name in OMATADE_FILNAMN:
            continue
        ut.append((rel.as_posix(), sha256_fil(f)))
    return ut


def trad_hash(filer: list[tuple[str, str]]) -> str:
    return sha256_bytes("\n".join(f"{sha}  {rel}" for rel, sha in filer).encode("utf-8"))


@dataclass(frozen=True)
class Lager:
    sha256: str
    mapp: Path
    filer: list[tuple[str, str]]
    nytt: bool  # False: fanns redan i lagret (delas med en annan version)


def lagra(geo_rot: Path, kalla: Path) -> Lager:
    """Flyttar `kalla` till lagret under dess trädhash. Finns innehållet redan tas `kalla` bort."""
    filer = trad_filer(kalla)
    if not filer:
        raise GeografiFel(f"Lagret {kalla.name} är tomt.")
    sha = trad_hash(filer)
    mal = geo_rot / LAGERMAPP / sha
    if mal.is_dir():
        shutil.rmtree(kalla)
        return Lager(sha, mal, filer, nytt=False)
    mal.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(kalla), str(mal))
    return Lager(sha, mal, filer, nytt=True)


def lager_mapp(geo_rot: Path, sha: str) -> Path:
    p = geo_rot / LAGERMAPP / sha
    if not p.is_dir():
        raise GeografiFel(f"Lagret {sha[:12]} saknas i {LAGERMAPP}. Mappa geografin igen.")
    return p


def versionsmapp(geo_rot: Path, id_: str, version: str) -> Path:
    return geo_rot / id_ / version


def utkast_mapp(geo_rot: Path, id_: str) -> Path:
    """Mapp för om-mappningsbart utkast (`<geo-rot>/<id>/utkast/`), bränner aldrig `vN`-nummer."""
    return versionsmapp(geo_rot, validera_geografi_id(id_), UTKAST_VERSION)


def lista_versioner(geo_rot: Path, id_: str, *, inkludera_utkast: bool = False) -> list[str]:
    """Returnerar mappade `vN`-versioner sorterade numeriskt (samt ev. `utkast` sist)."""
    ren_id = validera_geografi_id(id_)
    id_mapp = geo_rot / ren_id
    if not id_mapp.is_dir():
        return []
    num_versioner: list[tuple[int, str]] = []
    for p in id_mapp.iterdir():
        if not p.is_dir() or not (p / MANIFEST_NAMN).is_file():
            continue
        if _VERSION_RE.match(p.name):
            num_versioner.append((int(p.name[1:]), p.name))
    ut = [v for _, v in sorted(num_versioner)]
    if inkludera_utkast and (id_mapp / UTKAST_VERSION / MANIFEST_NAMN).is_file():
        ut.append(UTKAST_VERSION)
    return ut


def nasta_version(geo_rot: Path, id_: str) -> str:
    """Returnerar nästa lediga oföränderliga versionsnummer (`v1`, `v2`, ...)."""
    bef = lista_versioner(geo_rot, id_, inkludera_utkast=False)
    if not bef:
        return "v1"
    hogst = max(int(v[1:]) for v in bef)
    return f"v{hogst + 1}"


def _las_status_sidofil(vmapp: Path) -> dict[str, Any] | None:
    """Läser valfri sidofil `status.json` som bär livscykeländringar (t.ex. `arkiverad`)
    utan att mutera det oföränderliga `manifest.json` eller dess SHA-256."""
    fil = vmapp / STATUS_FILNAMN
    if not fil.is_file():
        return None
    try:
        data = json.loads(fil.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GeografiFel(f"Statusfilen för {vmapp.parent.name}@{vmapp.name} går inte att läsa.") from exc
    if not isinstance(data, dict):
        raise GeografiFel(f"Statusfilen för {vmapp.parent.name}@{vmapp.name} är ogiltig.")
    manifest_status(data)
    return data


def _skriv_status_sidofil(vmapp: Path, status: str, *, ersatt_av: str | None = None) -> Path:
    """Skriver sidofilen `status.json` atomiskt utan att ändra `manifest.json`."""
    if status not in GILTIGA_STATUSAR:
        raise GeografiFel(f"Ogiltig geografistatus {status!r}.")
    payload: dict[str, Any] = {"status": status}
    if ersatt_av is not None:
        payload["ersatt_av"] = ersatt_av
    vmapp.mkdir(parents=True, exist_ok=True)
    fil = vmapp / STATUS_FILNAMN
    tmp = vmapp / f".{STATUS_FILNAMN}.tmp"
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, fil)
    return fil


def skriv_manifest(geo_rot: Path, manifest: dict[str, Any]) -> tuple[Path, str]:
    """Skriver manifestet (K46) och returnerar (fil, sha256 av filen)."""
    if manifest.get("kontrakt") != KONTRAKT_GEOGRAFI:
        raise GeografiFel("Manifestet har fel kontrakt.")
    if "status" in manifest and manifest["status"] is not None:
        manifest_status(manifest)
    mapp = versionsmapp(geo_rot, str(manifest["id"]), str(manifest["version"]))
    mapp.mkdir(parents=True, exist_ok=True)
    fil = mapp / MANIFEST_NAMN
    tmp = mapp / f".{MANIFEST_NAMN}.tmp"
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, fil)
    return fil, sha256_fil(fil)


def las_manifest(geo_rot: Path, ref: str, *, verifiera: bool = True) -> tuple[dict[str, Any], str]:
    """Manifestet för `id@version` (inkl. `id@utkast`) och dess sha256.

    Äldre manifest utan `status`-fält tolkas som `"publicerad"` (100 % bakåtkompatibelt).
    En eventuell sidofil `status.json` (t.ex. `arkiverad`) appliceras på den returnerade
    ordboken utan att påverka det oföränderliga `manifest.json` eller dess SHA-256, så att
    befintliga projekt låsta till `geografi_manifest_sha256` fortsätter fungera oförändrat.
    Med `verifiera` kontrolleras att lagren finns och att varje fil har sin sha256.
    """
    id_, version = tolka_ref(ref)
    vmapp = versionsmapp(geo_rot, id_, version)
    fil = vmapp / MANIFEST_NAMN
    if not fil.is_file():
        raise GeografiFel(
            f"Geografin {ref} finns inte i {geo_rot.name}. Mappa den med: floden geografi mappa {id_}"
        )
    try:
        d = json.loads(fil.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise GeografiFel(f"Manifestet för {ref} går inte att läsa.") from exc
    if not isinstance(d, dict) or d.get("kontrakt") != KONTRAKT_GEOGRAFI:
        raise GeografiFel(f"Manifestet för {ref} är inte {KONTRAKT_GEOGRAFI}.")
    manifest_sha = sha256_fil(fil)
    sidofil = _las_status_sidofil(vmapp)
    if sidofil is not None:
        d["status"] = str(sidofil["status"])
        if "ersatt_av" in sidofil:
            d["ersatt_av"] = sidofil["ersatt_av"]
    elif d.get("status") is None:
        d["status"] = STATUS_UTKAST if ar_utkast_version(version) else STATUS_PUBLICERAD
    else:
        manifest_status(d)
    if verifiera:
        from geografi.rutindex import LAGRING_S3, ar_s3_geografi, las_rutindex_for_manifest

        lager_obj = d.get("lager", {})
        if not isinstance(lager_obj, Mapping):
            raise GeografiFel(f"Manifestet för {ref} saknar giltigt 'lager'-objekt.")
        s3_geo = ar_s3_geografi(d)
        k1_rutindex_sha: str | None = None
        if s3_geo:
            _, rut_idx = las_rutindex_for_manifest(geo_rot, d, verifiera_sha256=True)
            k1_post = lager_obj.get("k1_rutnat")
            if isinstance(k1_post, Mapping):
                k1_sha_raw = k1_post.get("rutindex_sha256")
                k1_rutindex_sha = str(k1_sha_raw).strip().lower() if isinstance(k1_sha_raw, str) else None
                antal_raw = k1_post.get("antal_rutor")
                if antal_raw is not None and (
                    isinstance(antal_raw, bool)
                    or not isinstance(antal_raw, int)
                    or antal_raw != len(rut_idx.rutor)
                ):
                    raise GeografiFel(
                        f"Lagret 'k1_rutnat' i {ref} anger antal_rutor={antal_raw!r}, "
                        f"men rutindex.json har {len(rut_idx.rutor)} rutor."
                    )
                rutor_raw = k1_post.get("rutor")
                if rutor_raw is not None and (
                    not isinstance(rutor_raw, list) or set(rutor_raw) != set(rut_idx.rutor)
                ):
                    raise GeografiFel(
                        f"Lagret 'k1_rutnat' i {ref} har rutlista som inte stämmer med rutindex.json."
                    )

        for namn, lager in lager_obj.items():
            if not isinstance(lager, Mapping):
                raise GeografiFel(f"Lagret '{namn}' i {ref} är ogiltigt.")
            if s3_geo and (
                namn == "k1_rutnat" or str(lager.get("lagring", "")).strip().lower() == LAGRING_S3
            ):
                lag_ri_sha = lager.get("rutindex_sha256")
                if (
                    k1_rutindex_sha is not None
                    and isinstance(lag_ri_sha, str)
                    and lag_ri_sha.strip().lower() != k1_rutindex_sha
                ):
                    raise GeografiFel(
                        f"Lagret '{namn}' i {ref} har rutindex_sha256 som inte stämmer med k1_rutnat."
                    )
                continue
            mapp = lager_mapp(geo_rot, lager["sha256"])
            if trad_hash(trad_filer(mapp)) != lager["sha256"]:
                raise GeografiFel(f"Lagret '{namn}' i {ref} har ändrats efter mappningen (sha256 stämmer inte).")
    return d, manifest_sha


def arkivera_publicerade_versioner(
    geo_rot: Path,
    id_: str,
    *,
    utom_version: str,
) -> list[str]:
    """Markerar tidigare publicerade `vN`-versioner som `"arkiverad"` via sidofilen `status.json`.

    Befintliga `manifest.json`-filer och deras SHA-256 rörs aldrig, så befintliga projekt som
    pekar på en arkiverad version med `geografi_manifest_sha256` fortsätter fungera oförändrat.
    """
    ren_id = validera_geografi_id(id_)
    arkiverade: list[str] = []
    for ver in lista_versioner(geo_rot, ren_id, inkludera_utkast=False):
        if ver == utom_version:
            continue
        ref = f"{ren_id}@{ver}"
        d, _ = las_manifest(geo_rot, ref, verifiera=False)
        if manifest_status(d) == STATUS_PUBLICERAD:
            _skriv_status_sidofil(versionsmapp(geo_rot, ren_id, ver), STATUS_ARKIVERAD, ersatt_av=utom_version)
            arkiverade.append(ver)
    return arkiverade


@dataclass(frozen=True)
class PubliceraResultat:
    """Resultat av `publicera_utkast`: ny oföränderlig `vN` och ev. arkiverade föregångare."""

    ref: str
    version: str
    manifest_fil: Path
    manifest_sha256: str
    status: str
    arkiverade_versioner: tuple[str, ...]
    kvalitetsgrind: dict[str, Any]
    oppen_for_mcp: bool


def _uppdatera_oppenhet_vid_publicering(
    *,
    utkast_dir: Path,
    mal_dir: Path,
    lager_mappar: list[Path],
    oppna: bool,
    stangd_baskarta: bool,
    kommun_namn: str,
    licens: str,
) -> None:
    """Säkerställer K38-kompatibel `oppenhet.toml` på ny publicerad version och härledda lager."""
    from kommuner.skapa import skriv_oppenhet_toml

    utkast_opp = utkast_dir / "oppenhet.toml"
    if not oppna and utkast_opp.is_file():
        mal_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(utkast_opp, mal_dir / "oppenhet.toml")
        for lm in lager_mappar:
            if not (lm / "oppenhet.toml").is_file():
                shutil.copy2(utkast_opp, lm / "oppenhet.toml")
        return

    kalla_text = (
        f"Härlett ur Lantmäteriet (laser) och {kommun_namn}s baskarta (byggnader), som inte är öppna data."
        if stangd_baskarta
        else f"Härlett ur öppna geodata och {kommun_namn} (byggnader)."
    )
    anledning = (
        "Byggnaderna är härledda ur en baskarta som inte är öppna data (beslut 2026-11-24): stängt för MCP och extern AI."
        if stangd_baskarta
        else "Villkoren är kontrollerade och kvalitetsgrinden är godkänd: markmodell och härledda lager är öppna."
        if oppna
        else "Villkoren för geografin är inte markerade som kontrollerade; stängt för MCP."
    )
    mal_dir.mkdir(parents=True, exist_ok=True)
    for mapp in (mal_dir, *lager_mappar):
        skriv_oppenhet_toml(mapp, oppen=oppna, licens=licens, kalla=kalla_text, anledning=anledning)


def publicera_utkast(
    geo_rot: Path,
    id_: str,
    *,
    version: str | None = None,
    kor_grind: bool = True,
    kor_roktest: bool = True,
    tvinga_ny_grind: bool = False,
    forberakna: bool = True,
    villkor_kontrollerade: bool | None = None,
    skriv: Callable[[str], None] = print,
) -> PubliceraResultat:
    """Publicerar `<id>@utkast` till nästa oföränderliga `vN` (`status: "publicerad"`).

    - Verifierar att utkastets lager är intakta och att kvalitetsgrinden (A6) har passerat.
      Om grinden faller kastas `KvalitetsgrindFel` (underklass till `GeografiFel`) utan att
      bränna något versionsnummer eller arkivera någon tidigare version.
    - Förberäknar vid behov K2-sänkgraf och horisontprofiler (A20) när `forberakna=True`.
    - Skapar nästa oföränderliga `vN` (`status: "publicerad"`) och markerar tidigare
      publicerade versioner som `"arkiverad"` (utan att ändra deras `manifest.json` SHA-256).
    """
    from geografi.kvalitetsgrind import KvalitetsgrindFel, kor_kvalitetsgrind

    ren_id = validera_geografi_id(id_)
    utkast_ref = f"{ren_id}@{UTKAST_VERSION}"
    utkast_dir = utkast_mapp(geo_rot, ren_id)
    if not (utkast_dir / MANIFEST_NAMN).is_file():
        raise GeografiFel(
            f"Inget utkast finns för '{ren_id}' i {geo_rot.name}. Mappa först med utkast=True."
        )
    utkast_manifest, _ = las_manifest(geo_rot, utkast_ref, verifiera=True)

    if version is None:
        mal_version = nasta_version(geo_rot, ren_id)
    else:
        if not _VERSION_RE.match(version):
            raise GeografiFel(
                f"Ogiltig målversion '{version}' vid publicering; förväntade formatet v<nummer>, t.ex. v1."
            )
        mal_version = version
        if (versionsmapp(geo_rot, ren_id, mal_version) / MANIFEST_NAMN).is_file():
            raise GeografiFel(f"Versionen {ren_id}@{mal_version} finns redan och är oföränderlig.")

    lager_dict = dict(utkast_manifest.get("lager") or {})
    k1_info = lager_dict.get("k1_rutnat")
    if not isinstance(k1_info, Mapping) or not isinstance(k1_info.get("sha256"), str):
        raise GeografiFel(f"Utkastet {utkast_ref} saknar ett giltigt lager.k1_rutnat.")
    k1_sha = str(k1_info["sha256"])
    k1_dir = lager_mapp(geo_rot, k1_sha)

    parametrar = dict(utkast_manifest.get("parametrar") or {})
    buffert_info = dict(utkast_manifest.get("buffert") or {})
    karna_raw = utkast_manifest.get("karna_3011")
    karna_3011: tuple[float, float, float, float] | None = None
    if isinstance(karna_raw, list | tuple) and len(karna_raw) == 4:
        karna_3011 = (float(karna_raw[0]), float(karna_raw[1]), float(karna_raw[2]), float(karna_raw[3]))

    hojd_max_m = float(parametrar.get("hojd_max_m", 60.0))
    h_min_grader = float(parametrar.get("h_min_grader", 5.0))
    dagsljus_buffert_m = (
        float(buffert_info["dagsljus_paverkansradie_m"])
        if "dagsljus_paverkansradie_m" in buffert_info
        else None
    )
    dagsljus_cell_m = (
        float(parametrar["dagsljus_cellstorlek_m"])
        if parametrar.get("dagsljus_cellstorlek_m") is not None
        else (
            float(parametrar["upplosning_m"])
            if parametrar.get("upplosning_m") is not None
            else None
        )
    )
    dagsljus_azimut = int(parametrar.get("dagsljus_azimutriktningar", 64))

    bef_grind = utkast_manifest.get("kvalitetsgrind")
    bef_godkand = (
        isinstance(bef_grind, Mapping)
        and bef_grind.get("godkand") is True
        and bef_grind.get("k1_sha256") == k1_sha
        and (not kor_roktest or bool((bef_grind.get("roktest") or {}).get("kord")))
    )

    if not kor_grind:
        if not isinstance(bef_grind, Mapping) or bef_grind.get("godkand") is not True:
            raise GeografiFel(
                f"Utkastet {utkast_ref} har ingen godkänd kvalitetsgrind och kan inte publiceras."
            )
        grind_dict = dict(bef_grind)
    elif bef_godkand and not tvinga_ny_grind:
        assert isinstance(bef_grind, Mapping)
        grind_dict = dict(bef_grind)
    else:
        hojd_kval = (utkast_manifest.get("forberakningar") or {}).get("hojdmodell_kvalitet")
        grind_res = kor_kvalitetsgrind(
            k1_dir,
            karna_3011=karna_3011,
            dagsljus_buffert_m=dagsljus_buffert_m,
            hojd_max_m=hojd_max_m,
            h_min_grader=h_min_grader,
            dagsljus_cell_m=dagsljus_cell_m,
            k1_sha256=k1_sha,
            hojd_kvalitet=hojd_kval if isinstance(hojd_kval, Mapping) else None,
            kor_roktest=kor_roktest,
            skriv=skriv,
        )
        grind_dict = grind_res.till_dict()
        if not grind_res.godkand:
            raise KvalitetsgrindFel(grind_res)

    nytt_manifest = json.loads(json.dumps(utkast_manifest))
    nytt_manifest["version"] = mal_version
    nytt_manifest["status"] = STATUS_PUBLICERAD
    nytt_manifest.pop("ersatt_av", None)
    nytt_manifest["kvalitetsgrind"] = grind_dict
    flaggor = dict(nytt_manifest.get("flaggor") or {})
    flaggor["kvalitetsgrind_godkand"] = True
    nytt_manifest["flaggor"] = flaggor

    if forberakna:
        from geografi.mappa import forberakna_geografi_lager

        bef_sg = lager_dict.get("sankgraf_k2")
        bef_hor = lager_dict.get("horisont")
        saknar_sg = not (isinstance(bef_sg, Mapping) and bef_sg.get("k1_sha256") == k1_sha)
        saknar_hor = not (isinstance(bef_hor, Mapping) and bef_hor.get("k1_sha256") == k1_sha)
        if saknar_sg or saknar_hor:
            bygge_tmp = geo_rot / ren_id / f".forberakna-{mal_version}"
            try:
                forb_lager, forb_info = forberakna_geografi_lager(
                    geo_rot,
                    bygge_tmp,
                    k1_mapp=k1_dir,
                    k1_sha256=k1_sha,
                    karna_3011=karna_3011,
                    azimutriktningar=dagsljus_azimut,
                    hojd_max_m=hojd_max_m,
                    h_min_grader=h_min_grader,
                    cellstorlek_m=dagsljus_cell_m,
                    skriv=skriv,
                )
            finally:
                shutil.rmtree(bygge_tmp, ignore_errors=True)
            nytt_manifest.setdefault("lager", {}).update(forb_lager)
            nytt_manifest.setdefault("forberakningar", {}).update(forb_info)

    kallor = nytt_manifest.get("kallor") or {}
    bygg_kalla_obj = kallor.get("byggnader") if isinstance(kallor, Mapping) else {}
    stangd_baskarta = bool(
        (isinstance(bygg_kalla_obj, Mapping) and bygg_kalla_obj.get("stangd"))
        or parametrar.get("byggnadskalla") == "lokal_fil"
    )
    eff_villkor = (
        bool(villkor_kontrollerade)
        if villkor_kontrollerade is not None
        else bool(parametrar.get("villkor_kontrollerade", utkast_manifest.get("oppen_for_mcp", False)))
    )
    oppna_k1 = eff_villkor and not stangd_baskarta
    nytt_manifest["oppen_for_mcp"] = oppna_k1

    mal_dir = versionsmapp(geo_rot, ren_id, mal_version)
    harledda_mappar = [k1_dir]
    for extra_namn in ("sankgraf_k2", "horisont"):
        extra_post = (nytt_manifest.get("lager") or {}).get(extra_namn)
        if isinstance(extra_post, Mapping) and isinstance(extra_post.get("sha256"), str):
            harledda_mappar.append(lager_mapp(geo_rot, str(extra_post["sha256"])))
    licens = (
        str(bygg_kalla_obj.get("licens"))
        if isinstance(bygg_kalla_obj, Mapping) and bygg_kalla_obj.get("licens")
        else ("intern" if stangd_baskarta else "CC0-1.0")
    )
    _uppdatera_oppenhet_vid_publicering(
        utkast_dir=utkast_dir,
        mal_dir=mal_dir,
        lager_mappar=harledda_mappar,
        oppna=oppna_k1,
        stangd_baskarta=stangd_baskarta,
        kommun_namn=str(nytt_manifest.get("kommun", ren_id)),
        licens=licens,
    )

    fil, sha = skriv_manifest(geo_rot, nytt_manifest)
    arkiverade = arkivera_publicerade_versioner(geo_rot, ren_id, utom_version=mal_version)
    ref = f"{ren_id}@{mal_version}"
    skriv(
        f"Publicerade {ref} (manifest sha256 {sha[:12]})."
        + (f" Arkiverade tidigare version(er): {', '.join(arkiverade)}." if arkiverade else "")
    )
    return PubliceraResultat(
        ref=ref,
        version=mal_version,
        manifest_fil=fil,
        manifest_sha256=sha,
        status=STATUS_PUBLICERAD,
        arkiverade_versioner=tuple(arkiverade),
        kvalitetsgrind=grind_dict,
        oppen_for_mcp=oppna_k1,
    )
