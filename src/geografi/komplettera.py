# ruff: noqa: E501
"""Modulär påfyllning av tilläggslager på en publicerad geografi utan omräkning (Etapp A).

`komplettera_geografi` tar en befintlig publicerad K46-geografi (`<id>@vN`) och bygger
enbart efterfrågade tilläggslager (`trafik`, `nmd`, `vmi`, `tradpunkter`, `skyddad_natur`,
`artfynd_publika`, `vader_luft`) innehållsadresserat i `<geo-rot>/_lager/<sha256>/`.

Kärngarantier:
1. **0 omräkning & 0 byte duplicering:** `k1_rutnat`, `sankgraf_k2`, `horisont`, `radata` och
   alla ej berörda tilläggslager kopieras med exakta oförändrade SHA-256-pekare (inklusive
   S3-fält som `lagring`, `kommun`, `rutindex_fil` och `rutindex_sha256`). Inga K1-,
   sänkgraf- eller horisontbyggare anropas någonsin.
2. **K38 fail-closed:** Om basgeografin eller något nytt/uppdaterat tilläggslager är stängt
   (t.ex. `trad_fil` utan `--villkor-kontrollerade` eller licens `intern`) sätts
   `oppen_for_mcp = False` och stängd `oppenhet.toml`. Om bas och samtliga lager är öppna
   bevaras `oppen_for_mcp = True` och öppen `oppenhet.toml`.
3. **Oföränderlig historik:** Skriver ny `v(N+1)` med additiva metadata (`bas_version`,
   `andrade_lager`), bevarar basens godkända `kvalitetsgrind` och arkiverar tidigare
   publicerade versioner via sidofilen `status.json` (befintliga projekt på `vN` påverkas inte).
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gemensamt.hash import sha256_fil
from geografi.markunderlag import STANDARD_TRAD_NATVERK, bygg_markunderlag
from geografi.modell import (
    MANIFEST_NAMN,
    STATUS_PUBLICERAD,
    STATUS_UTKAST,
    GeografiFel,
    arkivera_publicerade_versioner,
    lager_mapp,
    las_manifest,
    manifest_status,
    nasta_version,
    skriv_manifest,
    tolka_ref,
    versionsmapp,
)
from kommuner.konfig import (
    _REPO_ROT,
    KommunKonfig,
    KommunKonfigFel,
    hitta_kommun_for_geografi,
    las_kommun,
)
from kommuner.skapa import _strangaste_licens, skriv_oppenhet_toml

Skriv = Callable[[str], None]
_VERSION_RE = re.compile(r"^v[1-9][0-9]*$")
_KANDA_OPPNA_LICENSER = frozenset(
    {"CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0", "ODbL-1.0", "ODC-By-1.0", "PDDL-1.0"}
)
_LICENS_NORMALISERING = {
    "CC0": "CC0-1.0",
    "CC-0": "CC0-1.0",
    "CC BY 4.0 / CC0": "CC-BY-4.0",
}


@dataclass(frozen=True)
class KompletteraResultat:
    """Resultat från `komplettera_geografi`: ny oföränderlig `v(N+1)` med 0 omräkning."""

    ref: str
    bas_ref: str
    bas_version: str
    version: str
    manifest_fil: Path
    manifest_sha256: str
    status: str
    andrade_lager: tuple[str, ...]
    bevarade_lager: tuple[str, ...]
    arkiverade_versioner: tuple[str, ...]
    oppen_for_mcp: bool
    varningar: tuple[str, ...]


def _normalisera_spdx(licens: str) -> str:
    ren = licens.strip()
    return _LICENS_NORMALISERING.get(ren, ren)


def _las_oppenhet_fil(mapp: Path) -> tuple[bool, str | None] | None:
    """Läser `(oppen, licens)` ur `<mapp>/oppenhet.toml`, eller `None` om filen saknas."""
    fil = mapp / "oppenhet.toml"
    if not fil.is_file():
        return None
    try:
        with fil.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return (False, None)
    lic_ra = data.get("licens")
    lic = str(lic_ra).strip() if isinstance(lic_ra, str) and lic_ra.strip() else None
    return (data.get("oppen") is True, lic)


def _los_kommun_valfri(
    geo_id: str,
    bas_manifest: Mapping[str, Any],
    *,
    kommun: KommunKonfig | None,
    konfig_rot: Path | None,
) -> KommunKonfig | None:
    if kommun is not None:
        return kommun
    kandidater = [r for r in (konfig_rot, _REPO_ROT) if r is not None]
    for rot in kandidater:
        try:
            return hitta_kommun_for_geografi(geo_id, rot=rot)
        except KommunKonfigFel:
            pass
        kid = bas_manifest.get("kommun")
        if isinstance(kid, str) and kid.strip():
            try:
                return las_kommun(kid.strip(), rot=rot)
            except KommunKonfigFel:
                pass
    return None


def _las_rektangel4(varde: Any, namn: str) -> tuple[float, float, float, float]:
    if not isinstance(varde, list | tuple) or len(varde) != 4:
        raise GeografiFel(f"Ogiltig {namn} i geografimanifestet.")
    return (float(varde[0]), float(varde[1]), float(varde[2]), float(varde[3]))


def _validera_rutindex_filnamn(namn: str) -> str:
    if not namn or "/" in namn or "\\" in namn or ".." in namn or Path(namn).name != namn:
        raise GeografiFel(f"Ogiltigt rutindex_fil-namn '{namn}' i manifestet.")
    return namn


def _kontrollera_bas_publicerad(geo_rot: Path, ref: str, manifest: Mapping[str, Any]) -> None:
    """Verifierar att basgeografin är publicerad och inte har underkänd kvalitetsgrind."""
    from kommuner.projekt import ar_geografi_grind_underkand

    if manifest_status(manifest) == STATUS_UTKAST:
        raise GeografiFel(
            f"Geografin {ref} har status 'utkast' och kan inte kompletteras. "
            "Publicera geografin (floden geografi publicera) först."
        )
    if ar_geografi_grind_underkand(geo_rot, manifest):
        raise GeografiFel(
            f"Geografin {ref} har underkänd kvalitetsgrind och kan inte kompletteras. "
            "Åtgärda grundgeografin och publicera en godkänd version först."
        )


def _bedom_k38_oppenhet(
    *,
    geo_rot: Path,
    bas_dir: Path,
    bas_manifest: Mapping[str, Any],
    nya_lager: Mapping[str, Any],
    andrade_lager: list[str],
    stangd_baskarta: bool,
) -> tuple[bool, str, str]:
    """Fail-closed K38-bedömning för ny kompletterad version.

    Returnerar `(oppen_for_mcp, spdx_licens, anledning)`.
    """
    bas_oppen = bas_manifest.get("oppen_for_mcp") is True and not stangd_baskarta
    bas_opp_fil = _las_oppenhet_fil(bas_dir)
    stangda_orsaker: list[str] = []
    if bas_opp_fil is None:
        # P2-2 fail-closed: saknad oppenhet.toml på disk får ALDRIG tolkas som öppen!
        bas_oppen = False
        stangda_orsaker.append("basgeografin saknar oppenhet.toml")
    elif not bas_opp_fil[0]:
        bas_oppen = False
    else:
        bas_lic_norm = _normalisera_spdx(bas_opp_fil[1]) if bas_opp_fil[1] else None
        if bas_lic_norm not in _KANDA_OPPNA_LICENSER:
            bas_oppen = False
            stangda_orsaker.append("basgeografins oppenhet.toml saknar känd öppen licens")

    if stangd_baskarta:
        stangda_orsaker.append("grundgeografin bygger på en lokal/stängd baskarta")
    elif not bas_oppen and not stangda_orsaker:
        stangda_orsaker.append("basgeografin är stängd för MCP")

    oppna_licenser: list[str] = []
    kallor = bas_manifest.get("kallor")
    if isinstance(kallor, Mapping):
        for nyckel in ("hojd", "lantmateriet", "byggnader"):
            post = kallor.get(nyckel)
            if isinstance(post, Mapping) and isinstance(post.get("licens"), str):
                norm = _normalisera_spdx(post["licens"])
                if norm == "intern":
                    stangda_orsaker.append(f"baskällan '{nyckel}' har licens 'intern'")
                elif norm in _KANDA_OPPNA_LICENSER:
                    oppna_licenser.append(norm)

    for namn, post in nya_lager.items():
        if namn == "radata" or not isinstance(post, Mapping):
            continue
        if post.get("lagring") == "s3":
            continue
        sha = post.get("sha256")
        if not isinstance(sha, str) or not sha:
            if namn in andrade_lager:
                stangda_orsaker.append(f"tilläggslagret '{namn}' saknar sha256")
            continue
        lmapp = geo_rot / "_lager" / sha
        opp_info = _las_oppenhet_fil(lmapp)
        if namn in andrade_lager:
            # Nya/uppdaterade lager måste uttryckligen vara markerade som öppna (fail-closed).
            if opp_info is None:
                stangda_orsaker.append(f"tilläggslagret '{namn}' saknar oppenhet.toml")
            else:
                lag_oppen, lag_lic = opp_info
                norm_lic = _normalisera_spdx(lag_lic) if lag_lic else None
                if not lag_oppen or norm_lic == "intern":
                    stangda_orsaker.append(f"tilläggslagret '{namn}' är stängt för MCP")
                elif norm_lic in _KANDA_OPPNA_LICENSER:
                    oppna_licenser.append(norm_lic)
        elif opp_info is not None:
            lag_oppen, lag_lic = opp_info
            norm_lic = _normalisera_spdx(lag_lic) if lag_lic else None
            if not lag_oppen or norm_lic == "intern":
                stangda_orsaker.append(f"befintligt lager '{namn}' är stängt för MCP")
            elif norm_lic in _KANDA_OPPNA_LICENSER:
                oppna_licenser.append(norm_lic)

    if stangda_orsaker:
        lic = "intern" if stangd_baskarta else (_strangaste_licens(oppna_licenser) if oppna_licenser else "intern")
        return False, lic, f"Stängt för MCP (K38 fail-closed): {'; '.join(dict.fromkeys(stangda_orsaker))}."

    lic = _strangaste_licens(oppna_licenser) if oppna_licenser else "CC0-1.0"
    return (
        True,
        lic,
        "Basgeografi och samtliga tilläggslager har kontrollerade öppna villkor (K38): öppet för MCP.",
    )


def _bygg_vader_fran_befintligt_med_ny_bakgrund(
    geo_rot: Path,
    bygge: Path,
    karna: tuple[float, float, float, float],
    bef_vader_post: Mapping[str, Any],
    luft_bakgrund_fil: Path,
    *,
    villkor_kontrollerade: bool,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Uppdaterar enbart urban bakgrundsluft i befintligt `lager.vader_luft` utan ny SMHI-hämtning."""
    from data_inlasning.smhi_luft_strang import las_bakgrund_luft_fil
    from geografi.vader_lager import (
        FIL_UTCI_SOMMAR,
        FIL_VADER_TIMSERIE_GZ,
        FIL_VINDROS,
        bygg_vader_lager,
    )

    sha = str(bef_vader_post["sha256"])
    lmapp = lager_mapp(geo_rot, sha)
    vindros = json.loads((lmapp / FIL_VINDROS).read_text(encoding="utf-8"))
    utci = json.loads((lmapp / FIL_UTCI_SOMMAR).read_text(encoding="utf-8"))
    timserie_fil = lmapp / FIL_VADER_TIMSERIE_GZ
    bakgrund = las_bakgrund_luft_fil(luft_bakgrund_fil)
    return bygg_vader_lager(
        geo_rot,
        bygge,
        karna,
        vindros=vindros,
        utci_sommar=utci,
        bakgrund_luft=bakgrund,
        vader_timserie_csv=timserie_fil if timserie_fil.is_file() else None,
        villkor_kontrollerade=villkor_kontrollerade,
        station_avstand_km=vindros.get("station_avstand_km"),
        ar=vindros.get("ar"),
        period=vindros.get("period"),
        strang=utci.get("strang"),
        kallor_sha256=utci.get("kallor_sha256"),
    )


