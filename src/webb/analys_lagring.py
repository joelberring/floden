"""Deterministisk projektlagring för GYF, UTCI och Luft-skiss (`<projekt_mapp>/analys_resultat/`).

Lagrar enbart verifierade, deterministiska beräkningsresultat atomiskt via tmp-fil + `os.replace`.
För skrivskyddade projekt (`projekt_mapp is None`, t.ex. `demokvarteret`) är skrivning en no-op.
Symlänkar och sökvägsflykt avvisas konsekvent vid både läsning och skrivning.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from gemensamt.hash import sha256_fil
from webb.fel import FlodenWebbFel

ANALYS_RESULTAT_MAPP: Final[str] = "analys_resultat"
FORMAT_GYF_RESULTAT: Final[str] = "floden-gyf-resultat/v1"
FORMAT_MIKROKLIMAT: Final[str] = "floden-mikroklimat/v1-skiss"
FORMAT_LUFT_SKISS_WEBB: Final[str] = "floden-luft-skiss-webb/v1"

_SCENARIO_NYCKEL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


def _nu_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def validera_scenario_nyckel(scenario: str | None, *, fallback: str = "nulage") -> str:
    """Validerar scenarionyckel strikt mot `^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$` utan sökvägsflykt."""
    if scenario is None or scenario == "":
        return fallback
    ren = scenario.strip()
    if not _SCENARIO_NYCKEL_RE.fullmatch(ren) or ren in (".", "..") or ".." in ren:
        raise FlodenWebbFel(
            f"Ogiltig scenarionyckel '{scenario}'. "
            "Måste börja med A-Z/0-9 och får bara innehålla A-Z, 0-9, '_' och '-'.",
            status_kod=400,
        )
    return ren


def _rot_och_bas(projekt_mapp: Path | None, *, skapa: bool = False) -> Path | None:
    """Kontrollerar symlänkar för `projekt_mapp`/`analys_resultat` och ger löst `bas_abs`."""
    if projekt_mapp is None:
        return None
    pm = Path(projekt_mapp)
    if not pm.is_dir() or pm.is_symlink():
        return None
    rot = pm / ANALYS_RESULTAT_MAPP
    if rot.is_symlink():
        return None
    if skapa:
        rot.mkdir(parents=True, exist_ok=True)
        if rot.is_symlink() or not rot.is_dir():
            return None
    elif not rot.is_dir():
        return None
    try:
        return rot.resolve()
    except OSError:
        return None


def _saker_fil_inom(fil: Path, bas_abs: Path) -> bool:
    try:
        rel = fil.relative_to(bas_abs)
    except ValueError:
        return False
    cur = bas_abs
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    if not fil.exists() or fil.is_symlink() or not fil.is_file():
        return False
    try:
        resolved = fil.resolve()
        if not resolved.is_relative_to(bas_abs):
            return False
    except OSError:
        return False
    return True


def _saker_katalog(mapp: Path, bas_abs: Path) -> None:
    try:
        rel = mapp.relative_to(bas_abs)
    except ValueError as exc:
        raise FlodenWebbFel("Sökvägsflykt i analyslagring avvisad.", status_kod=400) from exc
    cur = bas_abs
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise FlodenWebbFel("Symlänk i analyslagring avvisad.", status_kod=400)
    mapp.mkdir(parents=True, exist_ok=True)
    cur = bas_abs
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise FlodenWebbFel("Symlänk i analyslagring avvisad.", status_kod=400)
    try:
        mapp_abs = mapp.resolve()
    except OSError as exc:
        raise FlodenWebbFel("Kunde inte lösa analyslagringsmapp.", status_kod=500) from exc
    if not mapp_abs.is_relative_to(bas_abs):
        raise FlodenWebbFel("Sökvägsflykt i analyslagring avvisad.", status_kod=400)


def _atomisk_skriv_json(fil: Path, dok: Mapping[str, Any], bas_abs: Path) -> None:
    _saker_katalog(fil.parent, bas_abs)
    if fil.is_symlink():
        raise FlodenWebbFel("Symlänk i analyslagring avvisad.", status_kod=400)
    text = json.dumps(dok, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    tmp = fil.with_name(f".{fil.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, fil)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _las_json_saker(fil: Path, bas_abs: Path) -> dict[str, Any] | None:
    if not _saker_fil_inom(fil, bas_abs):
        return None
    try:
        ra = json.loads(fil.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dict(ra) if isinstance(ra, Mapping) else None


def _uppdatera_index(
    doman_mapp: Path,
    bas_abs: Path,
    scen_nyckel: str,
    post: Mapping[str, Any],
) -> None:
    index_fil = doman_mapp / "index.json"
    bef = _las_json_saker(index_fil, bas_abs) or {}
    ra_sc = bef.get("scenarier")
    scenarier = dict(ra_sc) if isinstance(ra_sc, Mapping) else {}
    scenarier[scen_nyckel] = dict(post)
    index_dok = {
        "scenarier": dict(sorted(scenarier.items())),
        "senaste": scen_nyckel,
        "uppdaterad": post.get("sparad"),
    }
    _atomisk_skriv_json(index_fil, index_dok, bas_abs)
    _atomisk_skriv_json(doman_mapp / "senaste.json", dict(post), bas_abs)


# ------------------------------------------------------------------ GYF


def spara_gyf_resultat(
    projekt_mapp: Path | None,
    *,
    omrade_id: str,
    scenario: str | None,
    har_ritat: bool = False,
    fore_dok: Mapping[str, Any],
    efter_dok: Mapping[str, Any] | None = None,
    jamforelse: Mapping[str, Any] | None = None,
) -> Path | None:
    """Sparar deterministiskt GYF-resultat atomiskt under `<projekt_mapp>/analys_resultat/gyf/`."""
    scen_nyckel = validera_scenario_nyckel(scenario, fallback="ritat" if har_ritat else "nulage")
    bas_abs = _rot_och_bas(projekt_mapp, skapa=True)
    if bas_abs is None:
        return None

    gyf_mapp = bas_abs / "gyf"
    scen_mapp = gyf_mapp / scen_nyckel
    tid = _nu_iso()

    fore_ut = {
        **dict(fore_dok),
        "format": str(fore_dok.get("format") or FORMAT_GYF_RESULTAT),
        "metodstatus": str(fore_dok.get("metodstatus") or "skiss"),
        "scenario": "fore",
        "projekt_id": omrade_id,
        "sparad": tid,
    }
    fore_fil = scen_mapp / "fore.json"
    _atomisk_skriv_json(fore_fil, fore_ut, bas_abs)

    efter_ut: dict[str, Any] | None = None
    efter_fil: Path | None = None
    if efter_dok is not None:
        efter_ut = {
            **dict(efter_dok),
            "format": str(efter_dok.get("format") or FORMAT_GYF_RESULTAT),
            "metodstatus": str(efter_dok.get("metodstatus") or "skiss"),
            "scenario": scen_nyckel,
            "projekt_id": omrade_id,
            "sparad": tid,
        }
        efter_fil = scen_mapp / "efter.json"
        _atomisk_skriv_json(efter_fil, efter_ut, bas_abs)

    sam_fil = scen_mapp / "sammanfattning.json"
    sam_dok: dict[str, Any] = {
        "format": FORMAT_GYF_RESULTAT,
        "metodstatus": str(fore_ut["metodstatus"]),
        "projekt_id": omrade_id,
        "scenario": scen_nyckel,
        "profil": fore_ut.get("profil_id"),
        "sparad": tid,
        "fore": fore_ut,
        "efter": efter_ut,
        "jamforelse": dict(jamforelse) if jamforelse is not None else None,
        "sha256": {
            "fore": sha256_fil(fore_fil),
            "efter": sha256_fil(efter_fil) if efter_fil is not None else None,
        },
    }
    _atomisk_skriv_json(sam_fil, sam_dok, bas_abs)

    aktiv = efter_ut if efter_ut is not None else fore_ut
    _uppdatera_index(
        gyf_mapp,
        bas_abs,
        scen_nyckel,
        {
            "format": FORMAT_GYF_RESULTAT,
            "scenario": scen_nyckel,
            "profil": aktiv.get("profil_id"),
            "gyf": aktiv.get("gyf"),
            "riktmarke": aktiv.get("riktmarke"),
            "har_efter": efter_ut is not None,
            "sparad": tid,
        },
    )
    return sam_fil


def las_sparad_gyf(projekt_mapp: Path | None, scenario: str | None = None) -> dict[str, Any] | None:
    """Läser senast sparade (eller angivet scenarios) GYF-sammanfattning för projektet."""
    if scenario is not None:
        nyckel_vald: str | None = validera_scenario_nyckel(scenario)
    else:
        nyckel_vald = None
    bas_abs = _rot_och_bas(projekt_mapp, skapa=False)
    if bas_abs is None:
        return None
    gyf_mapp = bas_abs / "gyf"
    if not gyf_mapp.is_dir() or gyf_mapp.is_symlink():
        return None
    if nyckel_vald is not None:
        nyckel = nyckel_vald
    else:
        senaste = _las_json_saker(gyf_mapp / "senaste.json", bas_abs)
        nyckel = (
            validera_scenario_nyckel(str(senaste["scenario"]))
            if isinstance(senaste, Mapping) and isinstance(senaste.get("scenario"), str)
            else "nulage"
        )
    sam = _las_json_saker(gyf_mapp / nyckel / "sammanfattning.json", bas_abs)
    if sam is None or sam.get("format") != FORMAT_GYF_RESULTAT:
        return None
    return sam


# ------------------------------------------------------------------ UTCI


def spara_utci_resultat(
    projekt_mapp: Path | None,
    *,
    omrade_id: str,
    scenario: str | None,
    har_ritat: bool = False,
    forval: str | None = None,
    parametrar: Mapping[str, Any] | None = None,
    fore_dok: Mapping[str, Any],
    efter_dok: Mapping[str, Any] | None = None,
    jamforelse: Mapping[str, Any] | None = None,
) -> Path | None:
    """Sparar deterministiskt UTCI-resultat under `<projekt_mapp>/analys_resultat/utci/`."""
    scen_nyckel = validera_scenario_nyckel(scenario, fallback="ritat" if har_ritat else "nulage")
    bas_abs = _rot_och_bas(projekt_mapp, skapa=True)
    if bas_abs is None:
        return None

    utci_mapp = bas_abs / "utci"
    scen_mapp = utci_mapp / scen_nyckel
    tid = _nu_iso()

    fore_ut = {
        **dict(fore_dok),
        "format": str(fore_dok.get("format") or FORMAT_MIKROKLIMAT),
        "metodstatus": str(fore_dok.get("metodstatus") or "skiss"),
        "forval": forval,
        "parametrar": dict(parametrar) if parametrar is not None else {},
        "scenario": "fore",
        "projekt_id": omrade_id,
        "sparad": tid,
    }
    fore_fil = scen_mapp / "fore.json"
    _atomisk_skriv_json(fore_fil, fore_ut, bas_abs)

    efter_ut: dict[str, Any] | None = None
    efter_fil: Path | None = None
    if efter_dok is not None:
        efter_ut = {
            **dict(efter_dok),
            "format": str(efter_dok.get("format") or FORMAT_MIKROKLIMAT),
            "metodstatus": str(efter_dok.get("metodstatus") or "skiss"),
            "forval": forval,
            "parametrar": dict(parametrar) if parametrar is not None else {},
            "scenario": scen_nyckel,
            "projekt_id": omrade_id,
            "sparad": tid,
        }
        efter_fil = scen_mapp / "efter.json"
        _atomisk_skriv_json(efter_fil, efter_ut, bas_abs)

    sam_fil = scen_mapp / "sammanfattning.json"
    sam_dok: dict[str, Any] = {
        "format": FORMAT_MIKROKLIMAT,
        "metodstatus": str(fore_ut["metodstatus"]),
        "projekt_id": omrade_id,
        "scenario": scen_nyckel,
        "forval": forval,
        "parametrar": dict(parametrar) if parametrar is not None else {},
        "sparad": tid,
        "fore": fore_ut,
        "efter": efter_ut,
        "jamforelse": dict(jamforelse) if jamforelse is not None else None,
        "sha256": {
            "fore": sha256_fil(fore_fil),
            "efter": sha256_fil(efter_fil) if efter_fil is not None else None,
        },
    }
    _atomisk_skriv_json(sam_fil, sam_dok, bas_abs)

    aktiv = efter_ut if efter_ut is not None else fore_ut
    stat_ra = aktiv.get("statistik")
    stat: Mapping[str, Any] = stat_ra if isinstance(stat_ra, Mapping) else {}
    _uppdatera_index(
        utci_mapp,
        bas_abs,
        scen_nyckel,
        {
            "format": FORMAT_MIKROKLIMAT,
            "scenario": scen_nyckel,
            "forval": forval,
            "utci_medel_c": stat.get("utci_medel_c"),
            "utci_max_c": stat.get("utci_max_c"),
            "har_efter": efter_ut is not None,
            "sparad": tid,
        },
    )
    return sam_fil


def las_sparad_utci(
    projekt_mapp: Path | None, scenario: str | None = None
) -> dict[str, Any] | None:
    """Läser senast sparade (eller angivet scenarios) UTCI-sammanfattning för projektet."""
    if scenario is not None:
        nyckel_vald: str | None = validera_scenario_nyckel(scenario)
    else:
        nyckel_vald = None
    bas_abs = _rot_och_bas(projekt_mapp, skapa=False)
    if bas_abs is None:
        return None
    utci_mapp = bas_abs / "utci"
    if not utci_mapp.is_dir() or utci_mapp.is_symlink():
        return None
    if nyckel_vald is not None:
        nyckel = nyckel_vald
    else:
        senaste = _las_json_saker(utci_mapp / "senaste.json", bas_abs)
        nyckel = (
            validera_scenario_nyckel(str(senaste["scenario"]))
            if isinstance(senaste, Mapping) and isinstance(senaste.get("scenario"), str)
            else "nulage"
        )
    sam = _las_json_saker(utci_mapp / nyckel / "sammanfattning.json", bas_abs)
    if sam is None or sam.get("format") != FORMAT_MIKROKLIMAT:
        return None
    return sam


# ------------------------------------------------------------------ Luft-skiss


def spara_luft_skiss_resultat(
    projekt_mapp: Path | None,
    *,
    resultat: Mapping[str, Any],
    scenario: str | None = None,
    omrade_id: str | None = None,
) -> Path | None:
    """Sparar Luft-skissresultat atomiskt under `<projekt_mapp>/analys_resultat/luft_skiss/`."""
    nyckel = validera_scenario_nyckel(scenario, fallback="nulage")
    bas_abs = _rot_och_bas(projekt_mapp, skapa=True)
    if bas_abs is None:
        return None

    luft_mapp = bas_abs / "luft_skiss"
    tid = _nu_iso()
    dok = {
        **dict(resultat),
        "format": str(resultat.get("format") or FORMAT_LUFT_SKISS_WEBB),
        "metodstatus": str(resultat.get("metodstatus") or "skiss"),
        "scenario": nyckel,
        "projekt_id": omrade_id or bas_abs.parent.name,
        "sparad": tid,
    }
    fil = luft_mapp / f"{nyckel}.json"
    _atomisk_skriv_json(fil, dok, bas_abs)
    _atomisk_skriv_json(luft_mapp / "senaste.json", dok, bas_abs)
    return fil


def las_sparad_luft_skiss(
    projekt_mapp: Path | None, nyckel: str | None = None
) -> dict[str, Any] | None:
    """Läser senast sparade (eller angiven nyckels) Luft-skissanalys för projektet."""
    filnamn = "senaste.json" if nyckel is None else f"{validera_scenario_nyckel(nyckel)}.json"
    bas_abs = _rot_och_bas(projekt_mapp, skapa=False)
    if bas_abs is None:
        return None
    luft_mapp = bas_abs / "luft_skiss"
    if not luft_mapp.is_dir() or luft_mapp.is_symlink():
        return None
    dok = _las_json_saker(luft_mapp / filnamn, bas_abs)
    if dok is None or dok.get("format") != FORMAT_LUFT_SKISS_WEBB:
        return None
    return dok


# ------------------------------------------------------------------ Hydrering till rapportkörning


def hamta_scenariedokument_for_hydrering(
    projekt_mapp: Path | None,
    doman: str,
    *,
    scenario: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Returnerar `scenario_id -> verifierat JSON-dokument` för hydrering i `utmapp`."""
    if doman == "gyf":
        forvantat_format = FORMAT_GYF_RESULTAT
        under_mapp = "gyf"
    elif doman == "utci":
        forvantat_format = FORMAT_MIKROKLIMAT
        under_mapp = "utci"
    else:
        return {}

    ra_fore = scenario.get("fore") if isinstance(scenario, Mapping) else None
    fore_namn = (
        "fore"
        if ra_fore is None or ra_fore == ""
        else validera_scenario_nyckel(str(ra_fore), fallback="fore")
    )
    efter_lista: list[str] = []
    if isinstance(scenario, Mapping) and isinstance(scenario.get("efter"), list | tuple):
        for x in scenario.get("efter", []):
            if x is None or str(x).strip() == "":
                raise FlodenWebbFel(
                    "Ogiltig scenarionyckel i 'efter'. "
                    "Måste börja med A-Z/0-9 och får bara innehålla A-Z, 0-9, '_' och '-'.",
                    status_kod=400,
                )
            efter_lista.append(validera_scenario_nyckel(str(x)))

    bas_abs = _rot_och_bas(projekt_mapp, skapa=False)
    if bas_abs is None:
        return {}
    doman_mapp = bas_abs / under_mapp
    if not doman_mapp.is_dir() or doman_mapp.is_symlink():
        return {}

    # Välj scenarier: om `scenario` (t.ex. {"fore": "bas", "efter": ["nytt-hus"]}) anges,
    # prioritera dessa nycklar; annars hydrera alla giltiga sparade scenarier plus senaste `fore`.
    ut: dict[str, dict[str, Any]] = {}
    kandidat_mappar: list[tuple[str, Path]] = []
    for p in sorted(doman_mapp.iterdir()):
        if not p.is_dir() or p.is_symlink():
            continue
        if _SCENARIO_NYCKEL_RE.fullmatch(p.name):
            kandidat_mappar.append((p.name, p))

    # Prioritera efterfrågade `efter`-scenarier före `senaste_nyckel` för att matcha valt scenario
    senaste_meta = _las_json_saker(doman_mapp / "senaste.json", bas_abs)
    senaste_nyckel = (
        str(senaste_meta.get("scenario"))
        if isinstance(senaste_meta, Mapping) and isinstance(senaste_meta.get("scenario"), str)
        else None
    )

    efter_ordning = {n: idx for idx, n in enumerate(efter_lista)}

    def _prioritet(post: tuple[str, Path]) -> tuple[int, int, str]:
        nyckel = post[0]
        if nyckel in efter_ordning:
            return (0, efter_ordning[nyckel], nyckel)
        if nyckel == senaste_nyckel:
            return (1, 0, nyckel)
        return (2, 0, nyckel)

    ordnade_mappar = sorted(kandidat_mappar, key=_prioritet)
    har_matchat_efter_fore = any(
        nyckel in efter_ordning
        and (fd := _las_json_saker(mapp / "fore.json", bas_abs)) is not None
        and fd.get("format") == forvantat_format
        for nyckel, mapp in ordnade_mappar
    )

    for nyckel, mapp in ordnade_mappar:
        fore_dok = _las_json_saker(mapp / "fore.json", bas_abs)
        if (
            fore_dok is not None
            and fore_dok.get("format") == forvantat_format
            and (
                not efter_lista
                or nyckel in efter_ordning
                or (not har_matchat_efter_fore and nyckel == senaste_nyckel)
            )
        ):
            ut.setdefault(fore_namn, fore_dok)
        efter_dok = _las_json_saker(mapp / "efter.json", bas_abs)
        if (
            efter_dok is not None
            and efter_dok.get("format") == forvantat_format
            and (not efter_lista or nyckel in efter_ordning)
        ):
            ut[nyckel] = efter_dok
    return ut


__all__ = [
    "ANALYS_RESULTAT_MAPP",
    "FORMAT_GYF_RESULTAT",
    "FORMAT_LUFT_SKISS_WEBB",
    "FORMAT_MIKROKLIMAT",
    "hamta_scenariedokument_for_hydrering",
    "las_sparad_gyf",
    "las_sparad_luft_skiss",
    "las_sparad_utci",
    "spara_gyf_resultat",
    "spara_luft_skiss_resultat",
    "spara_utci_resultat",
    "validera_scenario_nyckel",
]
