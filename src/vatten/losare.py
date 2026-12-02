"""Vattnets lösare i kärnans beräkningsgraf (`karna.Losare`) och dess analystyper (K10).

Lösare (höj `version` när koden ändras så att resultatet kan ändras):

- `vatten.sankgraf` (v2) – K1-filer → sänkgraf, skriven som K2 i `k2/` och läst tillbaka av nästa
  nod med `sankgraf.k2_las.las_sankgraf_k2` (v1 använde en intern pickle-fil).
- `vatten.blaytor` – sänkgraf + regn_mm → `max_djup.tif`, `blaytor.json`.
- `vatten.blaytor_scenario` – bas-sänkgraf + K1 + planscenario (K9, utplattat i parametrarna) →
  scenariot tillämpat med lokal omräkning, sedan blåytor.

Analystyp `blaytor_mm` (modul "vatten") med parametrarna `regn_mm`, valfritt
`initialforlust_mm` (markslagskod → mm), `persistens_faktor`, `ignorera_typer`, `takvatten`
(standard på) och `takvatten_andel_ledning` (standard 0). Blåytorna är regnmängd utan tid och
har därför ingen avtappning (den finns i `vatten.statisk_fyllning` med varaktighet, i
dynamiken och i 2D).

Basens K1-filer hittas via `registrera_bas(bas_recept_sha256, k1_mapp)`. Kärnan ger
nodbyggaren scenariot utplattat; `registrera_scenarier` behövs bara när en nod byggs direkt
med ett scenario som har förälder.
"""

from __future__ import annotations

import json
import shutil
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

from gemensamt.hash import sha256_fil
from karna.fraga import AnalysSteg, registrera_analystyp
from karna.graf import Losare, Nod
from karna.scenario import Andring, Planscenario, platta_ut
from sankgraf.k2_las import FILER as K2_FILER
from sankgraf.k2_las import las_sankgraf_k2
from sankgraf.persistens import filtrera_persistens
from sankgraf.typer import SankGraf, skriv_sankgraf_k2
from vatten.blaytor import (
    BlaytorFel,
    blaytor_vid_mm,
    bygg_graf,
    k1_filer,
    las_k1,
    skriv_blaytor,
)
from vatten.rimlighet import RimlighetsRapport, kontrollera_skyfall_rimlighet
from vatten.scenario_lapp import tillampa_scenario

MODUL = "vatten"
K1_ROLLER = ("mark", "osakerhet", "markslag", "brytlinjer", "oppningar", "recipient")
K2_MAPP = "k2"
KONTRAKT_SANKGRAF_K2_LAGER = "floden-sankgraf-k2-lager/v1"
SANKGRAF_K2_META_FIL = "sankgraf_k2_meta.json"
_K2_KOPIERA_FILER: tuple[str, ...] = (
    *K2_FILER,
    "sankgraf.parquet",
    "run.json",
    "recipient.tif",
    "hav_till_recipient.tif",
)

_BASER: dict[str, dict[str, Path]] = {}
_SCENARIER: dict[str, Planscenario] = {}
_FORBERAKNAD_SANKGRAF_LOCK = threading.Lock()
_FORBERAKNAD_SANKGRAF_MAPPAR: list[Path] = []


def registrera_forberaknad_sankgraf_mapp(sankgraf_k2_mapp: str | Path) -> None:
    """Registrerar ett förberäknat `lager.sankgraf_k2` för återanvändning i `vatten.sankgraf`."""
    m = Path(sankgraf_k2_mapp).resolve()
    with _FORBERAKNAD_SANKGRAF_LOCK:
        if m not in _FORBERAKNAD_SANKGRAF_MAPPAR:
            _FORBERAKNAD_SANKGRAF_MAPPAR.append(m)


def registrera_forberaknad_sankgraf(geo_rot: str | Path, ref: str) -> Path | None:
    """Registrerar `lager.sankgraf_k2` ur en mappad geografi (`id@version`) om lagret finns."""
    from geografi.modell import lager_mapp, las_manifest

    rot = Path(geo_rot)
    manifest, _ = las_manifest(rot, ref, verifiera=False)
    sg_info = (manifest.get("lager") or {}).get("sankgraf_k2")
    if not isinstance(sg_info, Mapping) or not isinstance(sg_info.get("sha256"), str):
        return None
    mapp = lager_mapp(rot, str(sg_info["sha256"]))
    registrera_forberaknad_sankgraf_mapp(mapp)
    return mapp


