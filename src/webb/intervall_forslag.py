"""Monoton intervallanalys på ritade planförslag (`efter`) för vatten (K40) och SVF (K41).

Tillämpar K9-scenarier och valfria K3-lappar / inline-ritlager strikt i minnet utan att skriva
något på disk (säkert för `lasare`). Undviker de fyra fysik- och kontraktsfällorna i
`docs/validering/intervall-forslag-notat.md`:
1. Bifurkationer detekteras alltid om på `efter_graf`.
2. `före`/`efter` matchas aldrig via råa `nod_id` (enbart via fasta entrékoordinater).
3. `fore` och `efter` redovisas sida vid sida; skillnadsintervall märks uttryckligen som yttre
   Minkowski-gräns `[efter_min - fore_max, efter_max - fore_min]` (`garanterad_snave_monoton`).
4. SVF `före`/`efter` jämförs enbart på gemensamt öppen, ändlig mark
   `(~bygg_mask_fore) & (~bygg_mask_efter) & (~nan_mask)`.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from numpy.typing import NDArray

from dagsljus.horisont import HorisontFel
from dagsljus.intervall import (
    horisont_1d_konvext_holje,
    kor_monoton_svf_intervall,
)
from dynamik.intervall import IntervallResultat
from dynamik.nodmodell import DynamikFel, EntrePunkt
from karna import ritlager as ritl
from karna.geometri.lasa import las_terrang
from karna.geometri.rasterfil import GeometriFel, ruta_fran_geo
from karna.geometri.tillampa import _ny_post, _polygon, _rivning_markslag
from karna.geometri.tillampa import _tal as _geom_tal
from karna.k9_till_k1 import dela_andringar, k9_till_lapp
from karna.ritat import RitatFel
from karna.scenario import Andring, Planscenario, ScenarioFel, las_scenario
from lapp.kontrakt import LappFel, ProjektLapp
from lapp.lokal_omrakning import uppdatera_sankgraf_lokalt
from lapp.tillampa import tillampa_lapp
from markmodell.byggnadsregister import (
    ByggnadsPost,
    ByggnadsregisterFel,
    las_byggnader_gpkg,
)
from markmodell.hinder_oppningar import HARDGJORT
from sankgraf.bifurkation import detektera_bifurkationer
from sankgraf.hierarki import sammanfoga_rutor
from sankgraf.takvatten import (
    TakPolygon,
    TakvattenFel,
    bygg_takvatten,
    las_takpolygoner,
    med_takvatten,
    med_takvatten_graf,
)
from sankgraf.typer import MARKSLAG_BYGGNAD, SankGraf, SankGrafFel
from testsvit.k1_io import GeoTransformInfo, K1FormatFel
from webb.api_gemensamt import (
    LaddatOmrade,
    _bestam_overlapp_m_rutor,
    _bygg_projektlapp_fran_payload,
    _extrakt_svf_terrang_och_byggnader,
    _K1Markmodell,
    _till_andligt_tal,
    _tolka_tal,
)
from webb.fel import FlodenWebbFel

if TYPE_CHECKING:
    from webb.api import FlodenApiApp


@dataclass(frozen=True)
class VattenForslagBegaran:
    """Tolkade förslagsfält för `POST /api/analys/intervall`."""

    scenario: str | None
    ritlager: Mapping[str, Any] | None
    andringar: list[dict[str, Any]] | None
    lapp: Mapping[str, Any] | None
    entreer: tuple[EntrePunkt, ...]

    @property
    def har_andring(self) -> bool:
        return (
            self.scenario is not None
            or self.ritlager is not None
            or self.andringar is not None
            or self.lapp is not None
        )


@dataclass(frozen=True)
class SvfForslagBegaran:
    """Tolkade förslagsfält för `POST /api/analys/svf-intervall`."""

    scenario: str | None
    ritlager: Mapping[str, Any] | None
    andringar: list[dict[str, Any]] | None
    osakerhet_ny_byggnad_m: float


def _tolka_scenario_falt(payload: Mapping[str, Any]) -> str | None:
    if "scenario" not in payload or payload["scenario"] is None:
        return None
    raw = payload["scenario"]
    if not isinstance(raw, str) or not raw.strip():
        raise FlodenWebbFel(
            "Fältet 'scenario' ska vara ett sparat scenarios id (text).", status_kod=400
        )
    return raw.strip()


def _tolka_inline_ritlager_och_andringar(
    payload: Mapping[str, Any],
) -> tuple[Mapping[str, Any] | None, list[dict[str, Any]] | None]:
    raw_rit = payload.get("ritlager")
    if raw_rit is not None and not isinstance(raw_rit, Mapping):
        raise FlodenWebbFel("Fältet 'ritlager' måste vara ett JSON-objekt.", status_kod=400)
    raw_andr = payload.get("andringar")
    andringar: list[dict[str, Any]] | None = None
    if raw_andr is not None:
        if not isinstance(raw_andr, list) or not all(isinstance(a, Mapping) for a in raw_andr):
            raise FlodenWebbFel(
                "Fältet 'andringar' måste vara en lista av JSON-objekt.", status_kod=400
            )
        andringar = [dict(a) for a in raw_andr]
    return raw_rit, andringar


def _tolka_entreer(payload: Mapping[str, Any]) -> tuple[EntrePunkt, ...]:
    ut: list[EntrePunkt] = []
    for falt in ("entreer", "grann_entreer"):
        raw = payload.get(falt)
        if raw is None:
            continue
        if not isinstance(raw, list):
            raise FlodenWebbFel(f"Fältet '{falt}' måste vara en lista.", status_kod=400)
        for idx, item in enumerate(raw):
            if not isinstance(item, Mapping):
                raise FlodenWebbFel(
                    f"Varje post i '{falt}' måste vara ett JSON-objekt.", status_kod=400
                )
            for k in ("e_m", "n_m"):
                if k not in item:
                    raise FlodenWebbFel(f"{falt}[{idx}] saknar '{k}'.", status_kod=400)
            e_val = _till_andligt_tal(item["e_m"], f"{falt}[{idx}].e_m")
            n_val = _till_andligt_tal(item["n_m"], f"{falt}[{idx}].n_m")
            grans_raw = item.get("gransdjup_m", 0.10)
            grans_val = _till_andligt_tal(grans_raw, f"{falt}[{idx}].gransdjup_m")
            if grans_val < 0.0:
                raise FlodenWebbFel(
                    f"{falt}[{idx}].gransdjup_m måste vara ett tal >= 0.", status_kod=400
                )
            raw_eid = item.get("entre_id")
            if raw_eid is not None and not isinstance(raw_eid, str):
                raise FlodenWebbFel(f"{falt}[{idx}].entre_id måste vara text.", status_kod=400)
            eid = (raw_eid or f"{falt}-{idx + 1}").strip()
            if not eid:
                eid = f"{falt}-{idx + 1}"
            ut.append(
                EntrePunkt(
                    entre_id=eid,
                    e_m=e_val,
                    n_m=n_val,
                    gransdjup_m=grans_val,
                )
            )
    return tuple(ut)


def tolka_vatten_intervall_forslag(payload: Mapping[str, Any]) -> VattenForslagBegaran | None:
    """Tolkar additiva förslagsfält för `POST /api/analys/intervall`, eller `None` för baslinje."""
    scenario = _tolka_scenario_falt(payload)
    ritlager, andringar = _tolka_inline_ritlager_och_andringar(payload)
    raw_lapp = payload.get("lapp")
    if raw_lapp is not None and not isinstance(raw_lapp, Mapping):
        raise FlodenWebbFel("Fältet 'lapp' måste vara ett JSON-objekt.", status_kod=400)
    entreer = _tolka_entreer(payload)
    if (
        scenario is None
        and ritlager is None
        and andringar is None
        and raw_lapp is None
        and not entreer
    ):
        return None
    return VattenForslagBegaran(
        scenario=scenario,
        ritlager=ritlager,
        andringar=andringar,
        lapp=raw_lapp,
        entreer=entreer,
    )


def tolka_svf_intervall_forslag(
    payload: Mapping[str, Any], standard_osakerhet_m: float
) -> SvfForslagBegaran | None:
    """Tolkar additiva förslagsfält för `/api/analys/svf-intervall`, eller `None` för baslinje."""
    scenario = _tolka_scenario_falt(payload)
    ritlager, andringar = _tolka_inline_ritlager_och_andringar(payload)
    osakerhet_ny = _tolka_tal(payload, "osakerhet_ny_byggnad_m", standard_osakerhet_m)
    if scenario is None and ritlager is None and andringar is None:
        return None
    return SvfForslagBegaran(
        scenario=scenario,
        ritlager=ritlager,
        andringar=andringar,
        osakerhet_ny_byggnad_m=osakerhet_ny,
    )


def ladda_forslag_andringar(
    app: FlodenApiApp,
    omrade_id: str,
    scenario: str | None,
    inline_ritlager: Mapping[str, Any] | None,
    inline_andringar: Sequence[Mapping[str, Any]] | None,
) -> tuple[Andring, ...]:
    """Läser K9-ändringar från sparat scenario (404 om okänt) och/eller inline-förslag."""
    ra_andringar: list[dict[str, Any]] = []
    if scenario is not None:
        if app.kartverktyg.finns_scenario(omrade_id, scenario):
            try:
                sc_dok = app.kartverktyg.hamta_scenario(omrade_id, scenario)
            except FlodenWebbFel as exc:
                if exc.status_kod != 404:
                    raise
                sc_dok = app.kartverktyg._las(omrade_id, scenario)  # noqa: SLF001 - samma paket
            sc_andr = sc_dok.get("andringar")
            andr_lista = (
                [dict(a) for a in sc_andr if isinstance(a, Mapping)]
                if isinstance(sc_andr, list)
                else []
            )
            if andr_lista:
                ra_andringar.extend(andr_lista)
                if sc_dok.get("ritlager") is not None:
                    try:
                        rit_k9 = ritl.oversatt(sc_dok["ritlager"]).k9
                    except RitatFel as exc:
                        raise FlodenWebbFel(
                            f"Ogiltigt ritlager i scenario '{scenario}': {exc}", status_kod=400
                        ) from exc
                    bef_ids = {str(a.get("andring_id", "")) for a in andr_lista}
                    ra_andringar.extend(
                        a for a in rit_k9 if str(a.get("andring_id", "")) not in bef_ids
                    )
            elif sc_dok.get("ritlager") is not None:
                try:
                    ra_andringar.extend(ritl.oversatt(sc_dok["ritlager"]).k9)
                except RitatFel as exc:
                    raise FlodenWebbFel(
                        f"Ogiltigt ritlager i scenario '{scenario}': {exc}", status_kod=400
                    ) from exc
        else:
            hittad_fil: Path | None = None
            try:
                kalla = app.kartverktyg.kalla(omrade_id)
            except FlodenWebbFel:
                kalla = None
            if kalla is not None and kalla.mapp is not None:
                sfil = kalla.mapp / "scenarier.json"
                if sfil.is_file():
                    try:
                        raw = json.loads(sfil.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        raw = {}
                    for post in raw.get("scenarier", []) if isinstance(raw, Mapping) else []:
                        if isinstance(post, Mapping) and post.get("slug") == scenario:
                            for nyckel in ("k9_vatten", "k9_dagsljus", "k9"):
                                rel = post.get(nyckel)
                                if isinstance(rel, str) and (kalla.mapp / rel).is_file():
                                    hittad_fil = kalla.mapp / rel
                                    break
                            break
            if hittad_fil is None:
                raise FlodenWebbFel(
                    f"Det finns inget sparat scenario '{scenario}' för '{omrade_id}'.",
                    status_kod=404,
                )
            try:
                sc_obj = las_scenario(hittad_fil)
            except (ScenarioFel, OSError) as exc:
                raise FlodenWebbFel(
                    f"Kunde inte läsa scenario '{scenario}': {exc}", status_kod=400
                ) from exc
            ra_andringar.extend(a.till_dict() for a in sc_obj.andringar)

    if inline_ritlager is not None or inline_andringar is not None:
        fria: list[dict[str, Any]] = []
        if inline_andringar is not None:
            if isinstance(inline_andringar, str | bytes | Mapping) or not isinstance(
                inline_andringar, Sequence
            ):
                raise FlodenWebbFel("Fältet 'andringar' måste vara en lista.", status_kod=400)
            for idx, raw_a in enumerate(inline_andringar):
                if not isinstance(raw_a, Mapping):
                    raise FlodenWebbFel(
                        f"Ogiltig K9-ändring på index {idx}: måste vara ett JSON-objekt.",
                        status_kod=400,
                    )
                fria.append(dict(raw_a))
        try:
            ihop, _ = ritl.sla_ihop(fria, inline_ritlager)
        except RitatFel as exc:
            raise FlodenWebbFel(f"Ogiltigt ritlager/förslag: {exc}", status_kod=400) from exc
        ra_andringar.extend(ihop)

    andringar_lista: list[Andring] = []
    sedda_id: set[str] = set()
    for d in ra_andringar:
        try:
            a = Andring.fran_dict(d)
        except (ScenarioFel, KeyError, TypeError, ValueError, OverflowError) as exc:
            raise FlodenWebbFel(f"Ogiltig K9-ändring: {exc}", status_kod=400) from exc
        if a.andring_id in sedda_id:
            raise FlodenWebbFel(f"Dubbelt andring_id '{a.andring_id}' i förslaget.", status_kod=400)
        sedda_id.add(a.andring_id)
        andringar_lista.append(a)
    andringar_lista.sort(key=lambda x: x.andring_id)
    return tuple(andringar_lista)


def _k1_mappar_och_version(omrade: _K1Markmodell | LaddatOmrade) -> tuple[tuple[Path, ...], bool]:
    if isinstance(omrade, _K1Markmodell):
        mappar = (
            omrade.k1_mappar
            if omrade.k1_mappar
            else ((omrade.k1_mapp,) if omrade.k1_mapp is not None else ())
        )
    else:
        mappar = (omrade.fall.mapp / "indata",)
    if not mappar:
        return (), False
    har_terr = [(m / "terrang.tif").is_file() for m in mappar]
    har_bygg = [(m / "byggnader.gpkg").is_file() for m in mappar]
    if any(har_bygg) and not all(har_terr):
        raise FlodenWebbFel("K1-rutan har byggnader.gpkg men saknar terrang.tif.", status_kod=400)
    if any(har_terr) != all(har_terr) or any(har_bygg) != all(har_bygg):
        raise FlodenWebbFel("Blandade K1 v1/v2-rutor stöds inte i förslagsanalys.", status_kod=400)
    return mappar, all(har_terr) and all(har_bygg)


def _ladda_bar_terrang_och_byggnader(
    mappar: Sequence[Path],
    omrade: _K1Markmodell | LaddatOmrade,
) -> tuple[NDArray[np.float32], dict[str, ByggnadsPost], dict[str, TakPolygon]]:
    """Läser bar terräng (RH 2000) samt byggnads- och takregister för K1 v2-rutor."""
    try:
        if len(mappar) == 1:
            terr_f32, geo_t = las_terrang(mappar[0])
            terrang_0 = np.asarray(terr_f32, dtype=np.float32)
        else:
            rutor_data: list[
                tuple[GeoTransformInfo, NDArray[np.float32], NDArray[np.float32], NDArray[np.uint8]]
            ] = []
            geos: list[GeoTransformInfo] = []
            for m in mappar:
                t_arr, g_i = las_terrang(m)
                geos.append(g_i)
                rutor_data.append(
                    (
                        g_i,
                        t_arr,
                        np.zeros(t_arr.shape, dtype=np.float32),
                        np.zeros(t_arr.shape, dtype=np.uint8),
                    )
                )
            overlapp_m = _bestam_overlapp_m_rutor(mappar, geos)
            geo_t, terrang_0, _, _ = sammanfoga_rutor(rutor_data, overlapp_m=overlapp_m)
    except (GeometriFel, K1FormatFel, SankGrafFel, OSError) as exc:
        raise FlodenWebbFel(f"Kunde inte läsa K1 v2-terräng: {exc}", status_kod=400) from exc

    if terrang_0.shape != omrade.mark_z.shape:
        raise FlodenWebbFel(
            f"terrang.tif ({terrang_0.shape}) matchar inte mark.tif ({omrade.mark_z.shape}).",
            status_kod=400,
        )

    reg: dict[str, ByggnadsPost] = {}
    tak_meta: dict[str, TakPolygon] = {}
    try:
        for m in mappar:
            bygg_fil = m / "byggnader.gpkg"
            for b in las_byggnader_gpkg(bygg_fil):
                reg.setdefault(b.byggnad_id, b)
            for tp in las_takpolygoner(bygg_fil):
                tak_meta.setdefault(tp.byggnad_id, tp)
    except (GeometriFel, ByggnadsregisterFel, OSError) as exc:
        raise FlodenWebbFel(f"Kunde inte läsa byggnader.gpkg: {exc}", status_kod=400) from exc
    return terrang_0, reg, tak_meta


def _kombinera_projektlapp(
    k3_andringar: Sequence[Andring],
    inline_lapp: Mapping[str, Any] | None,
    bas_sha: str,
    scenario_namn: str,
) -> ProjektLapp | None:
    lapp_k3: ProjektLapp | None = None
    if k3_andringar:
        try:
            dummy = Planscenario(
                scenario_id=scenario_namn,
                bas_recept=(bas_sha,),
                andringar=tuple(k3_andringar),
            )
            lapp_k3 = k9_till_lapp(k3_andringar, dummy)
        except (ScenarioFel, LappFel) as exc:
            raise FlodenWebbFel(f"Ogiltig K9-ändring: {exc}", status_kod=400) from exc

    lapp_inline: ProjektLapp | None = None
    if inline_lapp is not None:
        try:
            lapp_inline = _bygg_projektlapp_fran_payload({"lapp": inline_lapp}, bas_sha)
        except LappFel as exc:
            raise FlodenWebbFel(f"Ogiltig lapp: {exc}", status_kod=400) from exc

    if lapp_k3 is None:
        return lapp_inline
    if lapp_inline is None:
        return lapp_k3
    return ProjektLapp(
        lapp_id=lapp_inline.lapp_id,
        bas_recept=(bas_sha,),
        hojdytor=lapp_k3.hojdytor + lapp_inline.hojdytor,
        byggnader=lapp_k3.byggnader + lapp_inline.byggnader,
        gator=lapp_k3.gator + lapp_inline.gator,
        magasin=lapp_k3.magasin + lapp_inline.magasin,
        markslag_andringar=lapp_k3.markslag_andringar + lapp_inline.markslag_andringar,
        brytlinjer_nya=lapp_k3.brytlinjer_nya + lapp_inline.brytlinjer_nya,
        brytlinjer_bort=lapp_k3.brytlinjer_bort + lapp_inline.brytlinjer_bort,
        oppningar_nya=lapp_k3.oppningar_nya + lapp_inline.oppningar_nya,
        beskrivning=lapp_inline.beskrivning,
    )


def _ny_byggnad_med_valfri_entre(
    a: Andring,
    terrang: NDArray[np.float32],
    geo: GeoTransformInfo,
    reg: dict[str, ByggnadsPost],
) -> tuple[ByggnadsPost, EntrePunkt | None]:
    from markmodell.hinder_oppningar import _punkter_i_polygon

    ring, hal = _polygon(a)
    if a.andring_id in reg:
        raise ScenarioFel(f"byggnad_ny '{a.andring_id}': id:t finns redan i registret.")
    e = a.egenskaper
    tak = (
        _geom_tal(e, "tak_rh2000", a) if "tak_rh2000" in e and e["tak_rh2000"] is not None else None
    )
    hojd = _geom_tal(e, "hojd_m", a) if "hojd_m" in e and e["hojd_m"] is not None else None
    if hojd is not None and hojd <= 0.0:
        raise ScenarioFel(f"byggnad_ny '{a.andring_id}': hojd_m måste vara > 0.")

    # Beräkna markhöjd under fotavtrycket även på flerrutsmosaiker / med ev. NaN-kanter
    terr_arbete = terrang
    if not np.all(np.isfinite(terrang)):
        pe = [p[0] for p in ring]
        pn = [p[1] for p in ring]
        dx, dy = float(geo.pixelstorlek_x), float(geo.pixelstorlek_y)
        b_emin, b_emax = min(pe), max(pe)
        b_nmin, b_nmax = min(pn), max(pn)
        e_max = float(geo.x_min) + geo.bredd * dx
        n_min = float(geo.y_max) - geo.hojd * dy
        if b_emax < geo.x_min or b_emin > e_max or b_nmax < n_min or b_nmin > geo.y_max:
            raise ScenarioFel(f"byggnad_ny '{a.andring_id}' ligger utanför rutnätet.")
        c_emin = max(b_emin, geo.x_min - dx)
        c_emax = min(b_emax, e_max + dx)
        c_nmin = max(b_nmin, n_min - dy)
        c_nmax = min(b_nmax, geo.y_max + dy)
        kol0 = max(0, int(math.floor((c_emin - geo.x_min) / dx)) - 1)
        kol1 = min(geo.bredd, int(math.ceil((c_emax - geo.x_min) / dx)) + 1)
        rad0 = max(0, int(math.floor((geo.y_max - c_nmax) / dy)) - 1)
        rad1 = min(geo.hojd, int(math.ceil((geo.y_max - c_nmin) / dy)) + 1)
        e_v = geo.x_min + (np.arange(kol0, kol1, dtype=np.float64) + 0.5) * dx
        n_v = geo.y_max - (np.arange(rad0, rad1, dtype=np.float64) + 0.5) * dy
        if kol1 <= kol0 or rad1 <= rad0:
            raise ScenarioFel(f"byggnad_ny '{a.andring_id}' ligger utanför rutnätet.")
        sub_e, sub_n = np.meshgrid(e_v, n_v)
        mask = _punkter_i_polygon(sub_e, sub_n, ring)
        for h_ring in hal:
            mask &= ~_punkter_i_polygon(sub_e, sub_n, h_ring)
        sub_t = terrang[rad0:rad1, kol0:kol1]
        giltiga_v = sub_t[mask & np.isfinite(sub_t)]
        if giltiga_v.size == 0:
            raise ScenarioFel(
                f"byggnad_ny '{a.andring_id}' saknar ändliga markhöjder under fotavtrycket."
            )
        terr_arbete = np.where(
            np.isfinite(terrang), terrang, np.float32(float(np.median(giltiga_v)))
        )

    mm = ruta_fran_geo(geo)
    post = _ny_post(
        a.andring_id,
        ring,
        hal,
        e,
        terr_arbete,
        mm,
        a,
        tak_rh2000=tak,
        hojd_m=hojd,
        kalla="plan",
    )

    entre: EntrePunkt | None = None
    ep = e.get("entre_punkt")
    if ep is not None:
        if (
            not isinstance(ep, list | tuple)
            or len(ep) != 2
            or isinstance(ep[0], bool)
            or isinstance(ep[1], bool)
            or not isinstance(ep[0], int | float)
            or not isinstance(ep[1], int | float)
        ):
            raise ScenarioFel(
                f"byggnad_ny '{a.andring_id}': entre_punkt måste vara [e_m, n_m]."
            )
        try:
            ee, nn = float(ep[0]), float(ep[1])
            if not (math.isfinite(ee) and math.isfinite(nn)):
                raise ValueError("icke-ändlig koordinat")
            if "gransdjup_m" in e and e["gransdjup_m"] is not None:
                gd = _geom_tal(e, "gransdjup_m", a)
            elif "entre_rh2000" in e and e["entre_rh2000"] is not None:
                gd = max(0.0, _geom_tal(e, "entre_rh2000", a) - post.markhojd_rh2000)
            else:
                gd = 0.10
        except (TypeError, ValueError, OverflowError) as exc:
            raise ScenarioFel(f"byggnad_ny '{a.andring_id}': ogiltig entre_punkt: {exc}") from exc
        entre = EntrePunkt(entre_id=a.andring_id, e_m=ee, n_m=nn, gransdjup_m=max(0.0, gd))
    return post, entre


def _tillampa_geometri_pa_register(
    geom_andringar: Sequence[Andring],
    lapp_k3: ProjektLapp | None,
    terrang1: NDArray[np.float32],
    geo: GeoTransformInfo,
    reg: dict[str, ByggnadsPost],
) -> tuple[
    list[tuple[ByggnadsPost, Andring | None]],
    set[str],
    list[EntrePunkt],
]:
    """Applicerar K3-byggnader + K9 geometriändringar deterministiskt på byggnadsregistret."""
    refs = {
        str(a.egenskaper["byggnads_id"])
        for a in geom_andringar
        if a.typ in ("byggnad_bort", "byggnad_hojd")
    }
    nya_ids = {a.andring_id for a in geom_andringar if a.typ == "byggnad_ny"}
    if lapp_k3 is not None:
        nya_ids |= {kb.byggnad_id for kb in lapp_k3.byggnader}
    saknas = sorted(refs - set(reg) - nya_ids)
    if saknas:
        raise FlodenWebbFel(
            f"Okända byggnads_id (finns inte i byggnadsregistret): {saknas[:10]}",
            status_kod=400,
        )

    borttagna: list[tuple[ByggnadsPost, Andring | None]] = []
    nya_bygg_ids: set[str] = set()
    entreer: list[EntrePunkt] = []

    if lapp_k3 is not None:
        for kb in sorted(lapp_k3.byggnader, key=lambda b: b.byggnad_id):
            if kb.byggnad_id in reg:
                raise FlodenWebbFel(
                    f"Byggnad '{kb.byggnad_id}' finns redan i registret.", status_kod=400
                )
            mm = ruta_fran_geo(geo)
            try:
                post = _ny_post(
                    kb.byggnad_id,
                    kb.polygon,
                    (),
                    {},
                    np.where(np.isfinite(terrang1), terrang1, np.float32(0.0)),
                    mm,
                    None,
                    tak_rh2000=kb.tak_rh2000,
                    hojd_m=kb.hinderhojd_m,
                    kalla="plan",
                )
            except (ScenarioFel, ByggnadsregisterFel) as exc:
                raise FlodenWebbFel(str(exc), status_kod=400) from exc
            reg[kb.byggnad_id] = post
            nya_bygg_ids.add(kb.byggnad_id)
            entreer.append(
                EntrePunkt(
                    entre_id=kb.byggnad_id,
                    e_m=float(kb.entre_punkt[0]),
                    n_m=float(kb.entre_punkt[1]),
                    gransdjup_m=float(kb.gransdjup_m),
                )
            )

    steg = {"byggnad_ny": 0, "byggnad_hojd": 1, "byggnad_bort": 2, "vegetation": 3}
    ordnade = sorted(
        (a for a in geom_andringar if a.typ in steg),
        key=lambda a: (steg[a.typ], a.andring_id),
    )
    for a in ordnade:
        e = a.egenskaper
        if a.typ == "byggnad_ny":
            try:
                post, ny_entre = _ny_byggnad_med_valfri_entre(a, terrang1, geo, reg)
            except (ScenarioFel, ByggnadsregisterFel) as exc:
                raise FlodenWebbFel(f"Ogiltig byggnad_ny: {exc}", status_kod=400) from exc
            reg[a.andring_id] = post
            nya_bygg_ids.add(a.andring_id)
            if ny_entre is not None:
                entreer.append(ny_entre)
        elif a.typ == "byggnad_hojd":
            bid = str(e["byggnads_id"])
            givna = [k for k in ("hojd_m", "tak_rh2000", "delta_m") if k in e]
            if len(givna) != 1:
                raise FlodenWebbFel(
                    f"byggnad_hojd '{a.andring_id}': ange exakt en av hojd_m, tak_rh2000, delta_m.",
                    status_kod=400,
                )
            p = reg[bid]
            try:
                if givna[0] == "hojd_m":
                    ny_tak = p.markhojd_rh2000 + _geom_tal(e, "hojd_m", a)
                elif givna[0] == "tak_rh2000":
                    ny_tak = _geom_tal(e, "tak_rh2000", a)
                else:
                    ny_tak = p.takhojd_rh2000 + _geom_tal(e, "delta_m", a)
                if not math.isfinite(ny_tak) or abs(ny_tak) > float(np.finfo(np.float32).max):
                    raise FlodenWebbFel(
                        f"byggnad_hojd '{a.andring_id}': beräknad takhöjd överskrider "
                        "giltigt float32-intervall.",
                        status_kod=400,
                    )
                if ny_tak - p.markhojd_rh2000 <= 0.0:
                    raise FlodenWebbFel(
                        f"byggnad_hojd '{a.andring_id}': taket hamnar under marken.", status_kod=400
                    )
                reg[bid] = p.med_tak(ny_tak)
            except (ScenarioFel, ByggnadsregisterFel) as exc:
                raise FlodenWebbFel(str(exc), status_kod=400) from exc
        elif a.typ == "byggnad_bort":
            try:
                _rivning_markslag(e.get("markslag"), a)
            except ScenarioFel as exc:
                raise FlodenWebbFel(str(exc), status_kod=400) from exc
            bid = str(e["byggnads_id"])
            if bid not in reg:
                raise FlodenWebbFel(
                    f"byggnad_bort '{a.andring_id}': byggnad '{bid}' har redan tagits bort.",
                    status_kod=400,
                )
            borttagna.append((reg.pop(bid), a))
            nya_bygg_ids.discard(bid)

    return borttagna, nya_bygg_ids, entreer


def _fyll_rivna_byggceller(
    slag: NDArray[np.uint8],
    terrang: NDArray[np.float32],
    geo: GeoTransformInfo,
    borttagna: Sequence[tuple[ByggnadsPost, Andring | None]],
    kvarvarande: Sequence[ByggnadsPost],
) -> NDArray[np.uint8]:
    from scipy import ndimage

    from webb.api_gemensamt import _brann_in_byggnader_pa_geo

    fyll_slag = slag.copy()
    if not borttagna:
        return fyll_slag
    _, kvar_ut = _brann_in_byggnader_pa_geo(np.zeros_like(terrang), geo, list(kvarvarande))
    kvar = kvar_ut == MARKSLAG_BYGGNAD
    borta_narmaste = np.zeros(slag.shape, dtype=bool)
    for p, bort_a in borttagna:
        _, b_ut = _brann_in_byggnader_pa_geo(np.zeros_like(terrang), geo, [p])
        m = (b_ut == MARKSLAG_BYGGNAD) & (~kvar)
        raw_kod = None if bort_a is None else bort_a.egenskaper.get("markslag")
        try:
            kod = _rivning_markslag(raw_kod, bort_a)
        except ScenarioFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=400) from exc
        if kod is not None:
            fyll_slag[m] = np.uint8(kod)
        else:
            borta_narmaste |= m
    if np.any(borta_narmaste):
        kalla_ok = (
            (~borta_narmaste) & (~kvar) & (fyll_slag != MARKSLAG_BYGGNAD) & np.isfinite(terrang)
        )
        if np.any(kalla_ok):
            idx: Any = ndimage.distance_transform_edt(
                ~kalla_ok, return_distances=False, return_indices=True
            )
            fyll_slag[borta_narmaste] = fyll_slag[idx[0][borta_narmaste], idx[1][borta_narmaste]]
        else:
            fyll_slag[borta_narmaste] = np.uint8(HARDGJORT)
    return fyll_slag


def _materialisera_efter_vatten(
    app: FlodenApiApp,
    omrade: _K1Markmodell | LaddatOmrade,
    omrade_id: str,
    forslag: VattenForslagBegaran,
) -> tuple[
    SankGraf,
    NDArray[np.float32],
    tuple[Any, ...],
    tuple[EntrePunkt, ...],
]:
    """Materialiserar `efter_graf` i minnet för K1 v2 och K1 v1."""
    from webb.api_gemensamt import _brann_in_byggnader_pa_geo

    andringar = ladda_forslag_andringar(
        app, omrade_id, forslag.scenario, forslag.ritlager, forslag.andringar
    )
    mappar, ar_v2 = _k1_mappar_och_version(omrade)
    k1_ver = 2 if ar_v2 else 1
    try:
        k3_andringar, geom_andringar = dela_andringar(
            andringar, k1_version=k1_ver, scenario_id=forslag.scenario or "utkast"
        )
    except ScenarioFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    bas_sha = omrade.bas_recept_sha256 if isinstance(omrade, LaddatOmrade) else "projekt-bas"
    lapp_k3 = _kombinera_projektlapp(
        k3_andringar, forslag.lapp, bas_sha, forslag.scenario or "utkast"
    )
    sektioner = app.hamta_sektioner()

    if ar_v2:
        terrang_0, reg, tak_meta = _ladda_bar_terrang_och_byggnader(mappar, omrade)
        terrang1 = terrang_0.copy()
        osak1 = np.array(omrade.osakerhet_z, dtype=np.float32, copy=True)
        slag1 = np.array(omrade.markslag, dtype=np.uint8, copy=True)
        bryt1 = tuple(omrade.brytlinjer)
        opp1 = tuple(omrade.oppningar)
        lapp_andrad = np.zeros(omrade.mark_z.shape, dtype=bool)
        if lapp_k3 is not None and (
            lapp_k3.hojdytor
            or lapp_k3.gator
            or lapp_k3.magasin
            or lapp_k3.markslag_andringar
            or lapp_k3.har_vektorandringar
        ):
            lapp_utan_bygg = replace(lapp_k3, byggnader=(), operationer=())
            try:
                res = tillampa_lapp(
                    terrang_0,
                    omrade.osakerhet_z,
                    omrade.markslag,
                    omrade.geo,
                    lapp_utan_bygg,
                    bas_recept_sha256=bas_sha,
                    bas_brytlinjer=omrade.brytlinjer,
                    bas_oppningar=omrade.oppningar,
                    sektioner=sektioner if sektioner else None,
                )
            except LappFel as exc:
                raise FlodenWebbFel(f"Ogiltig lapp: {exc}", status_kod=400) from exc
            terrang1 = np.asarray(res.mark_z, dtype=np.float32)
            osak1 = np.asarray(res.osakerhet_z, dtype=np.float32)
            slag1 = np.asarray(res.markslag, dtype=np.uint8)
            bryt1 = tuple(res.alla_brytlinjer)
            opp1 = tuple(res.oppningar)
            lapp_andrad = np.asarray(res.andrad_mask, dtype=bool)

        borttagna, _, bygg_entreer = _tillampa_geometri_pa_register(
            geom_andringar, lapp_k3, terrang1, omrade.geo, reg
        )
        fyll_slag = _fyll_rivna_byggceller(
            slag1, terrang1, omrade.geo, borttagna, list(reg.values())
        )
        # Rensa ev. gamla byggnadsceller från borttagna; bränn sedan in kvarvarande + nya
        mark_med_bygg, slag_bygg_ut = _brann_in_byggnader_pa_geo(
            terrang1, omrade.geo, list(reg.values())
        )
        # Bevara NaN utanför giltig terräng
        mark_med_bygg = np.where(np.isfinite(terrang1), mark_med_bygg, terrang1)
        slag_efter = np.where(
            slag_bygg_ut == MARKSLAG_BYGGNAD,
            np.uint8(MARKSLAG_BYGGNAD),
            fyll_slag,
        )
        z_diff = ~(
            (mark_med_bygg == omrade.mark_z) | (np.isnan(mark_med_bygg) & np.isnan(omrade.mark_z))
        )
        osak_diff = ~(
            (osak1 == omrade.osakerhet_z) | (np.isnan(osak1) & np.isnan(omrade.osakerhet_z))
        )
        andrad_mask = np.asarray(
            lapp_andrad | z_diff | (slag_efter != omrade.markslag) | osak_diff, dtype=np.bool_
        )
        try:
            lok_res = uppdatera_sankgraf_lokalt(
                omrade.bas_graf,
                mark_med_bygg,
                osak1,
                slag_efter,
                andrad_mask,
                brytlinjer=bryt1,
                oppningar=opp1,
            )
            efter_graf = lok_res.ny_graf
            tak_poly = [
                TakPolygon(
                    byggnad_id=p.byggnad_id,
                    polygon=p.polygon,
                    hal=p.hal,
                    takform=p.takform
                    if p.takform is not None
                    else (tak_meta[p.byggnad_id].takform if p.byggnad_id in tak_meta else None),
                    takfall_azimut_grader=(
                        tak_meta[p.byggnad_id].takfall_azimut_grader
                        if p.byggnad_id in tak_meta
                        else None
                    ),
                )
                for p in sorted(reg.values(), key=lambda x: x.byggnad_id)
            ]
            opp_mask = (
                np.asarray(
                    (slag_efter == MARKSLAG_BYGGNAD) & (efter_graf.markslag != MARKSLAG_BYGGNAD),
                    dtype=np.bool_,
                )
                if opp1
                else None
            )
            tak = bygg_takvatten(
                efter_graf.mark_z,
                efter_graf.markslag,
                efter_graf.geo,
                byggnader=tak_poly,
                oppning_mask=opp_mask,
            )
            efter_graf = med_takvatten(efter_graf, tak)
        except (LappFel, SankGrafFel, TakvattenFel) as exc:
            raise FlodenWebbFel(f"Kunde inte uppdatera sänkgrafen: {exc}", status_kod=400) from exc
        return efter_graf, osak1, bryt1, tuple(bygg_entreer)

    # K1 v1
    if lapp_k3 is None:
        return omrade.bas_graf, omrade.osakerhet_z, tuple(omrade.brytlinjer), ()
    try:
        res = tillampa_lapp(
            omrade.mark_z,
            omrade.osakerhet_z,
            omrade.markslag,
            omrade.geo,
            lapp_k3,
            bas_recept_sha256=bas_sha,
            bas_brytlinjer=omrade.brytlinjer,
            bas_oppningar=omrade.oppningar,
            sektioner=sektioner if sektioner else None,
        )
        lok_res = uppdatera_sankgraf_lokalt(
            omrade.bas_graf,
            res.mark_z,
            res.osakerhet_z,
            res.markslag,
            res.andrad_mask,
            brytlinjer=res.alla_brytlinjer,
            oppningar=res.oppningar,
        )
        efter_graf = med_takvatten_graf(lok_res.ny_graf)
    except (LappFel, SankGrafFel, TakvattenFel) as exc:
        raise FlodenWebbFel(f"Kunde inte tillämpa förslag på K1 v1: {exc}", status_kod=400) from exc
    reg_entreer = tuple(
        EntrePunkt(
            entre_id=re.byggnad_id,
            e_m=float(re.entre_punkt[0]),
            n_m=float(re.entre_punkt[1]),
            gransdjup_m=float(re.gransdjup_m),
        )
        for re in res.registrerade_entreer
    )
    return efter_graf, res.osakerhet_z, tuple(res.alla_brytlinjer), reg_entreer


def _sammanfatta_vatten_intervall(iv: IntervallResultat) -> dict[str, Any]:
    antal_monoton = sum(1 for n in iv.noder.values() if n.monoton_garanterad)
    antal_bif = sum(1 for n in iv.noder.values() if n.bifurkationspaverkad)
    storsta_min = max((n.min_maxdjup_m for n in iv.noder.values()), default=0.0)
    storsta_max = max((n.max_maxdjup_m for n in iv.noder.values()), default=0.0)
    return {
        "antal_korningar": int(iv.antal_korningar),
        "antal_bifurkationsgrenar": int(iv.antal_bifurkationsgrenar),
        "max_volymfel_rel": float(iv.max_volymfel_rel),
        "sammanfattning": {
            "antal_noder": len(iv.noder),
            "antal_monoton_garanterad": antal_monoton,
            "antal_bifurkationspaverkade": antal_bif,
            "storsta_min_djup_m": float(storsta_min),
            "storsta_max_djup_m": float(storsta_max),
        },
    }


def kor_vatten_intervall_med_forslag(
    app: FlodenApiApp,
    omrade: _K1Markmodell | LaddatOmrade,
    omrade_id: str,
    regn_tid_s: tuple[float, ...],
    regn_intens: tuple[float, ...],
    *,
    klimat_iv: tuple[float, float],
    forlust_iv: tuple[float, float],
    avtapp_iv: tuple[float, float],
    k_sigma: float,
    referensregn_mm: float,
    forslag: VattenForslagBegaran,
    kor_fn: Callable[..., IntervallResultat],
) -> dict[str, Any]:
    """Kör vattenintervall på `före` och `efter` med omräknade bifurkationer och Minkowski."""
    punkter_fore = detektera_bifurkationer(
        omrade.bas_graf,
        osakerhet_m=omrade.osakerhet_z,
        k_sigma=k_sigma,
        referensregn_mm=referensregn_mm,
        brytlinjer=omrade.brytlinjer,
    )

    if forslag.har_andring:
        efter_graf, efter_osak_z, efter_bryt, bygg_entreer = _materialisera_efter_vatten(
            app, omrade, omrade_id, forslag
        )
        # Fälla 1: räkna alltid om bifurkationer på `efter_graf`!
        punkter_efter = detektera_bifurkationer(
            efter_graf,
            osakerhet_m=efter_osak_z,
            k_sigma=k_sigma,
            referensregn_mm=referensregn_mm,
            brytlinjer=efter_bryt,
        )
    else:
        efter_graf = omrade.bas_graf
        punkter_efter = punkter_fore
        bygg_entreer = ()

    # Slå ihop unika entréer på fasta koordinater (Fälla 2: aldrig råa nod_id)
    entre_map: dict[str, EntrePunkt] = {}
    for ep in (*bygg_entreer, *forslag.entreer):
        if ep.entre_id in entre_map:
            raise FlodenWebbFel(
                f"Dubbelt entre_id '{ep.entre_id}' i förslaget.", status_kod=400
            )
        entre_map[ep.entre_id] = ep
    alla_entreer = tuple(entre_map[k] for k in sorted(entre_map))

    try:
        iv_fore = kor_fn(
            omrade.bas_graf,
            regn_tid_s,
            regn_intens,
            klimatfaktor_intervall=klimat_iv,
            initial_forlust_mm_intervall=forlust_iv,
            avtappning_mm_h_intervall=avtapp_iv,
            bifurkationer=punkter_fore,
            entreer=alla_entreer or None,
        )
        if forslag.har_andring:
            iv_efter = kor_fn(
                efter_graf,
                regn_tid_s,
                regn_intens,
                klimatfaktor_intervall=klimat_iv,
                initial_forlust_mm_intervall=forlust_iv,
                avtappning_mm_h_intervall=avtapp_iv,
                bifurkationer=punkter_efter,
                entreer=alla_entreer or None,
            )
        else:
            iv_efter = iv_fore
    except DynamikFel as exc:
        raise FlodenWebbFel(f"Intervallanalysfel: {exc}", status_kod=400) from exc

    noder_ut = [
        {
            "nod_id": int(n.nod_id),
            "min_maxdjup_m": float(n.min_maxdjup_m),
            "max_maxdjup_m": float(n.max_maxdjup_m),
            "monoton_garanterad": bool(n.monoton_garanterad),
            "bifurkationspaverkad": bool(n.bifurkationspaverkad),
            "paverkande_bifurkationer": [int(b) for b in n.paverkande_bifurkationer],
        }
        for n in sorted(iv_efter.noder.values(), key=lambda x: x.max_maxdjup_m, reverse=True)
    ]
    fore_sum = _sammanfatta_vatten_intervall(iv_fore)
    efter_sum = _sammanfatta_vatten_intervall(iv_efter)
    f_min = float(fore_sum["sammanfattning"]["storsta_min_djup_m"])
    f_max = float(fore_sum["sammanfattning"]["storsta_max_djup_m"])
    e_min = float(efter_sum["sammanfattning"]["storsta_min_djup_m"])
    e_max = float(efter_sum["sammanfattning"]["storsta_max_djup_m"])

    svar: dict[str, Any] = {
        "format": "floden-vatten-intervall/v1",
        "omrade_id": omrade_id,
        "scenario": forslag.scenario,
        "lage": "efter" if forslag.har_andring else "fore",
        "klimatfaktor_intervall": list(iv_efter.klimatfaktor_intervall),
        "initial_forlust_mm_intervall": list(iv_efter.initial_forlust_mm_intervall),
        "avtappning_mm_h_intervall": list(iv_efter.avtappning_mm_h_intervall),
        "antal_korningar": int(iv_efter.antal_korningar),
        "antal_bifurkationsgrenar": int(iv_efter.antal_bifurkationsgrenar),
        "max_volymfel_rel": float(iv_efter.max_volymfel_rel),
        "kortid_s": float(iv_efter.kortid_s),
        "sammanfattning": efter_sum["sammanfattning"],
        "noder": noder_ut[:50],
        "fore": fore_sum,
        "efter": efter_sum,
        "yttre_minkowski_skillnad": {
            "ar_yttre_minkowski_grans": True,
            "garanterad_snave_monoton": False,
            "forklaring": (
                "Skillnaden efter − före är inte garanterat monoton i parametrarna; "
                "gränserna är yttre Minkowski-gräns [efter_min − före_max, efter_max − före_min]."
            ),
            "storsta_djup_diff_min_m": e_min - f_max,
            "storsta_djup_diff_max_m": e_max - f_min,
        },
    }
    if alla_entreer:
        fore_by_id = {ep_f.entre_id: ep_f for ep_f in iv_fore.entreer}
        entreer_ut: list[dict[str, Any]] = []
        for ep_efter in iv_efter.entreer:
            f_ep = fore_by_id.get(ep_efter.entre_id)
            f_lo = float(f_ep.min_maxdjup_m) if f_ep is not None else 0.0
            f_hi = float(f_ep.max_maxdjup_m) if f_ep is not None else 0.0
            entreer_ut.append(
                {
                    "entre_id": ep_efter.entre_id,
                    "e_m": float(ep_efter.e_m),
                    "n_m": float(ep_efter.n_m),
                    "gransdjup_m": float(ep_efter.gransdjup_m),
                    "min_maxdjup_m": float(ep_efter.min_maxdjup_m),
                    "max_maxdjup_m": float(ep_efter.max_maxdjup_m),
                    "overstiger_grans_garanterat": bool(ep_efter.overstiger_grans_garanterat),
                    "kan_overstiga_grans": bool(ep_efter.kan_overstiga_grans),
                    "monoton_garanterad": bool(ep_efter.monoton_garanterad),
                    "fore": {
                        "min_maxdjup_m": f_lo,
                        "max_maxdjup_m": f_hi,
                        "overstiger_grans_garanterat": (
                            bool(f_ep.overstiger_grans_garanterat) if f_ep else False
                        ),
                        "kan_overstiga_grans": bool(f_ep.kan_overstiga_grans) if f_ep else False,
                        "monoton_garanterad": bool(f_ep.monoton_garanterad) if f_ep else True,
                    },
                    "yttre_minkowski_skillnad": {
                        "ar_yttre_minkowski_grans": True,
                        "garanterad_snave_monoton": False,
                        "diff_min_m": float(ep_efter.min_maxdjup_m) - f_hi,
                        "diff_max_m": float(ep_efter.max_maxdjup_m) - f_lo,
                    },
                }
            )
        svar["entreer"] = entreer_ut
    return svar


def _materialisera_efter_svf(
    app: FlodenApiApp,
    omrade: _K1Markmodell | LaddatOmrade,
    omrade_id: str,
    forslag: SvfForslagBegaran,
    mark_ren_fore_m: NDArray[np.float64],
) -> tuple[
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.bool_],
    NDArray[np.bool_],
]:
    """Materialiserar `(mark_ren_efter, bygg_hojd_efter, bygg_mask_efter, ny_bygg_mask)`."""
    from webb.api_gemensamt import _brann_in_byggnader_pa_geo

    andringar = ladda_forslag_andringar(
        app, omrade_id, forslag.scenario, forslag.ritlager, forslag.andringar
    )
    mappar, ar_v2 = _k1_mappar_och_version(omrade)
    k1_ver = 2 if ar_v2 else 1
    try:
        k3_andringar, geom_andringar = dela_andringar(
            andringar, k1_version=k1_ver, scenario_id=forslag.scenario or "utkast"
        )
    except ScenarioFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    bas_sha = omrade.bas_recept_sha256 if isinstance(omrade, LaddatOmrade) else "projekt-bas"
    lapp_k3 = _kombinera_projektlapp(k3_andringar, None, bas_sha, forslag.scenario or "utkast")
    sektioner = app.hamta_sektioner()

    if ar_v2:
        terrang_0, reg, _ = _ladda_bar_terrang_och_byggnader(mappar, omrade)
        terrang1 = np.array(mark_ren_fore_m, dtype=np.float32, copy=True)
        if terrang1.shape != terrang_0.shape:
            terrang1 = terrang_0.copy()
        if lapp_k3 is not None and (
            lapp_k3.hojdytor
            or lapp_k3.gator
            or lapp_k3.magasin
            or lapp_k3.markslag_andringar
            or lapp_k3.har_vektorandringar
        ):
            lapp_utan_bygg = replace(lapp_k3, byggnader=(), operationer=())
            try:
                res = tillampa_lapp(
                    terrang1,
                    omrade.osakerhet_z,
                    omrade.markslag,
                    omrade.geo,
                    lapp_utan_bygg,
                    bas_recept_sha256=bas_sha,
                    bas_brytlinjer=omrade.brytlinjer,
                    bas_oppningar=omrade.oppningar,
                    sektioner=sektioner if sektioner else None,
                )
            except LappFel as exc:
                raise FlodenWebbFel(f"Ogiltig lapp: {exc}", status_kod=400) from exc
            terrang1 = np.where(
                np.isfinite(mark_ren_fore_m) | np.asarray(res.andrad_mask, dtype=bool),
                np.asarray(res.mark_z, dtype=np.float32),
                np.float32(np.nan),
            )

        _, nya_bygg_ids, _ = _tillampa_geometri_pa_register(
            geom_andringar, lapp_k3, terrang1, omrade.geo, reg
        )
        mark_ren_efter_m = np.asarray(terrang1, dtype=np.float64)
        giltig_terr = np.isfinite(mark_ren_efter_m)
        dsm_f32, dsm_slag = _brann_in_byggnader_pa_geo(
            np.where(giltig_terr, terrang1, np.float32(0.0)),
            omrade.geo,
            list(reg.values()),
        )
        bygg_mask_efter = (np.asarray(dsm_slag, dtype=np.uint8) == MARKSLAG_BYGGNAD) & giltig_terr
        diff_m = np.asarray(dsm_f32, dtype=np.float64) - np.where(
            giltig_terr, mark_ren_efter_m, 0.0
        )
        bygg_hojd_efter_m = np.where(bygg_mask_efter, np.maximum(diff_m, 0.0), 0.0)

        nya_poster = [reg[bid] for bid in sorted(nya_bygg_ids) if bid in reg]
        if nya_poster:
            _, ny_slag = _brann_in_byggnader_pa_geo(np.zeros_like(terrang1), omrade.geo, nya_poster)
            ny_bygg_mask = (np.asarray(ny_slag, dtype=np.uint8) == MARKSLAG_BYGGNAD) & giltig_terr
        else:
            ny_bygg_mask = np.zeros(mark_ren_efter_m.shape, dtype=np.bool_)
        return mark_ren_efter_m, bygg_hojd_efter_m, bygg_mask_efter, ny_bygg_mask

    # K1 v1 fallback (enbart K3-ändringar)
    if lapp_k3 is None:
        mark_ren_fore_m_copy = mark_ren_fore_m.copy()
        zero_b = np.zeros_like(mark_ren_fore_m_copy)
        return (
            mark_ren_fore_m_copy,
            zero_b,
            np.zeros(mark_ren_fore_m.shape, dtype=np.bool_),
            np.zeros(mark_ren_fore_m.shape, dtype=np.bool_),
        )

    try:
        res = tillampa_lapp(
            omrade.mark_z,
            omrade.osakerhet_z,
            omrade.markslag,
            omrade.geo,
            lapp_k3,
            bas_recept_sha256=bas_sha,
            bas_brytlinjer=omrade.brytlinjer,
            bas_oppningar=omrade.oppningar,
            sektioner=sektioner if sektioner else None,
        )
    except LappFel as exc:
        raise FlodenWebbFel(f"Ogiltig lapp för SVF: {exc}", status_kod=400) from exc

    res_z = np.asarray(res.mark_z, dtype=np.float64)
    giltig = np.isfinite(res_z)
    bygg_mask_efter = (np.asarray(res.markslag, dtype=np.uint8) == MARKSLAG_BYGGNAD) & giltig
    # Beräkna lokal markhöjd under byggnader utan byggnadsklassen
    if np.any(bygg_mask_efter) and np.any(~bygg_mask_efter & giltig):
        from scipy import ndimage

        oppen_ok = (~bygg_mask_efter) & giltig
        idx_nn: Any = ndimage.distance_transform_edt(
            ~oppen_ok, return_distances=False, return_indices=True
        )
        mark_ren_efter_m = res_z.copy()
        mark_ren_efter_m[bygg_mask_efter] = res_z[
            idx_nn[0][bygg_mask_efter], idx_nn[1][bygg_mask_efter]
        ]
        bygg_hojd_efter_m = np.where(
            bygg_mask_efter, np.maximum(res_z - mark_ren_efter_m, 0.0), 0.0
        )
    else:
        mark_ren_efter_m = res_z
        bygg_hojd_efter_m = np.zeros_like(res_z)
    ny_bygg_mask = bygg_mask_efter & np.asarray(res.andrad_mask, dtype=np.bool_)
    return mark_ren_efter_m, bygg_hojd_efter_m, bygg_mask_efter, ny_bygg_mask


def kor_svf_intervall_med_forslag(
    app: FlodenApiApp,
    omrade: _K1Markmodell | LaddatOmrade,
    omrade_id: str,
    *,
    osakerhet_m: float,
    antal_riktningar: int,
    svf_troskel: float | None,
    forslag: SvfForslagBegaran,
) -> dict[str, Any]:
    """Kör SVF-intervall på `före` och `efter` med gemensam öppen markmask och Minkowski-gräns."""
    mark_ren_fore_m, bygg_hojd_fore_m, bygg_mask_fore = _extrakt_svf_terrang_och_byggnader(omrade)
    mark_ren_efter_m, bygg_hojd_efter_m, bygg_mask_efter, ny_bygg_mask = _materialisera_efter_svf(
        app, omrade, omrade_id, forslag, mark_ren_fore_m
    )

    nan_fore = ~np.isfinite(mark_ren_fore_m)
    nan_efter = ~np.isfinite(mark_ren_efter_m)
    saknar_hojd_celler = int(np.count_nonzero(nan_efter))
    totalt_celler = int(mark_ren_efter_m.size)
    saknar_hojd_andel_pct = round(100.0 * saknar_hojd_celler / max(1, totalt_celler), 2)

    cell_m = float(omrade.geo.pixelstorlek_x)
    osakerhet_2d = np.where(
        ny_bygg_mask, float(forslag.osakerhet_ny_byggnad_m), float(osakerhet_m)
    ).astype(np.float64)

    try:
        svf_iv_fore = kor_monoton_svf_intervall(
            mark_ren_fore_m,
            bygg_hojd_fore_m,
            osakerhet_m,
            cell_m=cell_m,
            x_min_m=float(omrade.geo.x_min),
            y_max_m=float(omrade.geo.y_max),
            antal_riktningar=antal_riktningar,
            svf_troskel=svf_troskel,
        )
        svf_iv_efter = kor_monoton_svf_intervall(
            mark_ren_efter_m,
            bygg_hojd_efter_m,
            osakerhet_2d,
            cell_m=cell_m,
            x_min_m=float(omrade.geo.x_min),
            y_max_m=float(omrade.geo.y_max),
            antal_riktningar=antal_riktningar,
            svf_troskel=svf_troskel,
        )
        mitt_rad = (mark_ren_efter_m + bygg_hojd_efter_m)[mark_ren_efter_m.shape[0] // 2, :]
        horisont_ost = horisont_1d_konvext_holje(
            mitt_rad, cell_m, riktning=1, tillat_nan=saknar_hojd_celler > 0
        )
    except HorisontFel as exc:
        raise FlodenWebbFel(f"Dagsljusintervallfel: {exc}", status_kod=400) from exc

    fore_oppen = (
        (~bygg_mask_fore)
        & (~nan_fore)
        & np.isfinite(svf_iv_fore.svf_min)
        & np.isfinite(svf_iv_fore.svf_max)
    )
    efter_oppen = (
        (~bygg_mask_efter)
        & (~nan_efter)
        & np.isfinite(svf_iv_efter.svf_min)
        & np.isfinite(svf_iv_efter.svf_max)
    )
    fore_min_medel = float(np.mean(svf_iv_fore.svf_min[fore_oppen])) if np.any(fore_oppen) else 0.0
    fore_max_medel = float(np.mean(svf_iv_fore.svf_max[fore_oppen])) if np.any(fore_oppen) else 0.0
    efter_min_medel = (
        float(np.mean(svf_iv_efter.svf_min[efter_oppen])) if np.any(efter_oppen) else 0.0
    )
    efter_max_medel = (
        float(np.mean(svf_iv_efter.svf_max[efter_oppen])) if np.any(efter_oppen) else 0.0
    )

    # Fälla 4: gemensamt öppen ändlig markmask för före/efter-jämförelse
    nan_gem = nan_fore | nan_efter
    gemensam_oppen_mark = fore_oppen & efter_oppen
    antal_nya_byggceller = int(np.count_nonzero((~bygg_mask_fore) & bygg_mask_efter & (~nan_gem)))
    antal_rivna_byggceller = int(np.count_nonzero(bygg_mask_fore & (~bygg_mask_efter) & (~nan_gem)))
    if np.any(gemensam_oppen_mark):
        gem_fore_min = float(np.mean(svf_iv_fore.svf_min[gemensam_oppen_mark]))
        gem_fore_max = float(np.mean(svf_iv_fore.svf_max[gemensam_oppen_mark]))
        gem_efter_min = float(np.mean(svf_iv_efter.svf_min[gemensam_oppen_mark]))
        gem_efter_max = float(np.mean(svf_iv_efter.svf_max[gemensam_oppen_mark]))
        cell_diff_min_min = float(
            np.min(
                svf_iv_efter.svf_min[gemensam_oppen_mark] - svf_iv_fore.svf_max[gemensam_oppen_mark]
            )
        )
        cell_diff_max_max = float(
            np.max(
                svf_iv_efter.svf_max[gemensam_oppen_mark] - svf_iv_fore.svf_min[gemensam_oppen_mark]
            )
        )
    else:
        gem_fore_min = gem_fore_max = gem_efter_min = gem_efter_max = 0.0
        cell_diff_min_min = cell_diff_max_max = 0.0

    andliga_hor = horisont_ost[np.isfinite(horisont_ost)]
    svar: dict[str, Any] = {
        "format": "floden-dagsljus-svf-intervall/v1",
        "omrade_id": omrade_id,
        "scenario": forslag.scenario,
        "lage": "efter",
        "osakerhet_byggnad_m": float(osakerhet_m),
        "osakerhet_ny_byggnad_m": float(forslag.osakerhet_ny_byggnad_m),
        "antal_riktningar": int(antal_riktningar),
        "svf_min_medel": efter_min_medel,
        "svf_max_medel": efter_max_medel,
        "bredd_max": float(svf_iv_efter.bredd_max),
        "antal_osakra_celler": int(svf_iv_efter.antal_osakra_celler),
        "mittlinje_max_horisont_rad": float(np.max(andliga_hor)) if andliga_hor.size > 0 else 0.0,
        "fore": {
            "svf_min_medel": fore_min_medel,
            "svf_max_medel": fore_max_medel,
            "bredd_max": float(svf_iv_fore.bredd_max),
            "antal_osakra_celler": int(svf_iv_fore.antal_osakra_celler),
        },
        "efter": {
            "svf_min_medel": efter_min_medel,
            "svf_max_medel": efter_max_medel,
            "bredd_max": float(svf_iv_efter.bredd_max),
            "antal_osakra_celler": int(svf_iv_efter.antal_osakra_celler),
        },
        "gemensam_oppen_mark": {
            "antal_celler": int(np.count_nonzero(gemensam_oppen_mark)),
            "antal_nya_byggceller": antal_nya_byggceller,
            "antal_rivna_byggceller": antal_rivna_byggceller,
            "fore_svf_min_medel": gem_fore_min,
            "fore_svf_max_medel": gem_fore_max,
            "efter_svf_min_medel": gem_efter_min,
            "efter_svf_max_medel": gem_efter_max,
        },
        "yttre_minkowski_skillnad": {
            "ar_yttre_minkowski_grans": True,
            "garanterad_snave_monoton": False,
            "mask": "gemensam_oppen_mark",
            "forklaring": (
                "Skillnaden efter − före är beräknad på gemensamt öppen, ändlig mark och "
                "redovisas som yttre Minkowski-gräns [efter_min − före_max, efter_max − före_min]."
            ),
            "svf_medel_diff_min": gem_efter_min - gem_fore_max,
            "svf_medel_diff_max": gem_efter_max - gem_fore_min,
            "cell_diff_min_min": cell_diff_min_min,
            "cell_diff_max_max": cell_diff_max_max,
        },
    }
    if saknar_hojd_celler > 0:
        svar["varningar"] = [
            f"{saknar_hojd_celler} celler ({saknar_hojd_andel_pct:.1f} %) saknar höjddata (NaN); "
            "inga höjder har extrapolerats eller gissats, och saknade celler lämnas som NaN "
            "och utesluts ur SVF-statistiken."
        ]
        svar["osaker_data"] = {
            "saknar_hojd_celler": saknar_hojd_celler,
            "totalt_celler": totalt_celler,
            "saknar_hojd_andel_pct": saknar_hojd_andel_pct,
        }
    return svar