def komplettera_geografi(
    geo_rot: Path | str,
    ref: str,
    *,
    trafik_fil: Path | None = None,
    hamta_trafikverket: bool = False,
    trafik_fran_baskarta: bool = False,
    trafikverket_nyckel: str | None = None,
    nmd_fil: Path | None = None,
    vmi_fil: Path | None = None,
    vmi_lan: str | None = None,
    hamta_skyddad_natur: bool = False,
    hamta_artfynd: bool = False,
    artdatabanken_nyckel: str | None = None,
    hamta_vader_luft: bool = False,
    luft_bakgrund_fil: Path | None = None,
    trad_fil: Path | None = None,
    trad_natverk: str | None = None,
    nmd_troskel_m: float = 3000.0,
    villkor_kontrollerade: bool = False,
    ny_version: str | None = None,
    konto_id: str | None = None,
    konfig: Mapping[str, Any] | None = None,
    konfig_fil: Path | None = None,
    register: Any = None,
    nyckel_forrad: Any = None,
    kommun: KommunKonfig | None = None,
    konfig_rot: Path | None = None,
    trafikverket_hamtare: Any | None = None,
    vader_hamtare: Any | None = None,
    luft_hamtare: Any | None = None,
    skyddad_natur_hamtare: Any | None = None,
    skogsstyrelsen_hamtare: Any | None = None,
    vmi_hamtare: Any | None = None,
    artdatabanken_hamtare: Any | None = None,
    skriv: Skriv = print,
) -> KompletteraResultat:
    """Fyller på nya/uppdaterade tilläggslager på en publicerad geografi med 0 omräkning av K1/sänkgraf/horisont.

    - Nekar alltid `utkast` och grundgeografi med underkänd kvalitetsgrind.
    - Bevarar exakta oförändrade SHA-256-pekare (och ev. S3-`rutindex.json`) för `k1_rutnat`,
      `sankgraf_k2`, `horisont`, `radata` och alla ej berörda lager.
    - Skriver en ny oföränderlig version `v(N+1)` med `"bas_version"` och `"andrade_lager"`,
      K38 fail-closed `oppen_for_mcp`/`oppenhet.toml`, samt arkiverar tidigare publicerade
      versioner via sidofilen `status.json`.
    """
    from data_inlasning.cache import DataInlasningFel
    from geografi.mappa import (
        _hamta_api_nyckel,
        _lankar_fran_gator_gpkg,
        _las_rumslig_trafik_fil,
        _los_kommun_referens_trafik_fil,
        _sammanfatta_vmi_fil,
    )

    grot = Path(geo_rot)
    geo_id, bas_ver = tolka_ref(ref.strip(), tillat_utkast=False)
    bas_ref = f"{geo_id}@{bas_ver}"

    # Kontrollera att minst en tilläggskälla begärts före läsning/nätverk.
    har_begaran = any(
        (
            trafik_fil is not None,
            hamta_trafikverket,
            trafik_fran_baskarta,
            nmd_fil is not None,
            vmi_fil is not None,
            bool((vmi_lan or "").strip()),
            hamta_skyddad_natur,
            hamta_artfynd,
            hamta_vader_luft,
            luft_bakgrund_fil is not None,
            trad_fil is not None,
        )
    )
    if not har_begaran:
        raise GeografiFel(
            "Ange minst en tilläggskälla att komplettera geografin med "
            "(t.ex. trafik_fil, hamta_trafikverket, hamta_skyddad_natur, nmd_fil, vmi_fil, "
            "hamta_vader_luft, hamta_artfynd eller trad_fil)."
        )

    for fil_arg, etikett in (
        (trafik_fil, "Trafik"),
        (nmd_fil, "NMD"),
        (vmi_fil, "VMI"),
        (luft_bakgrund_fil, "Bakgrundsluft"),
        (trad_fil, "Träd"),
    ):
        if fil_arg is not None and not Path(fil_arg).is_file():
            raise GeografiFel(f"{etikett}-filen {fil_arg} finns inte.")

    # Läs basmanifestet utan att hasha om hela K1/horisont-trädet (stöder både lokal och S3!).
    bas_manifest, bas_manifest_sha = las_manifest(grot, bas_ref, verifiera=False)
    _kontrollera_bas_publicerad(grot, bas_ref, bas_manifest)

    bas_lager_ra = bas_manifest.get("lager")
    if not isinstance(bas_lager_ra, Mapping):
        raise GeografiFel(f"Geografin {bas_ref} saknar lagersektion i manifestet.")
    k1_info = bas_lager_ra.get("k1_rutnat")
    if not isinstance(k1_info, Mapping) or not isinstance(k1_info.get("sha256"), str) or not k1_info["sha256"]:
        raise GeografiFel(f"Geografin {bas_ref} saknar giltigt lager.k1_rutnat.")

    ar_s3 = k1_info.get("lagring") == "s3"
    bas_dir = versionsmapp(grot, geo_id, bas_ver)
    rutindex_src: Path | None = None
    rutindex_namn: str | None = None
    if ar_s3:
        raw_rfil = k1_info.get("rutindex_fil") or "rutindex.json"
        if not isinstance(raw_rfil, str) or not raw_rfil.strip():
            raise GeografiFel(f"S3-geografin {bas_ref} saknar giltigt rutindex_fil i manifestet.")
        rutindex_namn = _validera_rutindex_filnamn(raw_rfil.strip())
        kand_ri = bas_dir / rutindex_namn
        if kand_ri.is_symlink() or not kand_ri.is_file():
            raise GeografiFel(
                f"S3-geografin {bas_ref} saknar rutindexfilen '{rutindex_namn}' i versionsmappen."
            )
        forv_sha = k1_info.get("rutindex_sha256")
        if isinstance(forv_sha, str) and forv_sha and sha256_fil(kand_ri).lower() != forv_sha.lower():
            raise GeografiFel(
                f"Rutindex '{rutindex_namn}' i {bas_ref} har ändrad sha256."
            )
        rutindex_src = kand_ri
    else:
        # Snabb O(1)-kontroll att K1-mappen finns utan att räkna om eller läsa rasterdata.
        lager_mapp(grot, str(k1_info["sha256"]))

    if ny_version is None:
        mal_version = nasta_version(grot, geo_id)
    else:
        if not _VERSION_RE.match(ny_version):
            raise GeografiFel(
                f"Ogiltig målversion '{ny_version}'; förväntade formatet v<nummer>, t.ex. v2."
            )
        mal_version = ny_version
        if (versionsmapp(grot, geo_id, mal_version) / MANIFEST_NAMN).is_file():
            raise GeografiFel(f"Versionen {geo_id}@{mal_version} finns redan och är oföränderlig.")

    karna = _las_rektangel4(bas_manifest.get("karna_3011"), "karna_3011")
    extent = _las_rektangel4(bas_manifest.get("gransen_3011"), "gransen_3011")
    buffert_obj = bas_manifest.get("buffert")
    buffert_m = (
        float(buffert_obj["vald_m"])
        if isinstance(buffert_obj, Mapping) and isinstance(buffert_obj.get("vald_m"), int | float)
        else max(0.0, karna[0] - extent[0], extent[2] - karna[2], karna[1] - extent[1], extent[3] - karna[3])
    )

    kommun_obj = _los_kommun_valfri(
        geo_id,
        bas_manifest,
        kommun=kommun,
        konfig_rot=konfig_rot or (konfig_fil.resolve().parent if konfig_fil is not None else None),
    )
    kommun_id = kommun_obj.id if kommun_obj is not None else str(bas_manifest.get("kommun", geo_id))
    kommun_namn = kommun_obj.namn if kommun_obj is not None else kommun_id
    koord_obj = bas_manifest.get("koordinater")
    publicering_epsg = (
        kommun_obj.publicering_epsg
        if kommun_obj is not None
        else int(koord_obj.get("publicering_epsg", 3011))
        if isinstance(koord_obj, Mapping)
        else 3011
    )

    bas_kallor_ra = bas_manifest.get("kallor")
    bygg_kalla = bas_kallor_ra.get("byggnader") if isinstance(bas_kallor_ra, Mapping) else None
    bas_par_ra = bas_manifest.get("parametrar")
    parametrar: Mapping[str, Any] = bas_par_ra if isinstance(bas_par_ra, Mapping) else {}
    stangd_baskarta = bool(
        (isinstance(bygg_kalla, Mapping) and bygg_kalla.get("stangd"))
        or parametrar.get("byggnadskalla") == "lokal_fil"
    )
    bas_opp_info = _las_oppenhet_fil(bas_dir)
    bas_verifierat_oppen = (
        bas_manifest.get("oppen_for_mcp") is True
        and not stangd_baskarta
        and bas_opp_info is not None
        and bas_opp_info[0] is True
        and bas_opp_info[1] is not None
        and _normalisera_spdx(bas_opp_info[1]) in _KANDA_OPPNA_LICENSER
    )
    # 100 % kända öppna offentliga API-källor (NV WFS/VMI, Skogsstyrelsen, SMHI, Trafikverket NVDB,
    # SLU SOS publika fynd) bevarar verifierad öppenhet på redan öppen basgeografi utan oavsiktlig
    # K38-nedgradering; lokala filer kräver alltid explicit villkor_kontrollerade=True.
    eff_villkor_oppna_api = bool(villkor_kontrollerade or bas_verifierat_oppen)

    eff_konfig: Mapping[str, Any] = konfig if konfig is not None else {}
    eff_konfig_fil = konfig_fil if konfig_fil is not None else (_REPO_ROT / "config.toml")

    # Djupkopia av basmanifestet: ALLA oförändrade lagerpekare (k1_rutnat, sankgraf_k2, horisont, radata...)
    # förblir bitidentiska utan ett enda anrop till K1-, sänkgraf- eller horisontbyggare!
    nytt_manifest: dict[str, Any] = json.loads(json.dumps(bas_manifest))
    nya_lager: dict[str, Any] = dict(nytt_manifest.get("lager") or {})
    nya_kallor: dict[str, Any] = dict(nytt_manifest.get("kallor") or {})
    varningar: list[str] = [str(v) for v in nytt_manifest.get("varningar", []) if isinstance(v, str)]
    nya_varningar: list[str] = []
    andrade_lager: list[str] = []

    def _lagg_till_varning(v: str) -> None:
        if v and v not in varningar:
            varningar.append(v)
        if v and v not in nya_varningar:
            nya_varningar.append(v)

    def _markera_andrad(namn: str) -> None:
        if namn not in andrade_lager:
            andrade_lager.append(namn)

    bygge = grot / geo_id / f".komplettera-{mal_version}"
    if bygge.exists():
        shutil.rmtree(bygge)
    bygge.mkdir(parents=True, exist_ok=True)

    try:
        fk = kommun_obj.filpaket if kommun_obj is not None else None

        # 1. VMI läns-ZIP (valfri öppen hämtning, samma logik som mappa.py)
        vmi_zip_sha: str | None = None
        eff_vmi_lan = (vmi_lan or "").strip() or (
            fk.vmi.vmi_lan
            if (hamta_skyddad_natur and fk is not None and fk.vmi is not None)
            else ""
        )
        eff_vmi_fil = vmi_fil
        if eff_vmi_fil is None and eff_vmi_lan:
            from data_inlasning.skyddad_natur import SkyddadNaturFel, hamta_vmi_lan_zip

            vmi_filnamn = (
                fk.vmi.filnamn
                if (not vmi_lan and fk is not None and fk.vmi is not None and fk.vmi.filnamn)
                else None
            )
            try:
                vmi_post = hamta_vmi_lan_zip(
                    eff_vmi_lan,
                    grot / "_filcache" / "vmi",
                    hamtare=vmi_hamtare if vmi_hamtare is not None else skyddad_natur_hamtare,
                    filnamn=vmi_filnamn,
                )
                vmi_zip_sha = vmi_post.sha256
                if vmi_post.gis_fil is not None and vmi_post.gis_fil.is_file():
                    eff_vmi_fil = vmi_post.gis_fil
                    skriv(f"VMI ({eff_vmi_lan}): hämtad/cachad ({vmi_post.sha256[:12]}).")
                else:
                    _lagg_till_varning(
                        f"VMI-paket för {eff_vmi_lan} innehöll ingen .gpkg/.shp-fil; hoppar över VMI-lager."
                    )
            except (SkyddadNaturFel, DataInlasningFel, OSError) as exc:
                _lagg_till_varning(f"VMI ({eff_vmi_lan}) kunde inte hämtas ({exc}); fortsätter utan VMI.")

        # 2. Markunderlag: nmd, vmi, tradpunkter
        if nmd_fil is not None or eff_vmi_fil is not None or trad_fil is not None:
            bara_oppen_vmi_zip = nmd_fil is None and vmi_fil is None and trad_fil is None and vmi_zip_sha is not None
            mark_lager, mark_kallor, mark_varn = bygg_markunderlag(
                grot,
                bygge,
                karna,
                nmd_fil=nmd_fil,
                vmi_fil=eff_vmi_fil,
                troskel_m=nmd_troskel_m,
                villkor_kontrollerade=(eff_villkor_oppna_api if bara_oppen_vmi_zip else villkor_kontrollerade),
                trad_fil=trad_fil,
                trad_natverk=(trad_natverk or STANDARD_TRAD_NATVERK),
            )
            har_nmd_redan = "nmd" in nya_lager or "nmd" in mark_lager
            for mv in mark_varn:
                if har_nmd_redan and mv.startswith("VMI lades till utan NMD:"):
                    continue
                _lagg_till_varning(mv)
            for namn, post in mark_lager.items():
                nya_lager[namn] = post
                _markera_andrad(namn)
            nya_kallor.update(mark_kallor)

        # 3. Trafik: lager.trafik
        eff_trafik_fil = trafik_fil
        trafik_fil_fran_kommun = False
        kommun_trafik_licens = "CC0-1.0"
        if eff_trafik_fil is None and (trafik_fran_baskarta or hamta_trafikverket):
            eff_trafik_fil, k_tlic = _los_kommun_referens_trafik_fil(
                kommun_obj,
                konfig_rot=konfig_rot or (konfig_fil.resolve().parent if konfig_fil is not None else None),
            )
            if eff_trafik_fil is not None:
                trafik_fil_fran_kommun = True
                kommun_trafik_licens = k_tlic or "CC0-1.0"

        if eff_trafik_fil is not None or hamta_trafikverket or trafik_fran_baskarta:
            from dataclasses import replace as dc_replace

            from data_inlasning.trafikverket import (
                hamta_trafikverket_vagnat,
                las_kommunal_trafik_fil,
            )
            from geografi.trafik_lager import bygg_trafik_lager

            nvdb_lankar: list[Any] = []
            fil_lankar: list[Any] = []
            gator_lankar: list[Any] = []
            trafik_kallor_delar: list[str] = []
            trafik_licenser: list[str] = []
            har_trafik_underlag = False

            gator_k1_fil: Path | None = None
            if not ar_s3:
                kand_k1_gator = grot / "_lager" / str(k1_info["sha256"]) / "gator.gpkg"
                if kand_k1_gator.is_file():
                    gator_k1_fil = kand_k1_gator
            if gator_k1_fil is None and isinstance(nya_lager.get("gator"), Mapping):
                g_sha = nya_lager["gator"].get("sha256")
                if isinstance(g_sha, str) and g_sha:
                    kand_g_lager = grot / "_lager" / g_sha / "gator.gpkg"
                    if kand_g_lager.is_file():
                        gator_k1_fil = kand_g_lager
            if gator_k1_fil is None and isinstance(nya_lager.get("radata"), Mapping):
                ra_sha = nya_lager["radata"].get("sha256")
                if isinstance(ra_sha, str) and ra_sha:
                    for rel_kand in ("kommun/gator.gpkg", "gator.gpkg"):
                        kand_ra_gator = grot / "_lager" / ra_sha / rel_kand
                        if kand_ra_gator.is_file():
                            gator_k1_fil = kand_ra_gator
                            break
            if gator_k1_fil is None:
                for l_namn, l_post in sorted(nya_lager.items()):
                    if l_namn in ("k1_rutnat", "radata", "gator") or not isinstance(l_post, Mapping):
                        continue
                    if l_post.get("lagring") == "s3":
                        continue
                    l_sha = l_post.get("sha256")
                    if isinstance(l_sha, str) and l_sha:
                        kand_extra = grot / "_lager" / l_sha / "gator.gpkg"
                        if kand_extra.is_file():
                            gator_k1_fil = kand_extra
                            break

            if hamta_trafikverket:
                tv_nyckel, tv_nyckel_varn = _hamta_api_nyckel(
                    "trafikverket",
                    explicit_nyckel=trafikverket_nyckel,
                    konto_id=konto_id,
                    konfig=eff_konfig,
                    konfig_fil=eff_konfig_fil,
                    register=register,
                    nyckel_forrad=nyckel_forrad,
                )
                if tv_nyckel_varn:
                    _lagg_till_varning(tv_nyckel_varn)
                if tv_nyckel is None:
                    _lagg_till_varning(
                        "Trafikverket API-nyckel saknas (lägg in nyckeltyp 'trafikverket' på #/nycklar); "
                        "hämtning från Trafikverket Öppet API hoppades över."
                    )
                else:
                    try:
                        nvdb_lankar = hamta_trafikverket_vagnat(
                            extent,
                            api_nyckel=tv_nyckel,
                            hamtare=trafikverket_hamtare,
                        )
                        trafik_kallor_delar.append("Trafikverket Öppet API (NVDB)")
                        trafik_licenser.append("CC0-1.0")
                        har_trafik_underlag = True
                        skriv(f"Trafik (Trafikverket NVDB): {len(nvdb_lankar)} väglänkar hämtade.")
                    except (DataInlasningFel, OSError) as exc:
                        fel_txt = str(exc).replace(tv_nyckel, "***")
                        if tv_nyckel.strip():
                            fel_txt = fel_txt.replace(tv_nyckel.strip(), "***")
                        _lagg_till_varning(
                            f"Trafikverket Öppet API misslyckades ({fel_txt}); fortsätter utan NVDB-trafik."
                        )

            skall_lasa_gator = trafik_fran_baskarta or (
                gator_k1_fil is not None
                and (
                    hamta_trafikverket
                    or (eff_trafik_fil is not None and Path(eff_trafik_fil).suffix.lower() == ".csv")
                )
            )
            if skall_lasa_gator:
                if gator_k1_fil is not None:
                    gator_lankar = _lankar_fran_gator_gpkg(gator_k1_fil, extent)
                elif trafik_fran_baskarta:
                    _lagg_till_varning(
                        "trafik_fran_baskarta begärdes men gator.gpkg saknas i geografin "
                        "(varken i k1_rutnat, lager.gator/_lager eller radata); inget trafiklager byggdes."
                    )

            if eff_trafik_fil is not None and not (
                trafik_fil_fran_kommun
                and Path(eff_trafik_fil).suffix.lower() == ".csv"
                and not gator_lankar
                and not nvdb_lankar
            ):
                tf_path = Path(eff_trafik_fil)
                try:
                    if tf_path.suffix.lower() == ".csv":
                        if gator_lankar:
                            gator_lankar = las_kommunal_trafik_fil(
                                tf_path,
                                vagnat_lankar=gator_lankar,
                                bbox_3011=extent,
                                kall_epsg=publicering_epsg,
                            )
                        if nvdb_lankar:
                            umatda_nvdb = [lk for lk in nvdb_lankar if lk.adt_fordon_dygn is None]
                            if umatda_nvdb:
                                matda_nvdb = [lk for lk in nvdb_lankar if lk.adt_fordon_dygn is not None]
                                nvdb_lankar = matda_nvdb + las_kommunal_trafik_fil(
                                    tf_path,
                                    vagnat_lankar=umatda_nvdb,
                                    bbox_3011=extent,
                                    kall_epsg=publicering_epsg,
                                )
                        if not gator_lankar and not nvdb_lankar:
                            fil_lankar = las_kommunal_trafik_fil(
                                tf_path,
                                vagnat_lankar=None,
                                bbox_3011=extent,
                                kall_epsg=publicering_epsg,
                            )
                    else:
                        fil_lankar, gator_lankar, nvdb_lankar = _las_rumslig_trafik_fil(
                            tf_path,
                            extent=extent,
                            kall_epsg=publicering_epsg,
                            gator_lankar=gator_lankar,
                            nvdb_lankar=nvdb_lankar,
                        )
                    trafik_kallor_delar.append(f"Trafikfil ({tf_path.name})")
                    trafik_licenser.append(
                        "intern"
                        if stangd_baskarta
                        else (kommun_trafik_licens if trafik_fil_fran_kommun else "CC0-1.0")
                    )
                    har_trafik_underlag = True
                    skriv(
                        f"Trafikfil ({tf_path.name}): {len(fil_lankar) or len(gator_lankar) or len(nvdb_lankar)} väglänkar inlästa."
                    )
                except (DataInlasningFel, OSError) as exc:
                    gator_tips = (
                        " (gator.gpkg saknas i geografin för gatumatchning utan koordinater; "
                        "använd GeoPackage/CSV med koordinater eller --hamta-trafikverket)"
                        if (tf_path.suffix.lower() == ".csv" and gator_k1_fil is None and not nvdb_lankar)
                        else ""
                    )
                    raise GeografiFel(
                        f"Trafikfilen '{tf_path.name}' kunde inte läsas: {exc}{gator_tips}"
                    ) from exc

            if gator_lankar:
                bk_lic = (
                    fk.baskarta.licens
                    if (fk is not None and fk.baskarta is not None)
                    else (kommun_obj.byggnader.licens if kommun_obj is not None else "CC0-1.0")
                )
                trafik_kallor_delar.append(f"{kommun_namn} baskarta (gator.gpkg, utan ÅDT)")
                trafik_licenser.append("intern" if stangd_baskarta else bk_lic)
                har_trafik_underlag = True
                skriv(
                    f"Trafik (baskarta gator.gpkg): {len(gator_lankar)} väglänkar "
                    "(omatchade behåller ÅDT=null, aldrig påhittat)."
                )

            if har_trafik_underlag:
                sedda_ids: set[str] = set()
                trafik_lankar: list[Any] = []
                for lk in (*nvdb_lankar, *fil_lankar, *gator_lankar):
                    lid = lk.lank_id
                    if lid in sedda_ids:
                        n_sfx = 2
                        while f"{lid}__{n_sfx}" in sedda_ids:
                            n_sfx += 1
                        lk = dc_replace(lk, lank_id=f"{lid}__{n_sfx}")
                    sedda_ids.add(lk.lank_id)
                    trafik_lankar.append(lk)
                t_kalla_text = " + ".join(dict.fromkeys(trafik_kallor_delar)) or "Trafikunderlag"
                t_licens = _strangaste_licens(trafik_licenser) if trafik_licenser else "CC0-1.0"
                trafik_villkor = (
                    (
                        eff_villkor_oppna_api
                        if (
                            trafik_fil is None
                            and (
                                not trafik_fil_fran_kommun
                                or _normalisera_spdx(kommun_trafik_licens) in _KANDA_OPPNA_LICENSER
                            )
                        )
                        else villkor_kontrollerade
                    )
                    and not stangd_baskarta
                )
                t_lager, t_kalla, t_varn = bygg_trafik_lager(
                    grot,
                    bygge,
                    karna,
                    lankar=trafik_lankar,
                    kalla_beskrivning=t_kalla_text,
                    licens=t_licens,
                    villkor_kontrollerade=trafik_villkor,
                    buffert_m=buffert_m,
                )
                nya_lager["trafik"] = t_lager
                nya_kallor["trafik"] = t_kalla
                _markera_andrad("trafik")
                for t_rad in t_varn:
                    _lagg_till_varning(t_rad)

        # 4. Väder & bakgrundsluft: lager.vader_luft
        if hamta_vader_luft or luft_bakgrund_fil is not None:
            bef_vader = nya_lager.get("vader_luft")
            if (
                not hamta_vader_luft
                and luft_bakgrund_fil is not None
                and isinstance(bef_vader, Mapping)
                and isinstance(bef_vader.get("sha256"), str)
            ):
                vl_lager, vl_kallor, vl_varn = _bygg_vader_fran_befintligt_med_ny_bakgrund(
                    grot,
                    bygge,
                    karna,
                    bef_vader,
                    Path(luft_bakgrund_fil),
                    villkor_kontrollerade=villkor_kontrollerade,
                )
                nya_lager.update(vl_lager)
                nya_kallor.update(vl_kallor)
                _markera_andrad("vader_luft")
                for v_rad in vl_varn:
                    _lagg_till_varning(v_rad)
            else:
                from data_inlasning.smhi_luft_strang import (
                    SmhiLuftStrangFel,
                    hamta_datavardluft_bakgrund,
                    hamta_goteborg_luft_bakgrund,
                    hamta_smhi_vaderpaket,
                    las_bakgrund_luft_fil,
                )
                from geografi.vader_lager import bygg_vader_lager

                smhi_cache = grot / "_filcache" / "smhi"
                vader_paket: Any = None
                try:
                    vader_paket = hamta_smhi_vaderpaket(
                        karna,
                        cache_mapp=smhi_cache,
                        hamtare=vader_hamtare,
                    )
                    skriv(
                        f"SMHI väderpaket: station {vader_paket.station_namn} ({vader_paket.station_id}, "
                        f"{vader_paket.station_avstand_km:.1f} km), år {vader_paket.ar}."
                    )
                    for pv in vader_paket.varningar:
                        _lagg_till_varning(pv)
                except (SmhiLuftStrangFel, DataInlasningFel, OSError) as exc:
                    _lagg_till_varning(
                        f"SMHI väderpaket kunde inte hämtas ({exc}); fortsätter utan lager.vader_luft."
                    )

                if vader_paket is not None:
                    bakgrund_res: Any = None
                    if luft_bakgrund_fil is not None:
                        try:
                            bakgrund_res = las_bakgrund_luft_fil(luft_bakgrund_fil)
                        except (SmhiLuftStrangFel, DataInlasningFel, OSError) as exc:
                            raise GeografiFel(
                                f"Bakgrundsluftfilen kunde inte läsas: {exc}"
                            ) from exc
                    else:
                        eff_luft_hamtare = luft_hamtare if luft_hamtare is not None else vader_hamtare
                        bakgrund_res = hamta_datavardluft_bakgrund(
                            karna,
                            cache_mapp=smhi_cache,
                            hamtare=eff_luft_hamtare,
                        )
                        if (bakgrund_res is None or not bakgrund_res.tillganglig) and kommun_id == "goteborg":
                            gbg_bakgrund = hamta_goteborg_luft_bakgrund(
                                karna,
                                ar=vader_paket.ar,
                                cache_mapp=grot / "_filcache" / "goteborg",
                                hamtare=eff_luft_hamtare,
                            )
                            if gbg_bakgrund.tillganglig:
                                bakgrund_res = gbg_bakgrund
                    vl_lager, vl_kallor, vl_varn = bygg_vader_lager(
                        grot,
                        bygge,
                        karna,
                        vindros=vader_paket.vindros,
                        utci_sommar=vader_paket.utci_sommar,
                        bakgrund_luft=bakgrund_res,
                        vader_timserie_csv=vader_paket.vader_timserie_csv,
                        villkor_kontrollerade=(
                            eff_villkor_oppna_api if luft_bakgrund_fil is None else villkor_kontrollerade
                        ),
                        station_avstand_km=vader_paket.station_avstand_km,
                        ar=vader_paket.ar,
                        period=vader_paket.period,
                        strang=vader_paket.strang,
                        kallor_sha256=vader_paket.kallor_sha256,
                    )
                    nya_lager.update(vl_lager)
                    nya_kallor.update(vl_kallor)
                    _markera_andrad("vader_luft")
                    for v_rad in vl_varn:
                        _lagg_till_varning(v_rad)

        # 5. Skyddad natur (NV WFS + Skogsstyrelsen + VMI): lager.skyddad_natur
        if hamta_skyddad_natur:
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
                    karna,
                    buffert_m=1000.0,
                    hamtare=skyddad_natur_hamtare,
                )
                skydd_omraden = nv_res.omraden
                sn_kallor_sha.update(nv_res.kallor_sha256)
                for nv_v in nv_res.varningar:
                    _lagg_till_varning(nv_v)
                skriv(f"Skyddad natur (NV WFS): {len(skydd_omraden)} skyddade områden inom 1000 m.")
            except (SkyddadNaturFel, DataInlasningFel, OSError) as exc:
                _lagg_till_varning(
                    f"Naturvårdsverket WFS (Skyddad natur/N2000) misslyckades ({exc}); fortsätter med tomt skyddslager."
                )

            try:
                sks_res = hamta_skogsstyrelsen_naturvarden(
                    karna,
                    buffert_m=1000.0,
                    hamtare=(
                        skogsstyrelsen_hamtare
                        if skogsstyrelsen_hamtare is not None
                        else skyddad_natur_hamtare
                    ),
                )
                skog_objekt = sks_res.objekt
                sn_kallor_sha.update(sks_res.kallor_sha256)
                for sks_v in sks_res.varningar:
                    _lagg_till_varning(sks_v)
                skriv(
                    f"Skogsstyrelsen (ArcGIS REST): {len(skog_objekt)} skogliga naturvärden inom 1000 m."
                )
            except (SkyddadNaturFel, DataInlasningFel, OSError) as exc:
                _lagg_till_varning(
                    f"Skogsstyrelsen ArcGIS REST misslyckades ({exc}); fortsätter utan skogliga objekt."
                )

            vmi_sam: dict[str, Any] | None = None
            if eff_vmi_fil is not None and Path(eff_vmi_fil).is_file():
                try:
                    vmi_sam = _sammanfatta_vmi_fil(Path(eff_vmi_fil), karna, buffert_m=1000.0)
                except Exception as exc:  # noqa: BLE001
                    _lagg_till_varning(f"Kunde inte summera VMI mot kärnan ({exc}).")
                    vmi_sam = {
                        "tillganglig": True,
                        "antal_polygoner": 0,
                        "overlapp_karna_m2": 0.0,
                        "minsta_avstand_m": None,
                    }

            sn_lager, sn_kalla, sn_varn = bygg_skyddad_natur_lager(
                grot,
                bygge,
                karna,
                skyddade_omraden=skydd_omraden,
                skogliga_varden=skog_objekt,
                vmi_sammanfattning=vmi_sam,
                buffert_m=1000.0,
                kallor_sha256=sn_kallor_sha,
                villkor_kontrollerade=(eff_villkor_oppna_api if vmi_fil is None else villkor_kontrollerade),
            )
            nya_lager["skyddad_natur"] = sn_lager
            nya_kallor["skyddad_natur"] = sn_kalla
            _markera_andrad("skyddad_natur")
            for sv in sn_varn:
                _lagg_till_varning(sv)

        # 6. Publika artfynd (SLU Artdatabanken SOS med OSL-spärr): lager.artfynd_publika
        if hamta_artfynd:
            art_nyckel, art_nyckel_varn = _hamta_api_nyckel(
                "artdatabanken",
                explicit_nyckel=artdatabanken_nyckel,
                konto_id=konto_id,
                konfig=eff_konfig,
                konfig_fil=eff_konfig_fil,
                register=register,
                nyckel_forrad=nyckel_forrad,
            )
            if art_nyckel_varn:
                _lagg_till_varning(art_nyckel_varn)
            if art_nyckel is None:
                _lagg_till_varning(
                    "SLU Artdatabanken API-nyckel saknas (lägg in nyckeltyp 'artdatabanken' på #/nycklar); "
                    "hoppar över publika rödlistefynd (lager.artfynd_publika)."
                )
            else:
                from data_inlasning.artdatabanken import ArtdatabankenFel, hamta_publika_artfynd
                from geografi.ekologi_skrivbord import bygg_artfynd_publika_lager

                try:
                    art_res = hamta_publika_artfynd(
                        karna,
                        api_nyckel=art_nyckel,
                        buffert_m=1000.0,
                        hamtare=artdatabanken_hamtare,
                    )
                    art_lager, art_kalla, art_varn = bygg_artfynd_publika_lager(
                        grot,
                        bygge,
                        karna,
                        resultat=art_res,
                        villkor_kontrollerade=eff_villkor_oppna_api,
                    )
                    nya_lager["artfynd_publika"] = art_lager
                    nya_kallor["artfynd_publika"] = art_kalla
                    _markera_andrad("artfynd_publika")
                    for av in art_varn:
                        _lagg_till_varning(av)
                    skriv(
                        f"SLU Artdatabanken (publika fynd): {len(art_res.fynd)} fynd, "
                        f"{len(art_res.artlista)} arter "
                        f"({art_res.antal_skyddsklassade_filtrerade} skyddsklassade filtrerade)."
                    )
                    skriv(
                        f"SLU Artdatabanken diagnostik: {art_res.antal_hamtade_poster} hämtade poster, "
                        f"{art_res.antal_bortfiltrerade_ej_prioriterade} ej prioriterade, "
                        f"{art_res.antal_bortfiltrerade_saknar_taxon} saknar taxon, "
                        f"{art_res.antal_bortfiltrerade_saknar_koordinat} saknar koordinat, "
                        f"{art_res.antal_bortfiltrerade_saknar_ar} saknar år."
                    )
                except (ArtdatabankenFel, DataInlasningFel, OSError) as exc:
                    fel_txt = str(exc).replace(art_nyckel, "***")
                    if art_nyckel.strip():
                        fel_txt = fel_txt.replace(art_nyckel.strip(), "***")
                    _lagg_till_varning(
                        f"SLU Artdatabanken SOS misslyckades ({fel_txt}); fortsätter utan lager.artfynd_publika."
                    )

        if not andrade_lager:
            detalj = "; ".join(nya_varningar) if nya_varningar else "inga nya tilläggslager kunde skapas"
            raise GeografiFel(
                f"Komplettering av {bas_ref} gav inga nya eller uppdaterade tilläggslager: {detalj}"
            )

        # K38 fail-closed öppenhetskontroll över bas + samtliga nya och befintliga lager.
        ny_oppen, ny_licens, ny_anledning = _bedom_k38_oppenhet(
            geo_rot=grot,
            bas_dir=bas_dir,
            bas_manifest=bas_manifest,
            nya_lager=nya_lager,
            andrade_lager=andrade_lager,
            stangd_baskarta=stangd_baskarta,
        )
        if ar_s3 and not ny_oppen:
            raise GeografiFel(
                f"Nekad (K38): S3-stadsgeografin {bas_ref} kräver oppen_for_mcp=true för rutströmning "
                f"och kan inte kompletteras till en stängd S3-version ({ny_anledning}). "
                "Kontrollera villkoren för tillagda filer och ange --villkor-kontrollerade "
                "(och säkerställ giltig oppenhet.toml på basgeografin)."
            )

        # Skriv ny oföränderlig version v(N+1) utan att någonsin röra vN:s manifest.json.
        nytt_manifest["version"] = mal_version
        nytt_manifest["status"] = STATUS_PUBLICERAD
        nytt_manifest.pop("ersatt_av", None)
        nytt_manifest["bas_version"] = bas_ver
        nytt_manifest["bas_manifest_sha256"] = bas_manifest_sha
        nytt_manifest["andrade_lager"] = sorted(andrade_lager)
        nytt_manifest["lager"] = nya_lager
        nytt_manifest["kallor"] = nya_kallor
        nytt_manifest["oppen_for_mcp"] = ny_oppen
        nytt_manifest["varningar"] = varningar

        mal_dir = versionsmapp(grot, geo_id, mal_version)
        mal_dir.mkdir(parents=True, exist_ok=True)

        # Bevara S3-rutindexfil i nya versionsmappen om basen är en S3-stadsgeografi.
        if rutindex_src is not None and rutindex_namn is not None:
            shutil.copy2(rutindex_src, mal_dir / rutindex_namn)

        skriv_oppenhet_toml(
            mal_dir,
            oppen=ny_oppen,
            licens=ny_licens,
            kalla=f"Kompletterad geografi {geo_id}@{mal_version} (bas {bas_ref}; tillägg: {', '.join(sorted(andrade_lager))}).",
            anledning=ny_anledning,
        )

        manifest_fil, manifest_sha = skriv_manifest(grot, nytt_manifest)
        arkiverade = arkivera_publicerade_versioner(grot, geo_id, utom_version=mal_version)
        ny_ref = f"{geo_id}@{mal_version}"
        bevarade = tuple(sorted(k for k in nya_lager if k not in andrade_lager))
        skriv(
            f"Kompletterade {bas_ref} → {ny_ref} (0 omräkning; ändrade lager: "
            f"{', '.join(sorted(andrade_lager))}; manifest sha256 {manifest_sha[:12]})."
        )
        return KompletteraResultat(
            ref=ny_ref,
            bas_ref=bas_ref,
            bas_version=bas_ver,
            version=mal_version,
            manifest_fil=manifest_fil,
            manifest_sha256=manifest_sha,
            status=STATUS_PUBLICERAD,
            andrade_lager=tuple(sorted(andrade_lager)),
            bevarade_lager=bevarade,
            arkiverade_versioner=tuple(arkiverade),
            oppen_for_mcp=ny_oppen,
            varningar=tuple(nya_varningar),
        )
    finally:
        shutil.rmtree(bygge, ignore_errors=True)


__all__ = [
    "KompletteraResultat",
    "komplettera_geografi",
]
