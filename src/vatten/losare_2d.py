"""Fysikalisk nivå (fas 3): 2D lokal tröghet som lösare i kärnans graf.

Lösare `vatten.2d` (version 1): K1-filer + planscenario (K9, utplattat) + regn (K4) →
`kor_2d_lokal_troghet` med valfria sänktermer (`tvad.kalltermer`) → K6 (`max_djup.tif`,
`max_hastighet.tif`, `fara.tif`, `tid_till_0_1m.tif`, `tid_till_0_2m.tif`, `run.json`).

Analystyper (modul "vatten"), alla samma beräkning och därmed samma cachenyckel:
`maxdjup_2d`, `fara_2d`, `tid_till_djup`. Parametrar:

- regn: `regn_id` (inbyggt förval, `gemensamt.regn`) eller `regn_tid_s` + `regn_mm_h` (K4).
- `slut_tid_s` (valfri), `subgrid_faktor` (1 = full 2D), `ignorera_typer`.
- `avtappning_mm_h` (likformig kapacitet, standard 0 mm/h: ledningsnätet antas fullt),
  `avtappning_omraden` (valfria polygoner med eget värde, `sankgraf.avtappning`) och
  `brunnar_igensatta_andel` (K5). Värdet och källan står i mätvärdena.
- `takvatten` (standard på) och `takvatten_andel_ledning` (standard 0): regn på byggnader
  avrinner till marken längs fasaderna (`sankgraf.takvatten`; byggnaderna som cellgrupper,
  okänd takform = brutet tak).

Version 2 (2026-11-22): takvatten som standard.
- `infiltration`: `{jordart = "...", initial_mm = ...}` (valfri; utan den ingen infiltration
  och ingen initial förlust).

Basens K1-filer hittas via `vatten.registrera_bas`.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from gemensamt.regn import skapa_regn_fran_spec
from karna.fraga import AnalysSteg, registrera_analystyp
from karna.graf import Losare, Nod
from karna.scenario import Andring, Planscenario
from lapp.tillampa import tillampa_lapp
from sankgraf.avtappning import avtappning_raster, validera_omraden
from sankgraf.avtappning import beskrivning as avtappning_beskrivning
from sankgraf.hierarki import _applicera_oppningar
from sankgraf.takvatten import (
    TAKVATTEN_AV_ANTAGANDE,
    TakPolygon,
    bygg_takvatten,
    las_takpolygoner,
)
from sankgraf.typer import MARKSLAG_BYGGNAD
from tvad.kalltermer import Avtappning, Infiltration2D, Kalltermer
from tvad.lokal_troghet import kor_2d_lokal_troghet, skriv_tvad_resultat_k6
from tvad.rannsten_1d import (
    diskretisera_rannsten_1d,
    exportera_rannsten_flode_geojson,
    kor_kopplad_1d_2d,
)
from tvad.uppstroms_inflode import RandInflode
from vatten.blaytor import BlaytorFel, las_k1
from vatten.losare import _BASER, K1_ROLLER, MODUL, _tak
from vatten.rimlighet import MAX_FYSIKALISK_HASTIGHET_M_S, kontrollera_skyfall_rimlighet
from vatten.scenario_lapp import scenario_till_lapp

ANALYSTYPER_2D = ("maxdjup_2d", "fara_2d", "tid_till_djup")
_PARAMETRAR = {
    "regn_id", "regn_tid_s", "regn_mm_h", "slut_tid_s", "subgrid_faktor", "ignorera_typer",
    "oppna_rander",
    "avtappning_mm_h", "brunnar_igensatta_andel", "infiltration",
    "avtappning_omraden", "takvatten", "takvatten_andel_ledning",
    "rannsten_1d", "rannsten_korbana_sida",
    "enhet", "precision",
    "vattenniva_rh2000_m", "recipient_vattenniva_rh2000_m",
    "uppstroms_inflode",
    "max_fysikalisk_hastighet_m_s",
}


def _las_takpolygoner_for_2d(
    indata: Mapping[str, Path], p: Mapping[str, Any]
) -> tuple[TakPolygon, ...]:
    """Läser `byggnader.gpkg` (K1 v2) och ev. `byggnad_ny` ur planscenario, deduplicerat på id."""
    sedda: dict[str, TakPolygon] = {}
    bygg_fil = indata.get("byggnader")
    if bygg_fil is None and "mark" in indata:
        kandidat = Path(indata["mark"]).parent / "byggnader.gpkg"
        if kandidat.is_file():
            bygg_fil = kandidat
    if bygg_fil is not None and Path(bygg_fil).is_file():
        for tp in las_takpolygoner(bygg_fil):
            sedda.setdefault(tp.byggnad_id, tp)
    for a in p.get("andringar") or ():
        if not isinstance(a, Mapping) or a.get("typ") != "byggnad_ny":
            continue
        geom = a.get("geometri")
        if not isinstance(geom, Mapping) or geom.get("type") != "Polygon":
            continue
        coords = geom.get("coordinates")
        if not isinstance(coords, list | tuple) or not coords:
            continue
        yttre = tuple((float(pt[0]), float(pt[1])) for pt in coords[0])
        hal = tuple(tuple((float(pt[0]), float(pt[1])) for pt in ring) for ring in coords[1:])
        eg_raw = a.get("egenskaper")
        eg: Mapping[str, Any] = eg_raw if isinstance(eg_raw, Mapping) else {}
        bid = str(a.get("andring_id", ""))
        if bid and len(yttre) >= 3:
            az_raw = eg.get("takfall_azimut_grader")
            az = (
                float(az_raw)
                if isinstance(az_raw, int | float) and not isinstance(az_raw, bool)
                else None
            )
            tf_raw = eg.get("takform")
            sedda[bid] = TakPolygon(
                byggnad_id=bid,
                polygon=yttre,
                hal=hal,
                takform=str(tf_raw) if tf_raw is not None else None,
                takfall_azimut_grader=az,
            )
    return tuple(sedda[bid] for bid in sorted(sedda))


def _regn(p: Mapping[str, Any]) -> tuple[list[float], list[float]]:
    if p.get("regn_id") is not None:
        if p.get("regn_tid_s") is not None:
            raise BlaytorFel("Ange antingen regn_id eller regn_tid_s/regn_mm_h, inte båda.")
        serie = skapa_regn_fran_spec(regn_id=str(p["regn_id"]))
        return list(serie.tid_s), list(serie.intensitet_mm_h)
    if p.get("regn_tid_s") is None or p.get("regn_mm_h") is None:
        raise BlaytorFel("2D-analysen kräver regn_id eller regn_tid_s + regn_mm_h.")
    return [float(t) for t in p["regn_tid_s"]], [float(i) for i in p["regn_mm_h"]]


def _kor_2d(indata: Mapping[str, Path], p: Mapping[str, Any], ut: Path) -> dict[str, Any]:
    indata_kor = {r: indata[r] for r in K1_ROLLER if r in indata}
    if "recipient" not in indata_kor and "mark" in indata_kor:
        rec_kand = Path(indata_kor["mark"]).parent / "recipient.tif"
        if rec_kand.is_file():
            indata_kor["recipient"] = rec_kand
    k1 = las_k1(indata_kor)
    mark_z, markslag = k1.mark_z, k1.markslag
    recipient_mask = k1.recipient_mask
    oppningar = k1.oppningar
    brytlinjer = list(k1.brytlinjer)
    andrade = 0
    if p.get("andringar"):
        scenario = Planscenario(
            scenario_id="scenario",
            bas_recept=tuple(p["bas_recept"]),
            andringar=tuple(Andring.fran_dict(a) for a in p["andringar"]),
        )
        som = scenario_till_lapp(scenario, ignorera_typer=tuple(p.get("ignorera_typer", ())))
        t = tillampa_lapp(
            k1.mark_z, k1.osakerhet_z, k1.markslag, k1.geo, som.lapp,
            bas_recept_sha256=str(p["bas_recept"][0]),
            bas_brytlinjer=k1.brytlinjer, bas_oppningar=k1.oppningar,
        )
        mark_z, markslag = t.mark_z, t.markslag
        brytlinjer = list(t.alla_brytlinjer)  # basens (efter ev. borttag), gatornas och ritade
        oppningar = t.oppningar
        andrade = int(np.count_nonzero(t.andrad_mask))
    raa_markslag = markslag
    if oppningar:
        mark_z, markslag = _applicera_oppningar(mark_z, markslag, k1.geo, oppningar)

    avt_mm_h = float(p.get("avtappning_mm_h", 0.0))
    omr = validera_omraden(p.get("avtappning_omraden"))
    kap = avtappning_raster(k1.geo, avt_mm_h, omr)
    angiven = bool(p.get("avtappning_angiven", "avtappning_mm_h" in p))
    avt_info = avtappning_beskrivning(avt_mm_h, omr, angiven=angiven)
    avtappning = None
    if np.any(kap > 0.0):
        avtappning = Avtappning(
            kap,
            brunnar_igensatta_andel=float(p.get("brunnar_igensatta_andel", 0.0)),
            kalla=str(avt_info["avtappning_kalla"]),
        )
    tak = _tak(p)
    takvatten = None
    if tak["takvatten"]:
        takpolygoner = _las_takpolygoner_for_2d(indata, p)
        oppning_mask = (
            np.asarray(
                (raa_markslag == MARKSLAG_BYGGNAD) & (markslag != MARKSLAG_BYGGNAD),
                dtype=np.bool_,
            )
            if oppningar
            else None
        )
        takvatten = bygg_takvatten(
            mark_z,
            markslag,
            k1.geo,
            byggnader=takpolygoner,
            andel_ledning=float(tak["takvatten_andel_ledning"]),
            oppning_mask=(
                oppning_mask
                if (oppning_mask is not None and np.any(oppning_mask))
                else None
            ),
        )
    infiltration = None
    if p.get("infiltration") is not None:
        inf = p["infiltration"]
        infiltration = Infiltration2D.fran_markslag(
            markslag,
            inf["jordart"],
            initial_mm=float(inf["initial_mm"]),
            hog_markfukt=bool(inf.get("hog_markfukt", False)),
            tjale=bool(inf.get("tjale", False)),
        )
    termer = Kalltermer(avtappning=avtappning, infiltration=infiltration)
    aktiva_termer = termer if (avtappning is not None or infiltration is not None) else None
    tider, mm_h = _regn(p)
    vattenniva = p.get("vattenniva_rh2000_m")
    rec_vattenniva = p.get("recipient_vattenniva_rh2000_m")
    rec_vattenniva_f = float(rec_vattenniva) if rec_vattenniva is not None else None
    vattenniva_f = (
        rec_vattenniva_f
        if rec_vattenniva_f is not None
        else (float(vattenniva) if vattenniva is not None else None)
    )
    oppna_rander = bool(p.get("oppna_rander", True))
    subgrid_faktor = int(p.get("subgrid_faktor", 1))
    rand_inflode: RandInflode | None = None
    if p.get("uppstroms_inflode") is not None:
        raw_inf = p["uppstroms_inflode"]
        rand_inflode = (
            raw_inf if isinstance(raw_inf, RandInflode) else RandInflode.fran_dict(raw_inf)
        )

    # Valfri 1D-rännstenslänk längs 3D-kantstenar (`rannsten_1d="auto"` aktiveras automatiskt
    # när K1 brytlinjer.gpkg innehåller 3D-kantstenar med `z_kron_rh2000`). Körs som EN enda
    # kopplad 1D/2D-simulering så att alla K6-raster och volymbalansen kommer ur samma fysik.
    rannsten_lage = p.get("rannsten_1d", "auto")
    kantstenar_3d = [
        b
        for b in brytlinjer
        if b.typ in ("kantsten", "sankt_kantsten") and b.z_kron_rh2000 is not None
    ]
    kor_1d = bool(
        (rannsten_lage is True and any(b.typ in ("kantsten", "sankt_kantsten") for b in brytlinjer))
        or (rannsten_lage == "auto" and kantstenar_3d)
    )
    if kor_1d and subgrid_faktor > 1:
        if rannsten_lage is True:
            raise BlaytorFel(
                f"1D-rännstenskoppling (rannsten_1d=True) kräver subgrid_faktor=1, "
                f"fick {subgrid_faktor}."
            )
        kor_1d = False

    rannsten_info: dict[str, Any] = {"rannsten_1d_aktiv": False}
    varningar: list[str] = []
    if kor_1d and rand_inflode is not None and not rand_inflode.tom:
        if rannsten_lage is True:
            raise BlaytorFel(
                "uppstroms_inflode stöds ännu inte tillsammans med rannsten_1d=True; "
                "sätt rannsten_1d=False."
            )
        kor_1d = False
        varningar.append(
            "1D-rännstenskoppling inaktiverades i auto-läge eftersom uppstroms_inflode angavs."
        )
    if kor_1d:
        enhet_begard = str(p.get("enhet", "cpu"))
        precision_begard = str(p.get("precision", "f64"))
        if enhet_begard != "cpu":
            varningar.append(
                f"1D-rännstenskoppling körs på CPU f64; enhet={enhet_begard!r} "
                "föll tillbaka till 'cpu'."
            )
        if precision_begard != "f64":
            varningar.append(
                f"1D-rännstenskoppling körs i f64; precision={precision_begard!r} "
                "föll tillbaka till 'f64'."
            )
        lank_linjer = kantstenar_3d or [
            b for b in brytlinjer if b.typ in ("kantsten", "sankt_kantsten")
        ]
        lank = diskretisera_rannsten_1d(
            lank_linjer,
            mark_z,
            markslag,
            k1.geo,
            korbana_sida=str(p.get("rannsten_korbana_sida", "vanster")),
            oppen_nedstroms=oppna_rander,
        )
        if lank.hoppade_segment > 0:
            varningar.append(
                f"1D-rännstenskoppling hoppade över {lank.hoppade_segment} "
                "kantstenssegment utan aktiv körbanecell eller z_botten_rh2000."
            )
        for v_txt in varningar:
            logging.getLogger(__name__).warning(v_txt)
        res_1d = kor_kopplad_1d_2d(
            mark_z,
            markslag,
            k1.geo,
            tider,
            mm_h,
            lank,
            brytlinjer=brytlinjer,
            slut_tid_s=p.get("slut_tid_s"),
            oppna_rander=oppna_rander,
            kalltermer=aktiva_termer,
            takvatten=takvatten,
            vattenniva_rh2000_m=vattenniva_f,
            recipient_mask=recipient_mask,
            recipient_vattenniva_rh2000_m=rec_vattenniva_f,
        )
        res = res_1d.till_tvad_resultat()
        gj_fil = exportera_rannsten_flode_geojson(res_1d, ut / "rannsten_flode.geojson")
        rannsten_info = {
            "rannsten_1d_aktiv": True,
            "rannsten_1d_fil": gj_fil.name,
            "rannsten_1d_segment": lank.antal,
            "rannsten_1d_kedjor": lank.antal_kedjor,
            "rannsten_1d_max_djup_m": float(np.max(res_1d.max_djup_1d_m)),
            "rannsten_1d_overfall_sankt_m3": res_1d.overfall_sankt_m3,
            "rannsten_1d_overfall_hog_m3": res_1d.overfall_hog_m3,
            "rannsten_1d_volymfel_rel": res_1d.volymfel_rel,
        }
    else:
        res = kor_2d_lokal_troghet(
            mark_z, markslag, k1.geo, tider, mm_h,
            slut_tid_s=p.get("slut_tid_s"),
            subgrid_faktor=subgrid_faktor,
            oppna_rander=oppna_rander,
            kalltermer=aktiva_termer,
            takvatten=takvatten,
            brytlinjer=brytlinjer,
            enhet=str(p.get("enhet", "cpu")),
            precision=p.get("precision", "f64"),
            vattenniva_rh2000_m=vattenniva_f,
            recipient_mask=recipient_mask,
            recipient_vattenniva_rh2000_m=rec_vattenniva_f,
            rand_inflode=rand_inflode,
        )
        varningar.extend(res.varningar)

    max_v_grans = float(p.get("max_fysikalisk_hastighet_m_s", MAX_FYSIKALISK_HASTIGHET_M_S))
    rimlighet = kontrollera_skyfall_rimlighet(
        res.max_djup_m,
        mark_z,
        markslag,
        k1.geo,
        max_hastighet_m_s=res.max_hastighet_m_s,
        max_fysikalisk_hastighet_m_s=max_v_grans,
        kasta_vid_fel=True,
        recipient_mask=recipient_mask,
    )
    varningar.extend(rimlighet.varningar)

    extra_k6: dict[str, Any] = dict(rimlighet.till_matvarden())
    if rand_inflode is not None:
        slut_t_sam = float(p["slut_tid_s"]) if p.get("slut_tid_s") is not None else tider[-1]
        extra_k6["uppstroms_inflode"] = rand_inflode.sammanfattning(tider[0], slut_t_sam)

    k6_param: dict[str, Any] = {"losare": "vatten.2d"}
    if vattenniva_f is not None:
        k6_param["vattenniva_rh2000_m"] = vattenniva_f
    skriv_tvad_resultat_k6(
        res,
        k1.geo,
        ut,
        parametrar=k6_param,
        varningar=varningar,
        extra_matvarden=extra_k6,
    )

    return {
        "max_djup_m": float(np.nanmax(res.max_djup_m)),
        "max_hastighet_m_s": float(np.nanmax(res.max_hastighet_m_s)),
        "max_fara_m2_s": float(np.nanmax(res.fara_m2_s)),
        "in_m3": res.in_m3,
        "ut_m3": res.ut_m3,
        "lagrat_m3": res.lagrat_m3,
        "rand_in_m3": res.rand_in_m3,
        "avtappat_m3": res.avtappat_m3,
        "infiltrerat_m3": res.infiltrerat_m3,
        "initial_forlust_m3": res.initial_forlust_m3,
        "volymfel_rel": res.volymfel_rel,
        "antal_tidssteg": res.antal_tidssteg,
        "kortid_s": res.kortid_s,
        "berakningsplats": res.berakningsplats,
        "anvande_rust": res.anvande_rust,
        "andrade_celler": andrade,
        "sanktermer": termer.beskrivning(),
        **avt_info,
        **rannsten_info,
        **extra_k6,
        **({"varningar": list(dict.fromkeys(varningar))} if varningar else {}),
        **(
            takvatten.sammanfattning()
            if takvatten is not None
            else {"takvatten": False, "takvatten_antagande": TAKVATTEN_AV_ANTAGANDE}
        ),
        "volymbalans": res.volymbalans(),
    }


LOSARE_2D = Losare("vatten.2d", "2", _kor_2d, modul=MODUL)


def nod_2d(scenario: Planscenario, parametrar: Mapping[str, Any]) -> Nod:
    """Nod för 2D-körning av scenariot (basen om scenariot saknar ändringar)."""
    okanda = set(parametrar) - _PARAMETRAR
    if okanda:
        raise BlaytorFel(f"Okända parametrar för 2D-analysen: {sorted(okanda)}.")
    if len(scenario.bas_recept) != 1:
        raise BlaytorFel("2D-analysen stöder i dag ett bas_recept (en K1-ruta) per scenario.")
    bas = scenario.bas_recept[0]
    if bas not in _BASER:
        raise BlaytorFel(f"Basen {bas[:12]}… är inte registrerad (registrera_bas).")
    _regn(parametrar)  # validera tidigt
    p = dict(parametrar)
    if "vattenniva_rh2000_m" in p and p["vattenniva_rh2000_m"] is not None:
        vn = p["vattenniva_rh2000_m"]
        if isinstance(vn, bool) or not isinstance(vn, int | float) or not math.isfinite(float(vn)):
            raise BlaytorFel(f"vattenniva_rh2000_m måste vara ett ändligt tal, fick {vn!r}.")
        p["vattenniva_rh2000_m"] = float(vn)
    if "recipient_vattenniva_rh2000_m" in p and p["recipient_vattenniva_rh2000_m"] is not None:
        rvn = p["recipient_vattenniva_rh2000_m"]
        if (
            isinstance(rvn, bool)
            or not isinstance(rvn, int | float)
            or not math.isfinite(float(rvn))
        ):
            raise BlaytorFel(
                f"recipient_vattenniva_rh2000_m måste vara ett ändligt tal, fick {rvn!r}."
            )
        p["recipient_vattenniva_rh2000_m"] = float(rvn)
    if "oppna_rander" in p and not isinstance(p["oppna_rander"], bool):
        raise BlaytorFel(f"oppna_rander måste vara true eller false, fick {p['oppna_rander']!r}.")
    if "uppstroms_inflode" in p:
        raw_inf = p["uppstroms_inflode"]
        if raw_inf is None:
            del p["uppstroms_inflode"]
        elif isinstance(raw_inf, RandInflode):
            p["uppstroms_inflode"] = raw_inf.till_dict()
        elif isinstance(raw_inf, Mapping):
            try:
                p["uppstroms_inflode"] = RandInflode.fran_dict(raw_inf).till_dict()
            except (KeyError, TypeError, ValueError) as exc:
                raise BlaytorFel(f"Ogiltig uppstroms_inflode: {exc}") from exc
        else:
            raise BlaytorFel(
                "uppstroms_inflode måste vara en RandInflode eller ett serialiserat objekt."
            )
    if "max_fysikalisk_hastighet_m_s" in p:
        mv = p["max_fysikalisk_hastighet_m_s"]
        if mv is None:
            del p["max_fysikalisk_hastighet_m_s"]
        elif (
            isinstance(mv, bool)
            or not isinstance(mv, int | float)
            or not math.isfinite(float(mv))
            or float(mv) <= 0.0
        ):
            raise BlaytorFel(
                f"max_fysikalisk_hastighet_m_s måste vara ändligt och > 0, fick {mv!r}."
            )
        else:
            p["max_fysikalisk_hastighet_m_s"] = float(mv)
    p.update(_tak(p))
    p["avtappning_angiven"] = "avtappning_mm_h" in parametrar
    p["avtappning_mm_h"] = float(p.get("avtappning_mm_h", 0.0))
    if "avtappning_omraden" in p:
        p["avtappning_omraden"] = validera_omraden(p["avtappning_omraden"])
    p["ignorera_typer"] = sorted(p.get("ignorera_typer", ()))
    p["bas_recept"] = list(scenario.bas_recept)
    p["andringar"] = sorted(
        (a.till_dict() for a in scenario.andringar), key=lambda d: d["andring_id"]
    )
    indata_nod = dict(_BASER[bas])
    if "byggnader" not in indata_nod and "mark" in indata_nod:
        bygg_fil = Path(indata_nod["mark"]).parent / "byggnader.gpkg"
        if bygg_fil.is_file():
            indata_nod["byggnader"] = bygg_fil
    if "recipient" not in indata_nod and "mark" in indata_nod:
        rec_fil = Path(indata_nod["mark"]).parent / "recipient.tif"
        if rec_fil.is_file():
            indata_nod["recipient"] = rec_fil
    return Nod(LOSARE_2D, indata_nod, p)


def _bygg(steg: AnalysSteg, scenario: Planscenario) -> Nod:
    if scenario.forald is not None:
        raise BlaytorFel("2D-analysen väntar sig ett utplattat scenario (kör via kor_fraga).")
    return nod_2d(scenario, steg.parametrar)


def registrera_2d() -> None:
    """Anmäler 2D-analystyperna till kärnan (idempotent)."""
    for typ in ANALYSTYPER_2D:
        registrera_analystyp(typ, MODUL, _bygg)