def rensa_forberaknad_sankgraf() -> None:
    """Rensar registrerade förberäknade sänkgrafskataloger (används i tester)."""
    with _FORBERAKNAD_SANKGRAF_LOCK:
        _FORBERAKNAD_SANKGRAF_MAPPAR.clear()


def _k1_sha256_for_indata(k1_map: Mapping[str, Path]) -> dict[str, str]:
    return {roll: sha256_fil(sokvag) for roll, sokvag in sorted(k1_map.items())}


def _kandidat_sankgraf_mappar(mark_fil: Path) -> list[Path]:
    """Hittar kandidatkataloger för `lager.sankgraf_k2` (registrerade + geografiupptäckt)."""
    with _FORBERAKNAD_SANKGRAF_LOCK:
        kandidater = list(_FORBERAKNAD_SANKGRAF_MAPPAR)
    sedda = {p.resolve() for p in kandidater}

    try:
        rut_mapp = mark_fil.resolve().parent
    except OSError:
        return kandidater

    # Upptäck syskonmapp i S3-rutvy (`<vy_rot>/k1/<rut_id>` -> `<vy_rot>/sankgraf_k2`).
    if rut_mapp.parent.name == "k1":
        vy_rot = rut_mapp.parent.parent
        sg_syskon = vy_rot / "sankgraf_k2"
        if not sg_syskon.is_symlink() and sg_syskon.is_dir():
            try:
                sg_res = sg_syskon.resolve()
                if sg_res.is_relative_to(vy_rot.resolve()) and sg_res not in sedda:
                    sedda.add(sg_res)
                    kandidater.append(sg_res)
            except OSError:
                pass

    if rut_mapp.parent.parent.name == "_lager":
        k1_sha = rut_mapp.parent.name
        geo_rot = rut_mapp.parent.parent.parent
        lager_rot = (geo_rot / "_lager").resolve()
        if geo_rot.is_dir():
            for id_mapp in sorted(geo_rot.iterdir()):
                if (
                    not id_mapp.is_dir()
                    or id_mapp.name.startswith("_")
                    or id_mapp.name.startswith(".")
                ):
                    continue
                for v_mapp in sorted(id_mapp.iterdir()):
                    man_fil = v_mapp / "manifest.json"
                    if not v_mapp.is_dir() or v_mapp.name.startswith(".") or not man_fil.is_file():
                        continue
                    try:
                        man = json.loads(man_fil.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if not isinstance(man, Mapping):
                        continue
                    lager = man.get("lager")
                    if not isinstance(lager, Mapping):
                        continue
                    k1_info = lager.get("k1_rutnat")
                    sg_info = lager.get("sankgraf_k2")
                    if (
                        not isinstance(k1_info, Mapping)
                        or k1_info.get("sha256") != k1_sha
                        or not isinstance(sg_info, Mapping)
                        or sg_info.get("k1_sha256") != k1_sha
                        or not isinstance(sg_info.get("sha256"), str)
                    ):
                        continue
                    sg_sha = str(sg_info["sha256"]).strip()
                    if not sg_sha or "/" in sg_sha or "\\" in sg_sha or ".." in sg_sha:
                        continue
                    sg_dir = (lager_rot / sg_sha).resolve()
                    if (
                        sg_dir.is_relative_to(lager_rot)
                        and sg_dir.is_dir()
                        and sg_dir not in sedda
                    ):
                        sedda.add(sg_dir)
                        kandidater.append(sg_dir)
    return kandidater


def _hitta_forberaknad_sankgraf_k2(
    k1_map: Mapping[str, Path],
    persistens_faktor: float | None,
) -> tuple[Path, dict[str, Any], float | None] | None:
    """Returnerar `(k2_dir, rut_meta, meta_pf)` om förberäknat lager matchar K1 SHA-256."""
    mark_fil = k1_map.get("mark")
    if mark_fil is None:
        return None
    kandidater = _kandidat_sankgraf_mappar(mark_fil)
    if not kandidater:
        return None
    aktuell_sha = _k1_sha256_for_indata(k1_map)
    rut_namn = mark_fil.parent.name

    for sg_dir in kandidater:
        meta_fil = sg_dir / SANKGRAF_K2_META_FIL
        if not meta_fil.is_file():
            continue
        try:
            meta = json.loads(meta_fil.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, Mapping) or meta.get("kontrakt") != KONTRAKT_SANKGRAF_K2_LAGER:
            continue
        meta_pf_raw = meta.get("persistens_faktor")
        meta_pf = None if meta_pf_raw is None else float(meta_pf_raw)
        exakt_pf = (meta_pf is None and persistens_faktor is None) or (
            meta_pf is not None
            and persistens_faktor is not None
            and abs(meta_pf - float(persistens_faktor)) <= 1e-12
        )
        kan_filtrera = meta_pf is None and persistens_faktor is not None
        if not (exakt_pf or kan_filtrera):
            continue

        rutor_meta = meta.get("rutor")
        if not isinstance(rutor_meta, Mapping):
            continue

        vald_id: str | None = None
        vald_post: Mapping[str, Any] | None = None
        direkt = rutor_meta.get(rut_namn)
        if isinstance(direkt, Mapping) and direkt.get("k1_filer_sha256") == aktuell_sha:
            vald_id = rut_namn
            vald_post = direkt
        else:
            for cand_id, cand_post in rutor_meta.items():
                if (
                    isinstance(cand_post, Mapping)
                    and cand_post.get("k1_filer_sha256") == aktuell_sha
                ):
                    vald_id = str(cand_id)
                    vald_post = cand_post
                    break
        if vald_id is None or vald_post is None:
            continue

        if "/" in vald_id or "\\" in vald_id or ".." in vald_id:
            continue
        try:
            k2_dir = (sg_dir / vald_id).resolve()
            if not k2_dir.is_relative_to(sg_dir.resolve()) or not k2_dir.is_dir():
                continue
        except OSError:
            continue
        if not all((k2_dir / f).is_file() for f in K2_FILER):
            continue
        return k2_dir, dict(vald_post), meta_pf
    return None


def registrera_bas(bas_recept_sha256: str, k1_mapp: str | Path) -> None:
    """Knyter en markmodells receptnyckel till dess K1-mapp på disk."""
    _BASER[bas_recept_sha256] = k1_filer(k1_mapp)


def registrera_scenarier(scenarier: Iterable[Planscenario]) -> None:
    for s in scenarier:
        _SCENARIER[s.nyckel] = s


def _forlust(p: Mapping[str, Any]) -> dict[int, float] | None:
    raw = p.get("initialforlust_mm")
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise BlaytorFel("initialforlust_mm måste vara en tabell markslag → mm.")
    return {int(k): float(v) for k, v in raw.items()}


def _tak(p: Mapping[str, Any]) -> dict[str, Any]:
    """Takvattnets parametrar med standardvärden (på, 0 till ledningsnät)."""
    tak = p.get("takvatten", True)
    andel = float(p.get("takvatten_andel_ledning", 0.0))
    if not isinstance(tak, bool) or not (0.0 <= andel <= 1.0):
        raise BlaytorFel("takvatten måste vara true/false och takvatten_andel_ledning i [0, 1].")
    return {"takvatten": tak, "takvatten_andel_ledning": andel}


def _k1_ur_indata(indata: Mapping[str, Path]) -> dict[str, Path]:
    return {r: indata[r] for r in K1_ROLLER if r in indata}


def _las_graf(katalog: Path) -> SankGraf:
    """Grafen ur föregående nods K2-mapp (K2/v1 med tilläggsfiler, `sankgraf.k2_las`)."""
    return las_sankgraf_k2(katalog / K2_MAPP)


def _kor_sankgraf(indata: Mapping[str, Path], p: Mapping[str, Any], ut: Path) -> dict[str, Any]:
    k1_map = _k1_ur_indata(indata)
    pf_raw = p.get("persistens_faktor")
    pf = None if pf_raw is None else float(pf_raw)
    traff = _hitta_forberaknad_sankgraf_k2(k1_map, pf)
    if traff is not None:
        k2_kalla, rut_post, meta_pf = traff
        exakt_pf = (meta_pf is None and pf is None) or (
            meta_pf is not None and pf is not None and abs(meta_pf - pf) <= 1e-12
        )
        if exakt_pf:
            mal = ut / K2_MAPP
            mal.mkdir(parents=True, exist_ok=True)
            for filnamn in _K2_KOPIERA_FILER:
                kalla_fil = k2_kalla / filnamn
                if kalla_fil.is_file():
                    shutil.copy2(kalla_fil, mal / filnamn)
            return {
                "antal_noder": int(rut_post["antal_noder"]),
                "antal_lovnoder": int(rut_post["antal_lovnoder"]),
                "max_sankvolym_m3": float(rut_post["max_sankvolym_m3"]),
                "forberaknad_ateranvand": True,
            }
        assert pf is not None
        graf = filtrera_persistens(las_sankgraf_k2(k2_kalla), faktor=pf)
        skriv_sankgraf_k2(graf, ut / K2_MAPP)
        return {
            "antal_noder": len(graf.noder),
            "antal_lovnoder": len(graf.lovnoder()),
            "max_sankvolym_m3": max((n.max_volym_m3 for n in graf.noder.values()), default=0.0),
            "forberaknad_ateranvand": True,
        }

    k1 = las_k1(k1_map)
    graf = bygg_graf(k1, pf)
    skriv_sankgraf_k2(graf, ut / K2_MAPP)
    return {
        "antal_noder": len(graf.noder),
        "antal_lovnoder": len(graf.lovnoder()),
        "max_sankvolym_m3": max((n.max_volym_m3 for n in graf.noder.values()), default=0.0),
        "forberaknad_ateranvand": False,
    }


def _komplettera_run_json_med_rimlighet(ut: Path, rim: RimlighetsRapport) -> None:
    """Lägger additiva rimlighets- och artefaktfält i `run.json` utan att ändra K6-kontraktet."""
    run_fil = ut / "run.json"
    if not run_fil.is_file():
        return
    data = json.loads(run_fil.read_text(encoding="utf-8"))
    matv = data.get("matvarden")
    if isinstance(matv, dict):
        matv.update(rim.till_matvarden())
    if rim.varningar:
        bef = list(data.get("varningar") or ())
        data["varningar"] = list(dict.fromkeys([*bef, *rim.varningar]))
    run_fil.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _kor_blaytor(indata: Mapping[str, Path], p: Mapping[str, Any], ut: Path) -> dict[str, Any]:
    graf = _las_graf(indata["sankgraf"])
    r = blaytor_vid_mm(graf, float(p["regn_mm"]), initialforlust_mm=_forlust(p), **_tak(p))
    rim = kontrollera_skyfall_rimlighet(
        r.djup_m, graf.mark_z, graf.markslag, graf.geo, max_hastighet_m_s=None, kasta_vid_fel=True
    )
    skriv_blaytor(r, graf.geo, ut, parametrar={"regn_mm": float(p["regn_mm"]), **_tak(p)})
    _komplettera_run_json_med_rimlighet(ut, rim)
    m = r.matvarden()
    m.update(rim.till_matvarden())
    if rim.varningar:
        bef = list(m.get("varningar") or ())
        m["varningar"] = list(dict.fromkeys([*bef, *rim.varningar]))
    return m


def _kor_blaytor_scenario(
    indata: Mapping[str, Path], p: Mapping[str, Any], ut: Path
) -> dict[str, Any]:
    bas = _las_graf(indata["bas_sankgraf"])
    k1 = las_k1(_k1_ur_indata(indata))
    scenario = Planscenario(
        scenario_id="scenario",
        bas_recept=tuple(p["bas_recept"]),
        andringar=tuple(Andring.fran_dict(a) for a in p["andringar"]),
    )
    tl = tillampa_scenario(
        bas, k1, scenario,
        bas_recept_sha256=str(p["bas_recept"][0]),
        ignorera_typer=tuple(p.get("ignorera_typer", ())),
    )
    r = blaytor_vid_mm(tl.graf, float(p["regn_mm"]), initialforlust_mm=_forlust(p), **_tak(p))
    rim = kontrollera_skyfall_rimlighet(
        r.djup_m,
        tl.graf.mark_z,
        tl.graf.markslag,
        tl.graf.geo,
        max_hastighet_m_s=None,
        kasta_vid_fel=True,
    )
    skriv_blaytor(r, tl.graf.geo, ut, parametrar={"regn_mm": float(p["regn_mm"]), **_tak(p)})
    _komplettera_run_json_med_rimlighet(ut, rim)
    m = r.matvarden()
    m.update(rim.till_matvarden())
    if rim.varningar:
        bef = list(m.get("varningar") or ())
        m["varningar"] = list(dict.fromkeys([*bef, *rim.varningar]))
    m["andrade_celler"] = int(np.count_nonzero(tl.tillampning.andrad_mask))
    m["ignorerade_andringar"] = list(tl.ignorerade)
    if tl.omrakning is not None:
        m["ateranvanda_noder"] = tl.omrakning.antal_ateranvanda_noder
        m["omrakning_s"] = tl.omrakning.kortid_s
    return m


LOSARE_SANKGRAF = Losare("vatten.sankgraf", "2", _kor_sankgraf, modul=MODUL)
# v2 (2026-11-22): takvatten som standard (resultaten ändras där det finns byggnader).
LOSARE_BLAYTOR = Losare("vatten.blaytor", "2", _kor_blaytor, modul=MODUL)
LOSARE_BLAYTOR_SCENARIO = Losare("vatten.blaytor_scenario", "2", _kor_blaytor_scenario, modul=MODUL)


def sankgraf_nod(k1: Mapping[str, Path], persistens_faktor: float | None = None) -> Nod:
    return Nod(LOSARE_SANKGRAF, dict(k1), {"persistens_faktor": persistens_faktor})


def blaytor_nod(
    scenario: Planscenario,
    regn_mm: float,
    *,
    initialforlust_mm: Mapping[int, float] | None = None,
    persistens_faktor: float | None = None,
    ignorera_typer: Iterable[str] = (),
    takvatten: bool = True,
    takvatten_andel_ledning: float = 0.0,
) -> Nod:
    """Nod för blåytor vid `regn_mm` i scenariot (basen om scenariot saknar ändringar)."""
    bas = scenario.bas_recept[0]
    if len(scenario.bas_recept) != 1:
        raise BlaytorFel("Blåytor stöder i dag ett bas_recept (en K1-ruta) per scenario.")
    if bas not in _BASER:
        raise BlaytorFel(f"Basen {bas[:12]}… är inte registrerad (registrera_bas).")
    k1 = _BASER[bas]
    forlust = None if initialforlust_mm is None else {
        str(k): float(v) for k, v in sorted(initialforlust_mm.items())
    }
    graf = sankgraf_nod(k1, persistens_faktor)
    kanda = dict(_SCENARIER)
    kanda[scenario.nyckel] = scenario
    andringar = sorted((a.till_dict() for a in platta_ut(scenario, kanda)),
                       key=lambda d: d["andring_id"])
    tak = _tak({"takvatten": takvatten, "takvatten_andel_ledning": takvatten_andel_ledning})
    if not andringar:
        return Nod(LOSARE_BLAYTOR, {"sankgraf": graf},
                   {"regn_mm": float(regn_mm), "initialforlust_mm": forlust, **tak})
    return Nod(
        LOSARE_BLAYTOR_SCENARIO,
        {"bas_sankgraf": graf, **k1},
        {
            "regn_mm": float(regn_mm),
            "initialforlust_mm": forlust,
            "bas_recept": list(scenario.bas_recept),
            "andringar": andringar,
            "ignorera_typer": sorted(ignorera_typer),
            **tak,
        },
    )


def _bygg_blaytor_mm(steg: AnalysSteg, scenario: Planscenario) -> Nod:
    p = dict(steg.parametrar)
    if "regn_mm" not in p:
        raise BlaytorFel("Analysen blaytor_mm kräver regn_mm.")
    okanda = set(p) - {
        "regn_mm", "initialforlust_mm", "persistens_faktor", "ignorera_typer",
        "takvatten", "takvatten_andel_ledning",
    }
    if okanda:
        raise BlaytorFel(f"Okända parametrar för blaytor_mm: {sorted(okanda)}.")
    raw = p.get("initialforlust_mm")
    forlust = None if raw is None else {int(k): float(v) for k, v in raw.items()}
    return blaytor_nod(
        scenario,
        float(p["regn_mm"]),
        initialforlust_mm=forlust,
        persistens_faktor=p.get("persistens_faktor"),
        ignorera_typer=p.get("ignorera_typer", ()),
        **_tak(p),
    )


def registrera() -> None:
    """Anmäler vattnets analystyper till kärnan (idempotent)."""
    registrera_analystyp("blaytor_mm", MODUL, _bygg_blaytor_mm)
