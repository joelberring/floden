"""HTTPS pull-API för fristående arbetare (`POST /api/arbetare/*`) och bunt-/öppenhetshjälpare.

Säkerhetsinvarianter:
- Separat arbetartoken i `FLODEN_ARBETARE_API_TOKEN` (aldrig sessionskaka, aldrig MCP-token,
  aldrig `FLODEN_HETZNER_TOKEN`). Stöder både rå token och tids-/arbetarbunden HMAC-token
  (`v1.<arbetare_id>.<exp_utc>.<hmac>`), alltid verifierad i konstant tid (`hmac.compare_digest`).
  Saknad/okonfigurerad token ger alltid 401/403 (fail-closed).
- Hård server-side spärr för öppna data: både `dataklass_sparr_orsak` och rekursiv
  `Oppenhet.bedom`-kontroll över alla sökvägar i nyttolast, K20-fråga (`bas`, `k9`, `lappar`,
  `landxml`, `analyser[].indata`, `uppstroms_forberakning`) samt K46-`manifest.json`
  (`lager.*`, `kallor`). Saknad/oläsbar fil eller saknad `oppenhet.toml` spärrar alltid.
- S3-nycklar lämnar aldrig basservern: arbetaren får enbart kortlivade presignerade GET/PUT-URL:er.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import time
import tomllib
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from drift.arbetare import (
    BuntFel,
    las_bunt_granser,
    packa_upp_tar_gz_sakert,
    skapa_deterministisk_tar_gz,
)
from drift.arbetare_cli import sanera_feltext
from drift.arbetarserver import (
    ArbetarRegister,
    ArbetarserverFel,
    dataklass_sparr_orsak,
    las_arbetarserver_konfig,
)
from drift.jobbko import (
    STANDARD_LEASE_SEKUNDER,
    TILLATNA_JOBBTYPER,
    JobbKo,
    JobbKoFel,
    JobbPost,
    LeaseOgiltigFel,
    PiiForbjudetFel,
)
from floden_mcp.oppenhet import KANDA_OPPNA_LICENSER, Oppenhet
from gemensamt.hash import sha256_fil
from gemensamt.konfig import KonfigFel, las_konfig
from gemensamt.objektlagring import (
    LokalLagring,
    ObjektLagring,
    ObjektLagringFel,
    _normalisera_nyckel,
    las_lagring_konfig,
    skapa_lagring,
)
from webb.api_gemensamt import _json_svar, _utan_cors
from webb.fel import FlodenWebbFel
from webb.fragor import skriv_atomiskt_text

if TYPE_CHECKING:
    from webb.api import FlodenApiApp

_logg = logging.getLogger(__name__)

FLODEN_ARBETARE_API_TOKEN_ENV = "FLODEN_ARBETARE_API_TOKEN"
FLODEN_ARBETARE_MAX_RESULTAT_MB_ENV = "FLODEN_ARBETARE_MAX_RESULTAT_MB"
STANDARD_MAX_RESULTAT_MB = 2048
INDATA_PRESIGNED_GILTIG_S = 900
RESULTAT_PRESIGNED_GILTIG_S = 3600

_ANONYMT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_KORNING_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]*$")
_SOKVAG_NYCKLAR = frozenset(
    {
        "fraga_fil",
        "k1_mapp",
        "omrade_fil",
        "omrade",
        "k1_rot",
        "regn_csv",
        "manifest",
        "geografi_manifest",
        "uppstroms_forberakning",
        "bas",
        "fil",
        "sokvag",
    }
)
_BUNT_SOKVAG_SAMMANHANG = frozenset({"indata", "underlag", "k9", "lappar"})


def _nu_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _max_resultat_bytes() -> int:
    raw = os.environ.get(FLODEN_ARBETARE_MAX_RESULTAT_MB_ENV, "").strip()
    if raw:
        try:
            mb = int(raw)
        except ValueError as exc:
            raise FlodenWebbFel(
                f"{FLODEN_ARBETARE_MAX_RESULTAT_MB_ENV} måste vara ett heltal > 0.",
                status_kod=500,
            ) from exc
        if mb <= 0:
            raise FlodenWebbFel(
                f"{FLODEN_ARBETARE_MAX_RESULTAT_MB_ENV} måste vara > 0.",
                status_kod=500,
            )
        return mb * 1024 * 1024
    max_komp_b, _, _ = las_bunt_granser()
    return max(max_komp_b, STANDARD_MAX_RESULTAT_MB * 1024 * 1024)


def verifiera_arbetartoken(
    rubriker: Mapping[str, str],
    *,
    hemlighet: str | None = None,
    arbetare_id: str | None = None,
    nu: float | None = None,
) -> str | None:
    """Verifierar `Authorization: Bearer <token>` mot `FLODEN_ARBETARE_API_TOKEN` (fail-closed).

    Godtar antingen den råa tokenen eller en HMAC-signerad tidsbegränsad token
    `v1.<arbetare_id>.<exp_utc>.<hmac>`. Returnerar bunden `arbetare_id` (eller `None` för
    rå token). Kastar `FlodenWebbFel` (401/403) vid varje avvikelse.
    """
    eff_hemlighet = (
        os.environ.get(FLODEN_ARBETARE_API_TOKEN_ENV, "").strip()
        if hemlighet is None
        else hemlighet.strip()
    )
    if not eff_hemlighet:
        raise FlodenWebbFel(
            "Arbetar-API:t är inte konfigurerat (FLODEN_ARBETARE_API_TOKEN saknas).",
            status_kod=401,
        )

    auth_raw = ""
    for k, v in rubriker.items():
        if k.lower() == "authorization":
            auth_raw = str(v).strip()
            break
    if not auth_raw:
        raise FlodenWebbFel("Autentisering krävs (Authorization: Bearer saknas).", status_kod=401)
    if not auth_raw[:7].lower() == "bearer ":
        raise FlodenWebbFel("Ogiltigt autentiseringsschema (Bearer krävs).", status_kod=401)
    token = auth_raw[7:].strip()
    if not token:
        raise FlodenWebbFel("Tom arbetartoken.", status_kod=401)

    if hmac.compare_digest(token.encode("utf-8"), eff_hemlighet.encode("utf-8")):
        return None

    delar = token.split(".")
    if len(delar) == 4 and delar[0] == "v1":
        tid_aid, exp_str, sig_hex = delar[1], delar[2], delar[3]
        if (
            not _ANONYMT_ID_RE.match(tid_aid)
            or not exp_str.isdigit()
            or not _SHA256_RE.match(sig_hex.lower())
        ):
            raise FlodenWebbFel("Ogiltigt format på tidsbegränsad arbetartoken.", status_kod=401)
        meddelande = f"v1.{tid_aid}.{exp_str}".encode()
        forvantad_sig = hmac.new(
            eff_hemlighet.encode("utf-8"), meddelande, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(sig_hex.lower(), forvantad_sig.lower()):
            raise FlodenWebbFel("Ogiltig arbetartoken.", status_kod=401)
        tid_nu = time.time() if nu is None else float(nu)
        if int(exp_str) <= tid_nu:
            raise FlodenWebbFel("Arbetartoken har löpt ut.", status_kod=401)
        if arbetare_id is not None and tid_aid != arbetare_id:
            raise FlodenWebbFel(
                "Arbetartoken är bunden till ett annat arbetare_id.",
                status_kod=403,
            )
        return tid_aid

    raise FlodenWebbFel("Ogiltig arbetartoken.", status_kod=401)


def _oppenhet_for_rot(
    rot: Path,
    *,
    extra_oppna: Sequence[Path] = (),
    konfig: Mapping[str, Any] | None = None,
) -> Oppenhet:
    return Oppenhet(rot.resolve(), arbetsytor=(), extra_oppna=extra_oppna, konfig=konfig)


def _ar_under_kv_skrivmapp(p: Path, kv_rot: Path | None) -> bool:
    if kv_rot is None:
        return False
    ren = p.resolve()
    kv_res = kv_rot.resolve()
    if not ren.is_relative_to(kv_res):
        return False
    rel = ren.relative_to(kv_res)
    if not rel.parts:
        return False
    # `<kv>/fragor/...` eller `<kv>/<projekt>/k9/...` (aldrig `k9_stangda`).
    if rel.parts[0] == "fragor" and len(rel.parts) >= 2:
        return True
    return len(rel.parts) >= 3 and rel.parts[1] == "k9"


def _kontrollera_sokvag_oppen(
    p: Path,
    oppenhet: Oppenhet,
    *,
    kv_rot: Path | None = None,
    tillat_kv_skrivmapp: bool = False,
) -> str | None:
    if not p.exists():
        return f"underlag saknas: {p.name}"
    if p.is_symlink():
        return f"symlänk avvisas i öppna underlag: {p.name}"
    if tillat_kv_skrivmapp and _ar_under_kv_skrivmapp(p, kv_rot):
        # Respektera alltid explicit oppenhet.toml, ledningsdata och config.local.toml-lager.
        ren = p.resolve()
        rel_parts = (
            ren.relative_to(oppenhet.rot).parts if ren.is_relative_to(oppenhet.rot) else ren.parts
        )
        if any(d.lower().startswith("ledning") for d in rel_parts):
            return "ledningsdata är aldrig öppna"
        if any(ren == s or ren.is_relative_to(s) for s in oppenhet.alltid_stangda):
            return "markerad som alltid stängd"
        for lagerrot, (oppen, orsak) in oppenhet.lager:
            if ren == lagerrot or ren.is_relative_to(lagerrot):
                return None if oppen else orsak
        meta = oppenhet._metadata(ren)  # noqa: SLF001 - samma öppenhetsregler som MCP
        if meta is not None:
            return None if meta[0] else meta[1]
        return None
    bed = oppenhet.bedom(p)
    if not bed.oppen:
        return f"underlag {p.name} är inte öppet ({bed.orsak})"
    return None


def _kontrollera_k46_manifest(
    manifest_fil: Path,
    oppenhet: Oppenhet,
    *,
    geomapp: Path | None = None,
) -> str | None:
    if not manifest_fil.is_file():
        return f"geografimanifest saknas: {manifest_fil.name}"
    if fel := _kontrollera_sokvag_oppen(manifest_fil, oppenhet):
        return fel
    try:
        manifest = json.loads(manifest_fil.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return f"geografimanifestet går inte att läsa: {manifest_fil.name}"
    if not isinstance(manifest, Mapping):
        return f"geografimanifestet är ogiltigt: {manifest_fil.name}"
    if manifest.get("oppen_for_mcp") is False:
        return "geografin är markerad som stängd (oppen_for_mcp=false)"
    dk = manifest.get("dataklass")
    if dk is not None and dk != "oppet":
        return f"geografimanifestet har spärrad dataklass ({dk!r})"

    oppen_for_mcp_true = manifest.get("oppen_for_mcp") is True
    kallor = manifest.get("kallor")
    if kallor is not None and not isinstance(kallor, Mapping):
        return "geografimanifestets 'kallor' är ogiltigt"
    if isinstance(kallor, Mapping) and kallor:
        for k_namn, k_post in kallor.items():
            if not isinstance(k_post, Mapping):
                return f"källa '{k_namn}' i geografimanifestet är ogiltig"
            if k_post.get("stangd") is True or k_post.get("oppen") is False:
                return f"källa '{k_namn}' i geografimanifestet är stängd"
            if str(k_post.get("kalla", "")).strip().lower() == "lokal_fil":
                return f"källa '{k_namn}' är en stängd lokal fil"
            licens = k_post.get("licens")
            har_oppen_licens = (
                isinstance(licens, str)
                and bool(licens.strip())
                and licens.strip() in KANDA_OPPNA_LICENSER
            )
            if isinstance(licens, str) and licens.strip() and not har_oppen_licens:
                return f"källa '{k_namn}' saknar godkänd öppen licens ({licens!r})"
            if not oppen_for_mcp_true and not har_oppen_licens:
                return (
                    f"källa '{k_namn}' saknar verifierad öppen licens och "
                    "oppen_for_mcp är inte true"
                )
    elif not oppen_for_mcp_true:
        return "geografimanifestet saknar både oppen_for_mcp=true och öppna källor"

    lager = manifest.get("lager")
    if lager is not None:
        if not isinstance(lager, Mapping):
            return "geografimanifestets 'lager' är ogiltigt"
        manifest_res = manifest_fil.resolve()
        kandidat_rot = (
            manifest_res.parents[2]
            if len(manifest_res.parents) >= 3
            else manifest_res.parent
        )
        if (kandidat_rot / "_lager").is_dir():
            geo_rot = kandidat_rot
        elif geomapp is not None and (geomapp.resolve() / "_lager").is_dir():
            geo_rot = geomapp.resolve()
        else:
            geo_rot = geomapp.resolve() if geomapp is not None else kandidat_rot
        for l_namn, post in lager.items():
            if not isinstance(post, Mapping):
                return f"lager '{l_namn}' i geografimanifestet är ogiltigt"
            if post.get("stangd") is True or post.get("oppen") is False:
                return f"lager '{l_namn}' i geografimanifestet är stängt"
            if str(post.get("lagring", "")).strip().lower() == "s3":
                continue
            sha = post.get("sha256")
            if isinstance(sha, str) and sha.strip():
                l_mapp = geo_rot / "_lager" / sha.strip()
                if not l_mapp.is_dir():
                    return f"lager '{l_namn}' saknas på disk ({sha[:12]})"
                if fel := _kontrollera_sokvag_oppen(l_mapp, oppenhet):
                    return fel
            sokvag = post.get("sokvag")
            if isinstance(sokvag, str) and sokvag.strip():
                p = Path(sokvag)
                resolved = p if p.is_absolute() else (manifest_fil.parent / p)
                if fel := _kontrollera_sokvag_oppen(resolved, oppenhet):
                    return fel
    return None


def _kontrollera_katalog_rekursivt(
    mapp: Path,
    oppenhet: Oppenhet,
    *,
    kv_rot: Path | None = None,
    tillat_kv_skrivmapp: bool = False,
) -> str | None:
    if fel := _kontrollera_sokvag_oppen(
        mapp, oppenhet, kv_rot=kv_rot, tillat_kv_skrivmapp=tillat_kv_skrivmapp
    ):
        return fel
    if not mapp.is_dir():
        return None
    for dirpath, dirnames, filenames in os.walk(mapp, followlinks=False):
        rot_p = Path(dirpath)
        dirnames.sort()
        filenames.sort()
        for d_namn in dirnames:
            d_p = rot_p / d_namn
            if d_p.is_symlink():
                return f"symlänk i indatakatalog avvisad: {d_namn}"
            if fel := _kontrollera_sokvag_oppen(
                d_p, oppenhet, kv_rot=kv_rot, tillat_kv_skrivmapp=tillat_kv_skrivmapp
            ):
                return fel
        for f_namn in filenames:
            f_p = rot_p / f_namn
            if f_p.is_symlink():
                return f"symlänk i indatakatalog avvisad: {f_namn}"
            if fel := _kontrollera_sokvag_oppen(
                f_p, oppenhet, kv_rot=kv_rot, tillat_kv_skrivmapp=tillat_kv_skrivmapp
            ):
                return fel
    return None


def _kontrollera_k1_mapp(
    bas_p: Path,
    oppenhet: Oppenhet,
    *,
    geomapp: Path | None = None,
) -> str | None:
    if not bas_p.exists():
        return f"underlag saknas: {bas_p.name}"
    if bas_p.is_symlink():
        return f"symlänk avvisas i öppna underlag: {bas_p.name}"
    if not bas_p.is_dir():
        return f"K1-basen är inte en katalog: {bas_p.name}"
    if (bas_p / "manifest.json").is_file() and (
        fel := _kontrollera_k46_manifest(bas_p / "manifest.json", oppenhet, geomapp=geomapp)
    ):
        return fel
    return _kontrollera_katalog_rekursivt(bas_p, oppenhet)


def _kontrollera_k20_fraga(
    fraga_fil: Path,
    oppenhet: Oppenhet,
    *,
    kv_rot: Path | None = None,
    geomapp: Path | None = None,
) -> str | None:
    if fel := _kontrollera_sokvag_oppen(
        fraga_fil, oppenhet, kv_rot=kv_rot, tillat_kv_skrivmapp=True
    ):
        return fel
    if not fraga_fil.is_file():
        return f"frågefil saknas: {fraga_fil.name}"
    try:
        text = fraga_fil.read_text(encoding="utf-8")
        data = json.loads(text) if fraga_fil.suffix.lower() == ".json" else tomllib.loads(text)
    except (OSError, UnicodeDecodeError, ValueError, tomllib.TOMLDecodeError):
        return f"frågefilen går inte att läsa/tolka: {fraga_fil.name}"
    if not isinstance(data, Mapping):
        return "frågefilen är inte ett K20-objekt"

    bas_rot = fraga_fil.resolve().parent

    def _res(varde: str) -> Path:
        p = Path(varde)
        return (p if p.is_absolute() else bas_rot / p).resolve()

    scenarier = data.get("scenarier")
    if not isinstance(scenarier, Mapping) or not scenarier:
        return "frågefilen saknar giltiga scenarier"
    for sid, spec in scenarier.items():
        if not isinstance(spec, Mapping):
            return f"scenario '{sid}' är ogiltigt"
        bas_raw = spec.get("bas")
        if not isinstance(bas_raw, str) or not bas_raw.strip():
            return f"scenario '{sid}' saknar 'bas'"
        bas_p = _res(bas_raw.strip())
        if fel := _kontrollera_k1_mapp(bas_p, oppenhet, geomapp=geomapp):
            return fel

        k9_raw = spec.get("k9", [])
        k9_list = [k9_raw] if isinstance(k9_raw, str) else k9_raw
        if not isinstance(k9_list, list):
            return f"scenario '{sid}'.k9 är ogiltigt"
        for item in k9_list:
            if not isinstance(item, str) or not item.strip():
                return f"ogiltig k9-sökväg i scenario '{sid}'"
            k9_p = _res(item.strip())
            if fel := _kontrollera_katalog_rekursivt(
                k9_p, oppenhet, kv_rot=kv_rot, tillat_kv_skrivmapp=True
            ):
                return fel

        lappar_raw = spec.get("lappar", [])
        if not isinstance(lappar_raw, list):
            return f"scenario '{sid}'.lappar är ogiltigt"
        for item in lappar_raw:
            if not isinstance(item, str) or not item.strip():
                return f"ogiltig lapp-sökväg i scenario '{sid}'"
            lp = _res(item.strip())
            if fel := _kontrollera_sokvag_oppen(lp, oppenhet):
                return fel
            try:
                lapp_obj = json.loads(lp.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                return f"lappfilen går inte att läsa: {lp.name}"
            if isinstance(lapp_obj, Mapping):
                for yta in lapp_obj.get("hojdytor") or []:
                    if (
                        isinstance(yta, Mapping)
                        and isinstance(yta.get("landxml"), str)
                        and yta["landxml"].strip()
                    ):
                        lxml_p = Path(yta["landxml"].strip())
                        lxml_res = (
                            lxml_p if lxml_p.is_absolute() else lp.parent / lxml_p
                        ).resolve()
                        if fel := _kontrollera_sokvag_oppen(lxml_res, oppenhet):
                            return fel

    analyser = data.get("analyser")
    if not isinstance(analyser, list) or not analyser:
        return "frågefilen saknar analyser"
    for a in analyser:
        if not isinstance(a, Mapping):
            return "ogiltig analyspost i frågefilen"
        indata = a.get("indata", {})
        if not isinstance(indata, Mapping):
            return "ogiltigt indata-objekt i analys"
        for roll, p_raw in indata.items():
            if not isinstance(p_raw, str) or not p_raw.strip():
                return f"ogiltig indatasökväg för roll '{roll}'"
            ip = _res(p_raw.strip())
            if roll == "geografi" or ip.name == "manifest.json":
                if fel := _kontrollera_k46_manifest(ip, oppenhet, geomapp=geomapp):
                    return fel
            elif fel := _kontrollera_katalog_rekursivt(ip, oppenhet):
                return fel
        param = a.get("parametrar", {})
        if isinstance(param, Mapping):
            up_raw = param.get("uppstroms_forberakning")
            if up_raw is not None:
                if not isinstance(up_raw, str) or not up_raw.strip():
                    return "ogiltig uppstroms_forberakning i parametrar"
                if fel := _kontrollera_katalog_rekursivt(_res(up_raw.strip()), oppenhet):
                    return fel

    return None


def sparr_orsak_indata_for_arbetare(
    nyttolast: Mapping[str, Any],
    *,
    rot: Path,
    kv_rot: Path | None = None,
    extra_oppna: Sequence[Path] = (),
    konfig: Mapping[str, Any] | None = None,
    geomapp: Path | None = None,
    projektmapp: Path | None = None,
    projekt_id: str | None = None,
    krav_dataklass_falt: bool = True,
) -> str | None:
    """Returnerar `None` endast om jobbets samtliga data/K20/K46-källor är verifierat öppna.

    Fail-closed: saknade filer, oläsbara TOML/JSON, saknad `oppenhet.toml`, stängda källor
    eller otolkbara manifest spärras alltid.
    """
    if krav_dataklass_falt and (sparr := dataklass_sparr_orsak(nyttolast)):
        return sparr

    oppenhet = _oppenhet_for_rot(rot, extra_oppna=extra_oppna, konfig=konfig)

    # Kontrollera ev. projektmapp och dess geografi.
    eff_pid = projekt_id or (
        str(nyttolast["projekt_id"]).strip()
        if isinstance(nyttolast.get("projekt_id"), str) and str(nyttolast["projekt_id"]).strip()
        else None
    )
    if eff_pid and projektmapp is not None and projektmapp.is_dir():
        from webb.projektkalla import hitta_projektmapp

        pmapp = hitta_projektmapp(projektmapp, eff_pid, tillat_projektid=True)
        if pmapp is not None:
            if fel := _kontrollera_sokvag_oppen(pmapp, oppenhet):
                return fel
            pjson = pmapp / "projekt.json"
            if pjson.is_file():
                try:
                    pdoc = json.loads(pjson.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    return "projekt.json går inte att läsa"
                if (
                    isinstance(pdoc, Mapping)
                    and isinstance(pdoc.get("geografi"), str)
                    and geomapp is not None
                ):
                    from geografi.modell import GeografiFel, tolka_ref, versionsmapp

                    try:
                        gid, gver = tolka_ref(str(pdoc["geografi"]))
                        mfil = versionsmapp(geomapp, gid, gver) / "manifest.json"
                    except GeografiFel:
                        return "projektets geografireferens är ogiltig"
                    if fel := _kontrollera_k46_manifest(mfil, oppenhet, geomapp=geomapp):
                        return fel

    for n_namn in ("indata_nyckel", "resultat_nyckel"):
        if n_namn in nyttolast and nyttolast[n_namn] is not None:
            n_val = nyttolast[n_namn]
            if not isinstance(n_val, str) or not n_val.strip():
                return f"ogiltig {n_namn}: får inte vara tom"
            if n_val.strip().startswith("/"):
                return f"ogiltig {n_namn}: får inte börja med '/'"
            try:
                _normalisera_nyckel(n_val)
            except ObjektLagringFel:
                return f"ogiltig {n_namn}: otillåten objektnyckel"

    # Kontrollera ev. explicit geografi i nyttolasten.
    har_uppstroms_verifiering = False
    verifierad_k46_ref: tuple[str, str] | None = None
    geo_raw = nyttolast.get("geografi")
    if isinstance(geo_raw, str) and geo_raw.strip():
        if geomapp is None:
            if nyttolast.get("uppdrag") == "uppstroms_forberakning":
                return "uppstroms_forberakning med geografi kräver geomapp för K46-verifiering"
        else:
            from geografi.modell import GeografiFel, tolka_ref, versionsmapp

            try:
                gid, gver = tolka_ref(geo_raw.strip())
                mfil = versionsmapp(geomapp, gid, gver) / "manifest.json"
            except GeografiFel:
                return "nyttolastens geografireferens är ogiltig"
            if fel := _kontrollera_k46_manifest(mfil, oppenhet, geomapp=geomapp):
                return fel
            har_uppstroms_verifiering = True
            verifierad_k46_ref = (gid, gver)

    if nyttolast.get("uppdrag") == "uppstroms_forberakning":
        gid_raw = nyttolast.get("geografi_id")
        if isinstance(gid_raw, str) and gid_raw.strip():
            if geomapp is None:
                return "uppstroms_forberakning med geografi_id kräver geomapp för K46-verifiering"
            if verifierad_k46_ref is None:
                gver_raw = str(nyttolast.get("geografi_version") or "v1").strip()
                from geografi.modell import GeografiFel, tolka_ref, versionsmapp

                try:
                    gid, gver = tolka_ref(f"{gid_raw.strip()}@{gver_raw}")
                    mfil = versionsmapp(geomapp, gid, gver) / "manifest.json"
                except GeografiFel:
                    return "uppstroms_forberakning har ogiltig geografi_id/geografi_version"
                if fel := _kontrollera_k46_manifest(mfil, oppenhet, geomapp=geomapp):
                    return fel
                har_uppstroms_verifiering = True
                verifierad_k46_ref = (gid, gver)
        k1_raw = nyttolast.get("k1_mapp")
        if isinstance(k1_raw, str) and k1_raw.strip():
            har_uppstroms_verifiering = True
        for m_nyckel in ("manifest", "geografi_manifest"):
            if m_nyckel in nyttolast and nyttolast[m_nyckel] is not None:
                m_val = nyttolast[m_nyckel]
                if not isinstance(m_val, str) or not m_val.strip():
                    return f"uppstroms_forberakning: {m_nyckel} får inte vara tom"
                har_uppstroms_verifiering = True
        if not har_uppstroms_verifiering:
            return "uppstroms_forberakning saknar verifierat öppet K46-manifest eller k1_mapp"
        in_nyckel_raw = nyttolast.get("indata_nyckel")
        har_fraga = isinstance(nyttolast.get("fraga_fil"), str) and bool(
            str(nyttolast["fraga_fil"]).strip()
        )
        if isinstance(in_nyckel_raw, str) and in_nyckel_raw.strip() and not har_fraga:
            if verifierad_k46_ref is None:
                return (
                    "uppstroms_forberakning med indata_nyckel kräver verifierat öppet "
                    "K46-manifest i geomapp (geografi_id + geografi_version)"
                )
            norm_in = _normalisera_nyckel(in_nyckel_raw)
            gid_v, gver_v = verifierad_k46_ref
            tillatna_prefix = (
                f"geografier/{gid_v}/{gver_v}/",
                f"geografi/{gid_v}/{gver_v}/",
                f"uppstroms/{gid_v}/{gver_v}/",
            )
            if not norm_in.startswith(tillatna_prefix):
                return (
                    "uppstroms_forberakning: indata_nyckel tillhör inte den verifierade "
                    f"K46-geografin ({gid_v}@{gver_v})"
                )

    # Rekursiv genomgång av sökvägar i nyttolasten.
    def _inspektera(obj: Any, nyckel: str = "") -> str | None:
        if isinstance(obj, Mapping):
            for k, v in obj.items():
                if fel := _inspektera(v, str(k)):
                    return fel
            return None
        if isinstance(obj, list | tuple):
            for item in obj:
                if fel := _inspektera(item, nyckel):
                    return fel
            return None
        if not isinstance(obj, str) or not obj.strip():
            return None
        val = obj.strip()
        if nyckel in ("fraga_fil",):
            p = Path(val)
            res = p if p.is_absolute() else (rot / p)
            return _kontrollera_k20_fraga(res, oppenhet, kv_rot=kv_rot, geomapp=geomapp)
        if nyckel in ("manifest", "geografi_manifest"):
            p = Path(val)
            res = p if p.is_absolute() else (rot / p)
            return _kontrollera_k46_manifest(res, oppenhet, geomapp=geomapp)
        if nyckel == "k1_mapp":
            p = Path(val)
            res = p if p.is_absolute() else (rot / p)
            return _kontrollera_k1_mapp(res, oppenhet, geomapp=geomapp)
        if nyckel in _SOKVAG_NYCKLAR or nyckel in _BUNT_SOKVAG_SAMMANHANG:
            p = Path(val)
            res = p if p.is_absolute() else (rot / p)
            if res.name == "manifest.json":
                return _kontrollera_k46_manifest(res, oppenhet, geomapp=geomapp)
            return _kontrollera_katalog_rekursivt(
                res,
                oppenhet,
                kv_rot=kv_rot,
                tillat_kv_skrivmapp=(nyckel == "k9"),
            )
        return None

    return _inspektera(nyttolast)


def ar_oppna_indata_for_arbetare(
    nyttolast: Mapping[str, Any],
    *,
    rot: Path,
    kv_rot: Path | None = None,
    extra_oppna: Sequence[Path] = (),
    konfig: Mapping[str, Any] | None = None,
    geomapp: Path | None = None,
    projektmapp: Path | None = None,
    projekt_id: str | None = None,
    krav_dataklass_falt: bool = True,
) -> bool:
    """True endast när all indata uppfyller `dataklass_sparr_orsak` och `Oppenhet.bedom`."""
    return (
        sparr_orsak_indata_for_arbetare(
            nyttolast,
            rot=rot,
            kv_rot=kv_rot,
            extra_oppna=extra_oppna,
            konfig=konfig,
            geomapp=geomapp,
            projektmapp=projektmapp,
            projekt_id=projekt_id,
            krav_dataklass_falt=krav_dataklass_falt,
        )
        is None
    )


def _kopiera_träd_utan_symlankar(kalla: Path, mal: Path) -> None:
    if kalla.is_symlink():
        raise BuntFel(f"Symlänk avvisad i indata: {kalla.name}")
    if kalla.is_file():
        mal.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(kalla, mal)
        return
    if not kalla.is_dir():
        raise BuntFel(f"Indata saknas: {kalla.name}")
    mal.mkdir(parents=True, exist_ok=True)
    for item in sorted(kalla.iterdir()):
        if item.is_symlink():
            raise BuntFel(f"Symlänk avvisad i indata: {item.name}")
        if item.is_dir():
            _kopiera_träd_utan_symlankar(item, mal / item.name)
        elif item.is_file():
            shutil.copyfile(item, mal / item.name)


def packa_indatabunt(
    fraga_fil: Path,
    mal_tar_gz: Path | None = None,
    *,
    max_filer: int | None = None,
) -> tuple[Path, str, int]:
    """Packar en K20-fråga med K1-rutor, K9, K3-lappar (+ LandXML) och analysindata som `.tar.gz`.

    Skriver om alla sökvägar i den buntade `fraga.json` till relativa sökvägar inuti bunten
    (`./k1/...`, `./k9/...`, `./lappar/...`, `./indata/...`, `./uppstroms/...`).
    Returnerar `(mal_tar_gz, sha256_hex, storlek_byte)`.
    """
    fil = Path(fraga_fil).resolve()
    if not fil.is_file():
        raise BuntFel(f"Frågefil saknas för buntning: {fil}")
    try:
        text = fil.read_text(encoding="utf-8")
        raa = json.loads(text) if fil.suffix.lower() == ".json" else tomllib.loads(text)
    except (OSError, UnicodeDecodeError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise BuntFel(f"Kunde inte läsa K20-frågan {fil.name}: {exc}") from exc
    if not isinstance(raa, Mapping):
        raise BuntFel(f"K20-frågan {fil.name} måste vara ett objekt.")

    data: dict[str, Any] = json.loads(json.dumps(raa))
    bas_rot = fil.parent
    _, _, def_filer = las_bunt_granser()
    eff_max_filer = def_filer if max_filer is None else int(max_filer)

    def _res(s: str) -> Path:
        p = Path(s)
        return (p if p.is_absolute() else bas_rot / p).resolve()

    skapat_tmp = False
    if mal_tar_gz is None:
        fd, tmp_namn = tempfile.mkstemp(prefix="floden_indata_", suffix=".tar.gz")
        os.close(fd)
        mal_path = Path(tmp_namn)
        skapat_tmp = True
    else:
        mal_path = Path(mal_tar_gz)

    staging = Path(tempfile.mkdtemp(prefix="floden_bunt_stage_"))
    try:
        k1_karta: dict[Path, str] = {}
        k9_karta: dict[Path, str] = {}
        lapp_karta: dict[Path, str] = {}
        indata_karta: dict[Path, str] = {}
        uppstroms_karta: dict[Path, str] = {}

        scenarier = data.get("scenarier")
        if not isinstance(scenarier, Mapping) or not scenarier:
            raise BuntFel("K20-frågan saknar scenarier.")

        for sid, spec in scenarier.items():
            if not isinstance(spec, dict):
                raise BuntFel(f"Scenario '{sid}' är ogiltigt.")
            bas_raw = spec.get("bas")
            if not isinstance(bas_raw, str) or not bas_raw.strip():
                raise BuntFel(f"Scenario '{sid}' saknar 'bas'.")
            bas_src = _res(bas_raw.strip())
            if bas_src not in k1_karta:
                rel_k1 = f"./k1/bas_{len(k1_karta)}"
                _kopiera_träd_utan_symlankar(bas_src, staging / rel_k1.removeprefix("./"))
                k1_karta[bas_src] = rel_k1
            spec["bas"] = k1_karta[bas_src]

            k9_raw = spec.get("k9")
            if k9_raw is not None:
                k9_list = [k9_raw] if isinstance(k9_raw, str) else list(k9_raw)
                ny_k9: list[str] = []
                for p_str in k9_list:
                    src = _res(str(p_str))
                    if src not in k9_karta:
                        rel_k9 = f"./k9/{len(k9_karta)}_{src.name}"
                        _kopiera_träd_utan_symlankar(src, staging / rel_k9.removeprefix("./"))
                        k9_karta[src] = rel_k9
                    ny_k9.append(k9_karta[src])
                spec["k9"] = ny_k9

            lappar_raw = spec.get("lappar")
            if lappar_raw is not None:
                ny_lappar: list[str] = []
                for p_str in list(lappar_raw):
                    src = _res(str(p_str))
                    if src not in lapp_karta:
                        l_idx = len(lapp_karta)
                        rel_lapp = f"./lappar/{l_idx}_{src.name}"
                        mal_lapp = staging / rel_lapp.removeprefix("./")
                        mal_lapp.parent.mkdir(parents=True, exist_ok=True)
                        lapp_data = json.loads(src.read_text(encoding="utf-8"))
                        if isinstance(lapp_data, dict):
                            for y_idx, yta in enumerate(lapp_data.get("hojdytor") or []):
                                if (
                                    isinstance(yta, dict)
                                    and isinstance(yta.get("landxml"), str)
                                    and yta["landxml"].strip()
                                ):
                                    lxml_p = Path(yta["landxml"].strip())
                                    lxml_src = (
                                        lxml_p if lxml_p.is_absolute() else src.parent / lxml_p
                                    ).resolve()
                                    lxml_namn = f"{l_idx}_{y_idx}_{lxml_src.name}"
                                    _kopiera_träd_utan_symlankar(
                                        lxml_src, staging / "lappar" / lxml_namn
                                    )
                                    yta["landxml"] = f"./{lxml_namn}"
                        mal_lapp.write_text(
                            json.dumps(lapp_data, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8",
                        )
                        lapp_karta[src] = rel_lapp
                    ny_lappar.append(lapp_karta[src])
                spec["lappar"] = ny_lappar

        for a in data.get("analyser") or []:
            if not isinstance(a, dict):
                continue
            indata = a.get("indata")
            if isinstance(indata, dict):
                for roll, p_raw in list(indata.items()):
                    src = _res(str(p_raw))
                    if src not in indata_karta:
                        if roll == "geografi" and src.name == "manifest.json":
                            # Bevara `<geo>/<id>/<ver>/manifest.json` + `_lager/<sha>` lokalt.
                            manifest = json.loads(src.read_text(encoding="utf-8"))
                            geo_rot = (
                                src.parents[2]
                                if len(src.parents) >= 3 and (src.parents[2] / "_lager").is_dir()
                                else src.parent
                            )
                            geo_id = str(manifest.get("id", "geo"))
                            geo_ver = str(manifest.get("version", "v1"))
                            mal_manifest = (
                                staging / "indata" / "geo" / geo_id / geo_ver / "manifest.json"
                            )
                            _kopiera_träd_utan_symlankar(src, mal_manifest)
                            for post in (manifest.get("lager") or {}).values():
                                if isinstance(post, Mapping) and isinstance(
                                    post.get("sha256"), str
                                ):
                                    sha = post["sha256"].strip()
                                    l_src = geo_rot / "_lager" / sha
                                    if l_src.is_dir():
                                        _kopiera_träd_utan_symlankar(
                                            l_src, staging / "indata" / "geo" / "_lager" / sha
                                        )
                            indata_karta[src] = f"./indata/geo/{geo_id}/{geo_ver}/manifest.json"
                        else:
                            rel_in = f"./indata/{len(indata_karta)}_{src.name}"
                            _kopiera_träd_utan_symlankar(src, staging / rel_in.removeprefix("./"))
                            indata_karta[src] = rel_in
                    indata[roll] = indata_karta[src]

            param = a.get("parametrar")
            if isinstance(param, dict) and isinstance(param.get("uppstroms_forberakning"), str):
                up_raw = param["uppstroms_forberakning"].strip()
                if up_raw:
                    src = _res(up_raw)
                    if src not in uppstroms_karta:
                        rel_up = f"./uppstroms/{len(uppstroms_karta)}_{src.name}"
                        _kopiera_träd_utan_symlankar(src, staging / rel_up.removeprefix("./"))
                        uppstroms_karta[src] = rel_up
                    param["uppstroms_forberakning"] = uppstroms_karta[src]

        (staging / "fraga.json").write_text(
            json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        sha, storlek = skapa_deterministisk_tar_gz(staging, mal_path, max_filer=eff_max_filer)
        return mal_path, sha, storlek
    except BaseException:
        if skapat_tmp:
            mal_path.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def ladda_upp_indatabunt(
    fraga_fil: Path,
    lagring: ObjektLagring,
    nyckel: str,
) -> tuple[str, str, int]:
    """Packar `fraga_fil` som `.tar.gz` och laddar upp till `lagring` under `nyckel`."""
    ren_nyckel = _normalisera_nyckel(nyckel)
    arkiv, sha, storlek = packa_indatabunt(fraga_fil)
    try:
        max_komp_b, _, _ = las_bunt_granser()
        if storlek > max_komp_b:
            raise BuntFel(
                f"Indatabunten överskrider maxstorlek ({storlek} B > {max_komp_b} B)."
            )
        lagring.ladda_upp_fil(arkiv, ren_nyckel, sha256=sha)
        return ren_nyckel, sha, storlek
    finally:
        arkiv.unlink(missing_ok=True)


def kan_koa_till_arbetare(
    ko: JobbKo,
    uppskattad_tid_s: float = 0.0,
    *,
    klass: str | None = None,
    miljo: Mapping[str, str] | None = None,
    nu: float | None = None,
    pris_mikroeur_per_enhet: int | None = None,
) -> tuple[bool, str | None]:
    """Förkontroll (Fas 2B) för att köa jobb till arbetaren: aktiv, spärr och månadstak."""
    try:
        konfig = las_arbetarserver_konfig(miljo=miljo)
    except ArbetarserverFel as exc:
        return False, str(exc)
    if not konfig.aktiv:
        return False, "Arbetare vid behov är avstängt (FLODEN_ARBETARE_AKTIV=0)."

    eff_klass = klass or konfig.klass
    tid = time.time() if nu is None else float(nu)
    register = ArbetarRegister(ko)
    sparr = register.sparr(eff_klass, tid)
    if sparr is not None:
        return False, f"Arbetarspärr aktiv för klass '{eff_klass}': {sparr[1]}"

    manad = datetime.fromtimestamp(tid, tz=UTC).strftime("%Y-%m")
    bokfort = ko.serverkostnad_manad_mikroeur(manad)
    if bokfort >= konfig.budget_mikroeur:
        return (
            False,
            f"Månadens arbetarbudget ({konfig.budget_eur_per_manad:.2f} EUR) är nådd.",
        )

    if uppskattad_tid_s > konfig.max_livslangd_s:
        return (
            False,
            f"Uppskattad körtid ({uppskattad_tid_s:.0f} s) överstiger arbetarens maxlivslängd.",
        )

    eff_pris = pris_mikroeur_per_enhet
    if eff_pris is None:
        # Använd senast kända timpris för klassen, eller konservativt högsta kända/golvpris
        # (så delat månadstak över olika klasser alltid blockerar nära gränsen).
        rader = register.lista(klass=eff_klass)
        for r in reversed(rader):
            if r.pris_mikroeur_per_enhet is not None and r.pris_mikroeur_per_enhet > 0:
                eff_pris = r.pris_mikroeur_per_enhet
                break
    if eff_pris is None:
        eff_pris = max(
            (
                r.pris_mikroeur_per_enhet
                for r in register.lista()
                if r.pris_mikroeur_per_enhet is not None and r.pris_mikroeur_per_enhet > 0
            ),
            default=60_000,
        )
    if eff_pris > 0:
        enhet_s = 3600
        varsta_enheter = max(1, -(-int(konfig.max_livslangd_s) // enhet_s)) + 1
        if bokfort + varsta_enheter * eff_pris > konfig.budget_mikroeur:
            return (
                False,
                "Månadens bokförda arbetarkostnad plus körningens värsta fall överskrider taket.",
            )

    return True, None


def _lagring_for_app(app: FlodenApiApp) -> ObjektLagring:
    anpassad = getattr(app, "_arbetare_lagring", None)
    if isinstance(anpassad, ObjektLagring):
        return anpassad
    rot = app.konfig_fil.resolve().parent
    konfig_dict: dict[str, Any] = {}
    lokal = rot / "config.local.toml"
    if app.konfig_fil.is_file() or lokal.is_file():
        with contextlib.suppress(KonfigFel):
            konfig_dict = las_konfig(app.konfig_fil, lokal if lokal.is_file() else None)
    lk = las_lagring_konfig(konfig_dict)
    if lk.typ == "lokal" and not lk.rot.is_absolute():
        return LokalLagring(rot / lk.rot)
    return skapa_lagring(lk)


def _sanera_nyttolast_for_arbetare(
    nyttolast: Mapping[str, Any],
    *,
    indata_nyckel: str | None = None,
    indata_sha256: str | None = None,
) -> dict[str, Any]:
    """Returnerar en sanerad nyttolast utan lokala server-sökvägar eller hemligheter."""
    bevarade = (
        "klass",
        "dataklass",
        "korning_id",
        "uppdrag",
        "geografi",
        "geografi_id",
        "geografi_version",
        "regn_m",
        "takvatten",
        "takvatten_andel_ledning",
        "anvand_rust",
        "uppskattad_tid_s",
        "precision",
        "subgrid_faktor",
        "slut_tid_s",
        "fraga_rel",
    )
    ut: dict[str, Any] = {}
    for k in bevarade:
        if k in nyttolast:
            ut[k] = nyttolast[k]
    if indata_nyckel is not None:
        ut["indata_nyckel"] = indata_nyckel
    elif isinstance(nyttolast.get("indata_nyckel"), str):
        ut["indata_nyckel"] = _normalisera_nyckel(nyttolast["indata_nyckel"])
    if indata_sha256 is not None:
        ut["indata_sha256"] = indata_sha256
    elif isinstance(nyttolast.get("indata_sha256"), str):
        ut["indata_sha256"] = nyttolast["indata_sha256"]
    if "fraga_fil" in nyttolast and "fraga_rel" not in ut:
        ut["fraga_rel"] = "fraga.json"
    return ut


def _uppdatera_korning_json(
    app: FlodenApiApp,
    korning_id: str | None,
    *,
    status: str,
    fel: str | None = None,
) -> None:
    if not korning_id or not _KORNING_ID_RE.match(korning_id):
        return
    fragor = app.fragor
    korning_mapp = fragor.korningsmapp / korning_id
    korning_fil = korning_mapp / "korning.json"
    if not korning_fil.is_file():
        return
    try:
        data = json.loads(korning_fil.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return
    if not isinstance(data, dict) or data.get("korning_id") != korning_id:
        return
    nu = _nu_iso()
    data["status"] = status
    if status == "kor":
        data["start"] = data.get("start") or nu
    elif status == "klar":
        data["start"] = data.get("start") or nu
        data["slut"] = nu
        data["fel"] = None
    elif status == "fel":
        data["slut"] = nu
        data["fel"] = fel
    elif status == "ko":
        data["fel"] = fel
    skriv_atomiskt_text(korning_fil, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    with fragor._lock:  # noqa: SLF001 - håller webbkön synkad med disk
        k_obj = fragor._korningar.get(korning_id)  # noqa: SLF001
        if k_obj is not None:
            k_obj.status = status
            k_obj.start = data.get("start")
            k_obj.slut = data.get("slut")
            k_obj.fel = data.get("fel")
            if status in ("klar", "fel"):
                k_obj.plan = None
            with contextlib.suppress(OSError):
                fragor._disk_stampel[korning_id] = korning_fil.stat().st_mtime_ns  # noqa: SLF001


def _installera_katalog_atomiskt(kalla: Path, mal: Path) -> None:
    mal.parent.mkdir(parents=True, exist_ok=True)
    tmp_mal = mal.parent / f".{mal.name}.tmp_{secrets.token_hex(4)}"
    if tmp_mal.exists():
        shutil.rmtree(tmp_mal)
    shutil.copytree(kalla, tmp_mal)
    gammal: Path | None = None
    try:
        if mal.exists():
            gammal = mal.parent / f".{mal.name}.old_{secrets.token_hex(4)}"
            os.replace(mal, gammal)
        os.replace(tmp_mal, mal)
    except BaseException:
        if gammal is not None and gammal.exists() and not mal.exists():
            with contextlib.suppress(OSError):
                os.replace(gammal, mal)
        shutil.rmtree(tmp_mal, ignore_errors=True)
        raise
    if gammal is not None and gammal.exists():
        shutil.rmtree(gammal, ignore_errors=True)


def _sammanfoga_resultatcache(kalla_cache: Path, mal_cache: Path) -> None:
    if not kalla_cache.is_dir():
        return
    for slag in ("jobb", "scenarier"):
        slag_src = kalla_cache / slag
        if not slag_src.is_dir():
            continue
        for prefix_dir in slag_src.iterdir():
            if not prefix_dir.is_dir() or len(prefix_dir.name) != 2:
                continue
            for post_dir in prefix_dir.iterdir():
                if not post_dir.is_dir() or not (post_dir / ".klar").is_file():
                    continue
                nyckel = post_dir.name
                if len(nyckel) != 64 or any(c not in "0123456789abcdef" for c in nyckel):
                    continue
                mal_post = mal_cache / slag / nyckel[:2] / nyckel
                if (mal_post / ".klar").is_file():
                    continue
                mal_post.parent.mkdir(parents=True, exist_ok=True)
                tmp_post = mal_post.parent / f".{nyckel[:12]}-{secrets.token_hex(4)}"
                shutil.copytree(post_dir, tmp_post)
                try:
                    if mal_post.exists() and not (mal_post / ".klar").is_file():
                        shutil.rmtree(mal_post, ignore_errors=True)
                    try:
                        tmp_post.rename(mal_post)
                    except OSError:
                        if not (mal_post / ".klar").is_file():
                            raise
                finally:
                    shutil.rmtree(tmp_post, ignore_errors=True)


def _tolka_json_kropp(kropp: bytes) -> dict[str, Any]:
    if not kropp.strip():
        return {}
    try:
        obj = json.loads(kropp.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}", status_kod=400) from exc
    if not isinstance(obj, dict):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.", status_kod=400)
    return obj


def _krav_anonymt_id(payload: Mapping[str, Any], falt: str) -> str:
    val = payload.get(falt)
    if not isinstance(val, str) or not _ANONYMT_ID_RE.match(val.strip()):
        raise FlodenWebbFel(f"Ogiltigt eller saknat '{falt}'.", status_kod=400)
    return val.strip()


def _lease_sekunder(payload: Mapping[str, Any]) -> int:
    raw = payload.get("lease_s")
    if raw is None:
        return STANDARD_LEASE_SEKUNDER
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise FlodenWebbFel("Fältet 'lease_s' måste vara ett heltal > 0.", status_kod=400)
    return int(raw)


def _handle_lease(
    app: FlodenApiApp,
    payload: Mapping[str, Any],
    rubriker: Mapping[str, str],
) -> tuple[int, dict[str, str], bytes]:
    arbetare_id = _krav_anonymt_id(payload, "arbetare_id")
    verifiera_arbetartoken(rubriker, arbetare_id=arbetare_id)
    lease_s = _lease_sekunder(payload)
    typer_raw = payload.get("typer")
    typer: list[str] | None = None
    if typer_raw is not None:
        if (
            not isinstance(typer_raw, list)
            or not typer_raw
            or not all(isinstance(t, str) and t in TILLATNA_JOBBTYPER for t in typer_raw)
        ):
            raise FlodenWebbFel(
                "Fältet 'typer' måste vara en icke-tom lista av giltiga jobbtyper.",
                status_kod=400,
            )
        typer = [str(t) for t in typer_raw]

    ko = app.fragor._jobbko()  # noqa: SLF001 - delar samma JobbKo-databas som webbkön
    ko.atertag_utgangna_leasar()

    rot = app.konfig_fil.resolve().parent
    kv_rot = app._kartverktyg_fragedir().parent  # noqa: SLF001
    konfig_dict: dict[str, Any] = {}
    lokal = rot / "config.local.toml"
    if app.konfig_fil.is_file() or lokal.is_file():
        with contextlib.suppress(KonfigFel):
            konfig_dict = las_konfig(app.konfig_fil, lokal if lokal.is_file() else None)
    extra_oppna = [app.fragor.demomapp] if app.fragor.demomapp is not None else []

    def _urval(jobb: JobbPost) -> bool:
        orsak = sparr_orsak_indata_for_arbetare(
            jobb.nyttolast,
            rot=rot,
            kv_rot=kv_rot,
            extra_oppna=extra_oppna,
            konfig=konfig_dict,
            geomapp=app.geomapp,
            projektmapp=app.projektmapp,
            projekt_id=jobb.projekt_id,
            krav_dataklass_falt=True,
        )
        if orsak is not None:
            _logg.info("Jobb %s spärrat för molnarbetare: %s", jobb.jobb_id, orsak)
            return False
        return True

    try:
        jobb = ko.hamta_nasta(arbetare_id, lease_sekunder=lease_s, typer=typer, urval=_urval)
    except JobbKoFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    if jobb is None:
        return 204, {"Cache-Control": "no-store"}, b""

    lagring = _lagring_for_app(app)
    indata_urler: dict[str, dict[str, Any]] = {}
    eff_indata_nyckel: str | None = None
    eff_indata_sha: str | None = None

    raw_nyckel = jobb.nyttolast.get("indata_nyckel")
    if isinstance(raw_nyckel, str) and raw_nyckel.strip():
        if raw_nyckel.strip().startswith("/"):
            raise FlodenWebbFel("Ogiltig indata_nyckel i jobbnyttolast.", status_kod=400)
        try:
            eff_indata_nyckel = _normalisera_nyckel(raw_nyckel.strip())
            sha_val = str(jobb.nyttolast.get("indata_sha256", "")).strip()
            storlek = lagring.objekt_storlek(eff_indata_nyckel)
            get_url = lagring.presigned_url(eff_indata_nyckel, giltig_s=INDATA_PRESIGNED_GILTIG_S)
        except ObjektLagringFel as exc:
            with contextlib.suppress(LeaseOgiltigFel):
                ko.misslyckas(
                    jobb.jobb_id,
                    arbetare_id,
                    f"Kunde inte skapa indata-URL: {sanera_feltext(exc)}",
                    aterko_om_forsok_kvar=True,
                )
            raise FlodenWebbFel(
                f"Kunde inte förbereda indata för arbetare: {exc}", status_kod=500
            ) from exc
        indata_urler[eff_indata_nyckel] = {
            "get_url": get_url,
            "sha256": sha_val,
            "storlek_byte": storlek,
        }
        eff_indata_sha = sha_val
    elif (
        isinstance(jobb.nyttolast.get("fraga_fil"), str)
        and str(jobb.nyttolast["fraga_fil"]).strip()
    ):
        fraga_p = Path(str(jobb.nyttolast["fraga_fil"]).strip())
        if not fraga_p.is_absolute():
            fraga_p = (rot / fraga_p).resolve()
        mal_nyckel = f"arbetare/indata/{jobb.jobb_id}/indata.tar.gz"
        try:
            eff_indata_nyckel, eff_indata_sha, storlek = ladda_upp_indatabunt(
                fraga_p, lagring, mal_nyckel
            )
            get_url = lagring.presigned_url(eff_indata_nyckel, giltig_s=INDATA_PRESIGNED_GILTIG_S)
        except (BuntFel, ObjektLagringFel) as exc:
            with contextlib.suppress(LeaseOgiltigFel):
                ko.misslyckas(
                    jobb.jobb_id,
                    arbetare_id,
                    f"Kunde inte packa indata: {sanera_feltext(exc)}",
                    aterko_om_forsok_kvar=True,
                )
            raise FlodenWebbFel(
                f"Kunde inte packa indata för arbetare: {exc}", status_kod=500
            ) from exc
        indata_urler[eff_indata_nyckel] = {
            "get_url": get_url,
            "sha256": eff_indata_sha,
            "storlek_byte": storlek,
        }

    resultat_nyckel_raw = jobb.nyttolast.get("resultat_nyckel")
    resultat_nyckel = (
        _normalisera_nyckel(resultat_nyckel_raw)
        if isinstance(resultat_nyckel_raw, str) and resultat_nyckel_raw.strip()
        else f"arbetare/resultat/{jobb.jobb_id}/resultat.tar.gz"
    )
    try:
        put_url = lagring.presigned_put_url(resultat_nyckel, giltig_s=RESULTAT_PRESIGNED_GILTIG_S)
    except ObjektLagringFel as exc:
        with contextlib.suppress(LeaseOgiltigFel):
            ko.misslyckas(
                jobb.jobb_id,
                arbetare_id,
                f"Kunde inte skapa resultat-URL: {sanera_feltext(exc)}",
                aterko_om_forsok_kvar=True,
            )
        raise FlodenWebbFel(f"Kunde inte skapa uppladdnings-URL: {exc}", status_kod=500) from exc

    korning_id = jobb.nyttolast.get("korning_id")
    if isinstance(korning_id, str):
        _uppdatera_korning_json(app, korning_id, status="kor")

    sanerad = _sanera_nyttolast_for_arbetare(
        jobb.nyttolast,
        indata_nyckel=eff_indata_nyckel,
        indata_sha256=eff_indata_sha,
    )
    return _json_svar(
        200,
        {
            "jobb_id": jobb.jobb_id,
            "typ": jobb.typ,
            "projekt_id": jobb.projekt_id,
            "nyttolast": sanerad,
            "lease_utgar_utc": jobb.lease_utgar_utc,
            "indata_urler": indata_urler,
            "resultat_url": {
                "put_url": put_url,
                "nyckel": resultat_nyckel,
                "max_giltig_s": RESULTAT_PRESIGNED_GILTIG_S,
            },
        },
    )


def _handle_heartbeat(
    app: FlodenApiApp,
    jobb_id: str,
    payload: Mapping[str, Any],
    rubriker: Mapping[str, str],
) -> tuple[int, dict[str, str], bytes]:
    arbetare_id = _krav_anonymt_id(payload, "arbetare_id")
    verifiera_arbetartoken(rubriker, arbetare_id=arbetare_id)
    lease_s = _lease_sekunder(payload)
    ko = app.fragor._jobbko()  # noqa: SLF001
    try:
        post = ko.fornya_lease(jobb_id, arbetare_id, lease_sekunder=lease_s)
    except LeaseOgiltigFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=409) from exc
    except JobbKoFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc
    return _json_svar(
        200,
        {
            "jobb_id": post.jobb_id,
            "status": post.status,
            "lease_utgar_utc": post.lease_utgar_utc,
        },
    )


def _handle_slutfor(
    app: FlodenApiApp,
    jobb_id: str,
    payload: Mapping[str, Any],
    rubriker: Mapping[str, str],
) -> tuple[int, dict[str, str], bytes]:
    arbetare_id = _krav_anonymt_id(payload, "arbetare_id")
    verifiera_arbetartoken(rubriker, arbetare_id=arbetare_id)

    ko = app.fragor._jobbko()  # noqa: SLF001
    try:
        jobb = ko.hamta_jobb(jobb_id)
    except JobbKoFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc
    if jobb is None:
        raise FlodenWebbFel(f"Okänt jobb {jobb_id}.", status_kod=404)
    if jobb.status != "pagaende" or jobb.arbetare_id != arbetare_id:
        raise FlodenWebbFel(
            f"Jobb {jobb_id} ägs inte aktivt av arbetare {arbetare_id}.",
            status_kod=409,
        )
    nu_ts = float(ko._klocka())  # noqa: SLF001
    if jobb.lease_utgar_utc is None or jobb.lease_utgar_utc <= nu_ts:
        raise FlodenWebbFel(f"Lease har löpt ut för jobb {jobb_id}.", status_kod=409)

    raw_nyckel = payload.get("resultat_nyckel")
    if not isinstance(raw_nyckel, str) or not raw_nyckel.strip():
        raise FlodenWebbFel("Fältet 'resultat_nyckel' krävs.", status_kod=400)
    try:
        res_nyckel = _normalisera_nyckel(raw_nyckel.strip())
    except ObjektLagringFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    forvantad_nyckel = (
        _normalisera_nyckel(str(jobb.nyttolast["resultat_nyckel"]))
        if isinstance(jobb.nyttolast.get("resultat_nyckel"), str)
        and str(jobb.nyttolast["resultat_nyckel"]).strip()
        else f"arbetare/resultat/{jobb.jobb_id}/resultat.tar.gz"
    )
    if res_nyckel != forvantad_nyckel:
        raise FlodenWebbFel(
            "resultat_nyckel stämmer inte med jobbets tilldelade målnyckel.",
            status_kod=403,
        )

    sha_raw = payload.get("resultat_sha256")
    if not isinstance(sha_raw, str) or not _SHA256_RE.match(sha_raw.strip().lower()):
        raise FlodenWebbFel("Fältet 'resultat_sha256' måste vara 64 hex-tecken.", status_kod=400)
    res_sha = sha_raw.strip().lower()

    kostnad_raw = payload.get("faktisk_kostnad_sek", 0.0)
    if isinstance(kostnad_raw, bool) or not isinstance(kostnad_raw, int | float):
        raise FlodenWebbFel("faktisk_kostnad_sek måste vara ett tal >= 0.", status_kod=400)
    kostnad_sek = float(kostnad_raw)

    meta_raw = payload.get("resultat_meta")
    if meta_raw is None:
        meta_raw = payload.get("matvarden")
    if meta_raw is not None and not isinstance(meta_raw, Mapping):
        raise FlodenWebbFel("resultat_meta/matvarden måste vara ett objekt.", status_kod=400)

    lagring = _lagring_for_app(app)
    max_res_bytes = _max_resultat_bytes()
    _, max_upp_bytes, max_filer = las_bunt_granser()
    try:
        obj_bytes = lagring.objekt_storlek(res_nyckel)
    except ObjektLagringFel as exc:
        raise FlodenWebbFel(
            f"Kunde inte kontrollera resultatobjektet: {exc}", status_kod=422
        ) from exc
    if obj_bytes > max_res_bytes:
        raise FlodenWebbFel(
            f"Resultatbunten ({obj_bytes} B) överskrider maxgränsen ({max_res_bytes} B).",
            status_kod=413,
        )

    tmp_rot = Path(tempfile.mkdtemp(prefix=f"floden_slutfor_{jobb_id}_"))
    try:
        arkiv = tmp_rot / "resultat.tar.gz"
        try:
            lagring.ladda_ner_fil(res_nyckel, arkiv)
        except ObjektLagringFel as exc:
            raise FlodenWebbFel(f"Kunde inte hämta resultatbunt: {exc}", status_kod=422) from exc
        faktisk_sha = sha256_fil(arkiv)
        if faktisk_sha.lower() != res_sha:
            raise FlodenWebbFel(
                f"SHA-256-avvikelse för resultatbunt: förväntade {res_sha}, fick {faktisk_sha}.",
                status_kod=422,
            )
        staging = tmp_rot / "staging"
        try:
            packa_upp_tar_gz_sakert(
                arkiv,
                staging,
                max_komprimerad_bytes=max_res_bytes,
                max_uppackad_bytes=max_upp_bytes,
                max_filer=max_filer,
                forvantad_sha256=res_sha,
            )
        except BuntFel as exc:
            raise FlodenWebbFel(f"Ogiltig resultatbunt: {exc}", status_kod=422) from exc

        korning_id = jobb.nyttolast.get("korning_id")
        ut_mal: Path | None = None
        if isinstance(korning_id, str) and _KORNING_ID_RE.match(korning_id):
            ut_mal = app.fragor.korningsmapp / korning_id / "resultat"
        elif (
            isinstance(jobb.nyttolast.get("ut_mapp"), str)
            and str(jobb.nyttolast["ut_mapp"]).strip()
        ):
            ut_mal = Path(str(jobb.nyttolast["ut_mapp"]).strip())

        tmp_ut_mal: Path | None = None
        if ut_mal is not None:
            res_kalla = staging / "resultat" if (staging / "resultat").is_dir() else staging
            ut_mal.parent.mkdir(parents=True, exist_ok=True)
            tmp_ut_mal = ut_mal.parent / f".{ut_mal.name}.tmp_{secrets.token_hex(4)}"
            if tmp_ut_mal.exists():
                shutil.rmtree(tmp_ut_mal)
            shutil.copytree(res_kalla, tmp_ut_mal)

        try:
            post = ko.slutfor(
                jobb_id,
                arbetare_id,
                kostnad_sek,
                resultat_meta=dict(meta_raw) if meta_raw is not None else None,
            )
        except PiiForbjudetFel as exc:
            if tmp_ut_mal is not None:
                shutil.rmtree(tmp_ut_mal, ignore_errors=True)
            raise FlodenWebbFel(str(exc), status_kod=422) from exc
        except LeaseOgiltigFel as exc:
            if tmp_ut_mal is not None:
                shutil.rmtree(tmp_ut_mal, ignore_errors=True)
            raise FlodenWebbFel(str(exc), status_kod=409) from exc
        except JobbKoFel as exc:
            if tmp_ut_mal is not None:
                shutil.rmtree(tmp_ut_mal, ignore_errors=True)
            raise FlodenWebbFel(str(exc), status_kod=400) from exc

        if ut_mal is not None and tmp_ut_mal is not None:
            gammal: Path | None = None
            try:
                if ut_mal.exists():
                    gammal = ut_mal.parent / f".{ut_mal.name}.old_{secrets.token_hex(4)}"
                    os.replace(ut_mal, gammal)
                os.replace(tmp_ut_mal, ut_mal)
            except BaseException:
                if gammal is not None and gammal.exists() and not ut_mal.exists():
                    with contextlib.suppress(OSError):
                        os.replace(gammal, ut_mal)
                shutil.rmtree(tmp_ut_mal, ignore_errors=True)
                raise
            if gammal is not None and gammal.exists():
                shutil.rmtree(gammal, ignore_errors=True)

        if (staging / "cache").is_dir():
            _sammanfoga_resultatcache(staging / "cache", app.fragor.cache().rot)

        if isinstance(korning_id, str):
            _uppdatera_korning_json(app, korning_id, status="klar")
    finally:
        shutil.rmtree(tmp_rot, ignore_errors=True)

    return _json_svar(
        200,
        {
            "jobb_id": post.jobb_id,
            "status": post.status,
            "avslutad_utc": post.avslutad_utc,
        },
    )


def _handle_misslyckad(
    app: FlodenApiApp,
    jobb_id: str,
    payload: Mapping[str, Any],
    rubriker: Mapping[str, str],
) -> tuple[int, dict[str, str], bytes]:
    arbetare_id = _krav_anonymt_id(payload, "arbetare_id")
    verifiera_arbetartoken(rubriker, arbetare_id=arbetare_id)

    fel_raw = payload.get("feltext")
    if fel_raw is None:
        fel_raw = payload.get("fel")
    ren_fel = sanera_feltext(str(fel_raw or "Okänt fel rapporterat av arbetare."))

    kostnad_raw = payload.get("faktisk_kostnad_sek", 0.0)
    if isinstance(kostnad_raw, bool) or not isinstance(kostnad_raw, int | float):
        raise FlodenWebbFel("faktisk_kostnad_sek måste vara ett tal >= 0.", status_kod=400)
    kostnad_sek = float(kostnad_raw)

    aterko_raw = payload.get("aterko_om_forsok_kvar")
    if aterko_raw is None:
        aterko_raw = payload.get("aterkoa", False)
    if not isinstance(aterko_raw, bool):
        raise FlodenWebbFel("aterko_om_forsok_kvar måste vara boolean.", status_kod=400)

    ko = app.fragor._jobbko()  # noqa: SLF001
    try:
        post = ko.misslyckas(
            jobb_id,
            arbetare_id,
            ren_fel,
            faktisk_kostnad_sek=kostnad_sek,
            aterko_om_forsok_kvar=aterko_raw,
        )
    except LeaseOgiltigFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=409) from exc
    except JobbKoFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    korning_id = post.nyttolast.get("korning_id")
    if isinstance(korning_id, str):
        if post.status == "ko":
            _uppdatera_korning_json(app, korning_id, status="ko", fel=ren_fel)
        else:
            _uppdatera_korning_json(app, korning_id, status="fel", fel=ren_fel)

    return _json_svar(
        200,
        {
            "jobb_id": post.jobb_id,
            "status": post.status,
            "forsok": post.forsok,
            "max_forsok": post.max_forsok,
        },
    )


def hantera_arbetare_http(
    app: FlodenApiApp,
    metod: str,
    sokvag: str,
    rubriker: Mapping[str, str],
    las_kropp: Callable[[], bytes],
) -> tuple[int, list[tuple[str, str]], bytes]:
    """Hanterar `/api/arbetare/*` utan session/CORS, med fail-closed `FLODEN_ARBETARE_API_TOKEN`."""
    verb = metod.upper().strip()
    ren_sokvag = urllib.parse.urlsplit(sokvag).path.rstrip("/") or "/"
    try:
        # Autentisering prövas alltid först (fail-closed även vid fel metod/okänd undersökväg).
        verifiera_arbetartoken(rubriker)
        if verb != "POST":
            return _utan_cors(
                _json_svar(405, {"fel": "Metoden är inte tillåten.", "status": 405})
            )
        kropp_bytes = las_kropp()
        payload = _tolka_json_kropp(kropp_bytes)
        delar = [urllib.parse.unquote(d) for d in ren_sokvag.split("/") if d]
        if delar == ["api", "arbetare", "lease"]:
            return _utan_cors(_handle_lease(app, payload, rubriker))
        if len(delar) == 5 and delar[:3] == ["api", "arbetare", "jobb"]:
            jobb_id, atgard = delar[3], delar[4]
            if atgard == "heartbeat":
                return _utan_cors(_handle_heartbeat(app, jobb_id, payload, rubriker))
            if atgard == "slutfor":
                return _utan_cors(_handle_slutfor(app, jobb_id, payload, rubriker))
            if atgard == "misslyckad":
                return _utan_cors(_handle_misslyckad(app, jobb_id, payload, rubriker))
        return _utan_cors(
            _json_svar(404, {"fel": f"Okänd endpoint: {verb} {ren_sokvag}", "status": 404})
        )
    except FlodenWebbFel as exc:
        return _utan_cors(
            _json_svar(exc.status_kod, {"fel": str(exc), "status": exc.status_kod})
        )
    except Exception:  # noqa: BLE001 - tydligt svar utan intern stack
        _logg.exception("Oväntat fel i arbetar-API (%s %s)", verb, ren_sokvag)
        return _utan_cors(_json_svar(500, {"fel": "Internt serverfel.", "status": 500}))


__all__ = [
    "FLODEN_ARBETARE_API_TOKEN_ENV",
    "FLODEN_ARBETARE_MAX_RESULTAT_MB_ENV",
    "INDATA_PRESIGNED_GILTIG_S",
    "RESULTAT_PRESIGNED_GILTIG_S",
    "STANDARD_MAX_RESULTAT_MB",
    "ar_oppna_indata_for_arbetare",
    "hantera_arbetare_http",
    "kan_koa_till_arbetare",
    "ladda_upp_indatabunt",
    "packa_indatabunt",
    "sparr_orsak_indata_for_arbetare",
    "verifiera_arbetartoken",
]
