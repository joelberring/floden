"""Domänanalys-endpoints för Flodens webb-API.

Innehåller bifurkation, intervall, ekologi, buller, luft, GYF, UTCI, tröskel och CAD.
"""

from __future__ import annotations

import functools
import heapq
import json
import math
import os
import sys
from collections.abc import (
    Callable,
    Mapping,
    Sequence,
)
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from numpy.typing import NDArray

from buller.optimering import (
    STANDARD_RIKTVARDE_DB,
    BullerOptimeringFel,
    detektera_akustiska_bifurkationer,
    valj_bullerskarmar_k,
)
from dagsljus.horisont import HorisontFel
from dagsljus.intervall import (
    horisont_1d_konvext_holje,
    kor_monoton_svf_intervall,
)
from dynamik.intervall import kor_monoton_intervallanalys
from dynamik.nodmodell import DynamikFel
from gemensamt.hash import sha256_fil
from luft.kanslighet import kor_monoton_mkn_intervall
from luft.typer import LuftFel
from sankgraf.bifurkation import (
    STANDARD_K_SIGMA,
    STANDARD_REFERENSREGN_MM,
    detektera_bifurkationer,
)
from sankgraf.fyllning import statisk_fyllning
from tvad.felindikator import berakna_2d_felindikator
from webb.api_gemensamt import (
    LaddatOmrade,
    _binart_svar,
    _extrakt_svf_terrang_och_byggnader,
    _K1Markmodell,
    _till_andlig_vektor,
    _till_andligt_tal,
    _tolka_heltal,
    _tolka_tal,
)
from webb.fel import FlodenWebbFel
from webb.fragor import skriv_atomiskt_text
from webb.intervall_forslag import (
    kor_svf_intervall_med_forslag,
    kor_vatten_intervall_med_forslag,
    tolka_svf_intervall_forslag,
    tolka_vatten_intervall_forslag,
)
from webb.projekt import PROJEKT_ID as PROJEKT_ID_DEMO
from webb.resultatlager import (
    VATTEN_MASK_LAGEN,
    VATTEN_MIN_DJUP_STANDARD_M,
    VATTEN_TROSKEL_MAX_M,
    VATTEN_TROSKEL_MIN_M,
)

if TYPE_CHECKING:
    from webb.api import FlodenApiApp
    from webb.projektkalla import Projektkalla



def _med_tung_plats(vad: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Analysen räknas i anropets tråd men tar en av serverns platser för tunga beräkningar
    när indata är validerade (`FragaTjanst.plats_efter_validering`, åtgärdsplan 2.1): den köar
    med körningarna, syns i `/api/halsa` och ger 503 med `Retry-After` om ingen plats blir
    ledig i tid."""

    def dekor(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def med_plats(app: FlodenApiApp, *args: Any, **kwargs: Any) -> Any:
            # Platsen tas först när analysen har validerat indata och börjar läsa underlaget
            # (`fore_tung_berakning`): ett ogiltigt anrop får sitt fel utan att vänta.
            with app.fragor.plats_efter_validering(vad):
                return fn(app, *args, **kwargs)

        return med_plats

    return dekor


def kor_bifurkation_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/bifurkationer`: bifurkationspunkter + 2D-felindikator."""
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")
    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

    k_sigma = _tolka_tal(payload, "k_sigma", STANDARD_K_SIGMA)
    referensregn_mm = _tolka_tal(payload, "referensregn_mm", STANDARD_REFERENSREGN_MM)
    # Ett projekt (t.ex. demokvarteret) läses ur sin egen markmodell; övriga id är testsviten.
    if app.projekt.ar_projekt(omrade_id):
        omrade: _K1Markmodell | LaddatOmrade = app.ladda_projektmodell(omrade_id)
    else:
        omrade = app.ladda_omrade(omrade_id)

    punkter = detektera_bifurkationer(
        omrade.bas_graf,
        osakerhet_m=omrade.osakerhet_z,
        k_sigma=k_sigma,
        referensregn_mm=referensregn_mm,
    )
    stat = statisk_fyllning(omrade.bas_graf, regn_m=referensregn_mm / 1000.0)
    ind = berakna_2d_felindikator(
        omrade.mark_z,
        omrade.markslag,
        omrade.geo,
        omrade.bas_graf,
        stat,
        topp_regn_mm_h=referensregn_mm,
    )
    return {
        "format": "floden-bifurkation-felindikator/v1",
        "omrade_id": omrade_id,
        "k_sigma": k_sigma,
        "referensregn_mm": referensregn_mm,
        "antal_instabila": len(punkter),
        "punkter": [p.till_dict() for p in punkter],
        "felindikator": {
            "andel_2d_yta": ind.andel_2d_yta,
            "antal_2d_celler": ind.antal_2d_celler,
            "antal_aktiva_celler": ind.antal_aktiva_celler,
            "antal_noder_2d": ind.antal_noder_2d,
            "antal_noder_totalt": ind.antal_noder_totalt,
        },
    }


def _tolka_intervall(
    app: FlodenApiApp,
    payload: Mapping[str, Any],
    namn: str,
    standard: tuple[float, float],
) -> tuple[float, float]:
    """Tolkar ett `[lo, hi]`-intervall ur JSON-kroppen (ändliga tal, 0 <= lo <= hi)."""
    if namn not in payload or payload[namn] is None:
        return standard
    ra = payload[namn]
    if not isinstance(ra, list | tuple) or len(ra) != 2:
        raise FlodenWebbFel(f"Fältet '{namn}' ska vara en lista med två tal [min, max].")
    lo = _till_andligt_tal(ra[0], f"{namn}[0]")
    hi = _till_andligt_tal(ra[1], f"{namn}[1]")
    if lo < 0.0 or hi < lo:
        raise FlodenWebbFel(f"Fältet '{namn}' måste uppfylla 0 <= min <= max.")
    return (lo, hi)


def _ladda_analys_omrade(app: FlodenApiApp, omrade_id: str) -> _K1Markmodell | LaddatOmrade:
    from webb.fragor import fore_tung_berakning

    fore_tung_berakning()  # indata är validerade; platsen tas före inläsningen (2.1)
    if app.projekt.ar_projekt(omrade_id):
        return app.ladda_projektmodell(omrade_id)
    return app.ladda_omrade(omrade_id)


@_med_tung_plats("intervallanalysen")
def kor_intervall_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/intervall`: monoton vattenintervallanalys med grenunion."""
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")
    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

    klimat_iv = app._tolka_intervall(payload, "klimatfaktor_intervall", (1.0, 1.25))
    forlust_iv = app._tolka_intervall(payload, "initial_forlust_mm_intervall", (0.0, 2.0))
    avtapp_iv = app._tolka_intervall(payload, "avtappning_mm_h_intervall", (0.0, 0.0))
    k_sigma = _tolka_tal(payload, "k_sigma", STANDARD_K_SIGMA)
    referensregn_mm = _tolka_tal(payload, "referensregn_mm", STANDARD_REFERENSREGN_MM)
    if referensregn_mm <= 0.0:
        raise FlodenWebbFel("Fältet 'referensregn_mm' måste vara > 0.")
    forslag = tolka_vatten_intervall_forslag(payload)

    omrade = app._ladda_analys_omrade(omrade_id)
    if isinstance(omrade, LaddatOmrade):
        regn_tid_s = omrade.regn_tid_s
        regn_intens = omrade.regn_intensitet_mm_h
    else:
        regn_tid_s = (0.0, 3600.0)
        regn_intens = (referensregn_mm, referensregn_mm)

    api_mod = sys.modules.get("webb.api")
    kor_fn: Callable[..., Any] = getattr(
        api_mod, "kor_monoton_intervallanalys", kor_monoton_intervallanalys
    )
    if forslag is not None:
        return kor_vatten_intervall_med_forslag(
            app,
            omrade,
            omrade_id,
            regn_tid_s,
            regn_intens,
            klimat_iv=klimat_iv,
            forlust_iv=forlust_iv,
            avtapp_iv=avtapp_iv,
            k_sigma=k_sigma,
            referensregn_mm=referensregn_mm,
            forslag=forslag,
            kor_fn=kor_fn,
        )

    punkter = detektera_bifurkationer(
        omrade.bas_graf,
        osakerhet_m=omrade.osakerhet_z,
        k_sigma=k_sigma,
        referensregn_mm=referensregn_mm,
    )
    try:
        iv = kor_fn(
            omrade.bas_graf,
            regn_tid_s,
            regn_intens,
            klimatfaktor_intervall=klimat_iv,
            initial_forlust_mm_intervall=forlust_iv,
            avtappning_mm_h_intervall=avtapp_iv,
            bifurkationer=punkter,
        )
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
        for n in sorted(iv.noder.values(), key=lambda x: x.max_maxdjup_m, reverse=True)
    ]
    antal_monoton = sum(1 for n in iv.noder.values() if n.monoton_garanterad)
    antal_bif = sum(1 for n in iv.noder.values() if n.bifurkationspaverkad)
    storsta_min = max((n.min_maxdjup_m for n in iv.noder.values()), default=0.0)
    storsta_max = max((n.max_maxdjup_m for n in iv.noder.values()), default=0.0)
    return {
        "format": "floden-vatten-intervall/v1",
        "omrade_id": omrade_id,
        "klimatfaktor_intervall": list(iv.klimatfaktor_intervall),
        "initial_forlust_mm_intervall": list(iv.initial_forlust_mm_intervall),
        "avtappning_mm_h_intervall": list(iv.avtappning_mm_h_intervall),
        "antal_korningar": int(iv.antal_korningar),
        "antal_bifurkationsgrenar": int(iv.antal_bifurkationsgrenar),
        "max_volymfel_rel": float(iv.max_volymfel_rel),
        "kortid_s": float(iv.kortid_s),
        "sammanfattning": {
            "antal_noder": len(noder_ut),
            "antal_monoton_garanterad": antal_monoton,
            "antal_bifurkationspaverkade": antal_bif,
            "storsta_min_djup_m": float(storsta_min),
            "storsta_max_djup_m": float(storsta_max),
        },
        "noder": noder_ut[:50],
    }


@_med_tung_plats("SVF-intervallet")
def kor_svf_intervall_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/svf-intervall`: monotont SVF-intervall + 1D-horisontprofil."""
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")
    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")

    osakerhet_m = _tolka_tal(payload, "osakerhet_byggnad_m", 1.0)
    antal_riktningar_raw = payload.get("antal_riktningar", 16)
    if isinstance(antal_riktningar_raw, bool) or not isinstance(antal_riktningar_raw, int):
        raise FlodenWebbFel("Fältet 'antal_riktningar' ska vara ett heltal (>= 4).")
    if antal_riktningar_raw < 4 or antal_riktningar_raw > 180:
        raise FlodenWebbFel("Fältet 'antal_riktningar' måste vara mellan 4 och 180.")
    troskel_raw = payload.get("svf_troskel")
    svf_troskel: float | None = None
    if troskel_raw is not None:
        svf_troskel = _tolka_tal(payload, "svf_troskel", 0.5)
        if svf_troskel > 1.0:
            raise FlodenWebbFel("Fältet 'svf_troskel' måste ligga i [0, 1].")
    forslag = tolka_svf_intervall_forslag(payload, osakerhet_m)

    omrade = app._ladda_analys_omrade(omrade_id)
    if forslag is not None:
        return kor_svf_intervall_med_forslag(
            app,
            omrade,
            omrade_id,
            osakerhet_m=osakerhet_m,
            antal_riktningar=antal_riktningar_raw,
            svf_troskel=svf_troskel,
            forslag=forslag,
        )
    mark_ren_m, bygg_hojd_m, bygg_mask = _extrakt_svf_terrang_och_byggnader(omrade)
    nan_mask = ~np.isfinite(mark_ren_m)
    saknar_hojd_celler = int(np.count_nonzero(nan_mask))
    totalt_celler = int(mark_ren_m.size)
    saknar_hojd_andel_pct = round(100.0 * saknar_hojd_celler / max(1, totalt_celler), 2)

    cell_m = float(omrade.geo.pixelstorlek_x)
    try:
        svf_iv = kor_monoton_svf_intervall(
            mark_ren_m,
            bygg_hojd_m,
            osakerhet_m,
            cell_m=cell_m,
            x_min_m=float(omrade.geo.x_min),
            y_max_m=float(omrade.geo.y_max),
            antal_riktningar=antal_riktningar_raw,
            svf_troskel=svf_troskel,
        )
        mitt_rad = (mark_ren_m + bygg_hojd_m)[mark_ren_m.shape[0] // 2, :]
        horisont_ost = horisont_1d_konvext_holje(
            mitt_rad, cell_m, riktning=1, tillat_nan=saknar_hojd_celler > 0
        )
    except HorisontFel as exc:
        raise FlodenWebbFel(f"Dagsljusintervallfel: {exc}", status_kod=400) from exc

    mark_celler = (
        (~bygg_mask) & (~nan_mask) & np.isfinite(svf_iv.svf_min) & np.isfinite(svf_iv.svf_max)
    )
    svf_min_medel = float(np.mean(svf_iv.svf_min[mark_celler])) if np.any(mark_celler) else 0.0
    svf_max_medel = float(np.mean(svf_iv.svf_max[mark_celler])) if np.any(mark_celler) else 0.0
    andliga_hor = horisont_ost[np.isfinite(horisont_ost)]
    svar: dict[str, Any] = {
        "format": "floden-dagsljus-svf-intervall/v1",
        "omrade_id": omrade_id,
        "osakerhet_byggnad_m": float(osakerhet_m),
        "antal_riktningar": int(antal_riktningar_raw),
        "svf_min_medel": svf_min_medel,
        "svf_max_medel": svf_max_medel,
        "bredd_max": float(svf_iv.bredd_max),
        "antal_osakra_celler": int(svf_iv.antal_osakra_celler),
        "mittlinje_max_horisont_rad": float(np.max(andliga_hor)) if andliga_hor.size > 0 else 0.0,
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


def hamta_ekologi_analys(app: FlodenApiApp, query: Mapping[str, list[str]]) -> dict[str, Any]:
    """Läsande `GET /api/analys/ekologi` (W-B8): tillåten för `lasare` utan projektmutering.

    Skriver aldrig i projektets `fragor/` eller `kartverktyg/<projekt>/`, utan bara till en
    intern arbetskatalog under `cachemapp/_ekologi_las/`.
    """
    payload: dict[str, Any] = {}
    for namn in ("omrade_id", "natverk", "artprofil", "scenario"):
        val = (query.get(namn) or [""])[0]
        if val != "":
            payload[namn] = val
    for namn in ("max_flackar", "antal_flaskhalsar", "cellstorlek_m", "flaskhals_avstand_m"):
        raw = (query.get(namn) or [""])[0]
        if raw != "":
            payload[namn] = _till_andligt_tal(raw, namn, tillat_str=True)
    return app.kor_ekologi_analys(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        skrivskyddad=True,
    )


EKOLOGI_TIDSGRANS_RAD = (
    "Ekologins tid växer med antalet habitatfläckar: välj ett annat habitatnätverk (större minsta "
    "fläck eller kortare spridningsavstånd) eller ett mindre område, eller ange en grövre "
    "cellstorlek_m."
)
"""Råd när ekologin når serverns tidsgräns (åtgärdsplan 3.2)."""


def kor_ekologi_analys(
    app: FlodenApiApp, kropp_bytes: bytes, *, skrivskyddad: bool = False
) -> dict[str, Any]:
    """Svar för `POST/GET /api/analys/ekologi`: ECA/PC före/efter (skiss), flaskhalsar (K45)."""
    from ekologi import STANDARD_ARTPROFILER, alla_natverk, korbara_natverk
    from webb.ekologi_analys import ekologi_svar

    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt med 'omrade_id' krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")
    omrade_id = payload.get("omrade_id")
    if not isinstance(omrade_id, str) or not omrade_id.strip():
        raise FlodenWebbFel("Obligatoriskt fält 'omrade_id' saknas eller är tomt.")
    if not app.projekt.ar_projekt(omrade_id):
        raise FlodenWebbFel(f"Okänt projekt '{omrade_id}'.", status_kod=404)
    natverk = payload.get("natverk")
    artprofil = payload.get("artprofil")
    if natverk is not None and artprofil is not None:
        raise FlodenWebbFel("Ange bara en av fälten 'natverk' och 'artprofil'.")
    over: dict[str, Any] = {}
    extra_varning: list[str] = []
    if natverk is not None:
        alla = alla_natverk()
        if not isinstance(natverk, str) or natverk not in alla:
            raise FlodenWebbFel(
                "Fältet 'natverk' ska vara ett av: "
                f"{', '.join(sorted(korbara_natverk('nmd')))}."
            )
        nv = alla[natverk]
        if not nv.korbar or nv.omfattning != "nmd":
            orsak = nv.korbar_orsak or "nätverket körs bara lokalt (stadens biotopdatabas)"
            raise FlodenWebbFel(f"Nätverket {natverk} går inte att köra på servern: {orsak}.")
        over = {"natverk": natverk, "artprofil": None}
    elif artprofil is not None:
        if not isinstance(artprofil, str) or artprofil not in STANDARD_ARTPROFILER:
            raise FlodenWebbFel(
                f"Fältet 'artprofil' ska vara en av: {', '.join(sorted(STANDARD_ARTPROFILER))}."
            )
        over = {"artprofil": artprofil, "natverk": None}
        extra_varning.append(
            "Artprofiler är föråldrade (skiss utan källor); välj ett habitatnätverk "
            "(fältet 'natverk')."
        )
    scenario = payload.get("scenario")
    if scenario is not None and (not isinstance(scenario, str) or not scenario.strip()):
        raise FlodenWebbFel("Fältet 'scenario' ska vara ett sparat scenarios id (text).")

    from karna.ekologi_losare import STANDARD_MAX_FLACKAR

    max_flackar = _tolka_heltal(payload, "max_flackar", STANDARD_MAX_FLACKAR, 2, 500)
    antal_flaskhalsar = _tolka_heltal(payload, "antal_flaskhalsar", 5, 1, 20)
    cell_m = _tolka_tal(payload, "cellstorlek_m", 4.0)
    if not 0.25 <= cell_m <= 100.0:
        raise FlodenWebbFel("Fältet 'cellstorlek_m' ska ligga mellan 0,25 och 100 m.")
    avstand_m = _tolka_tal(payload, "flaskhals_avstand_m", 20.0)
    if avstand_m < cell_m:
        raise FlodenWebbFel("Fältet 'flaskhals_avstand_m' ska vara minst cellstorleken.")
    if "cellstorlek_m" in payload or over.get("artprofil") is not None:
        over["cellstorlek_m"] = cell_m
    over["max_flackar"] = max_flackar
    kalla = app.kartverktyg.kalla(omrade_id)
    try:
        if "ekologi" in kalla.mallar:
            k = app.kartverktyg.kor_ekologi(
                omrade_id,
                scenario.strip() if isinstance(scenario, str) else None,
                over,
                skrivskyddad=skrivskyddad,
            )
        else:
            k = app._kor_ekologi_geografi(
                kalla,
                scenario=scenario.strip() if isinstance(scenario, str) else None,
                over=over,
                cell_m=cell_m,
                max_flackar=max_flackar,
                extra_varning=extra_varning,
                skrivskyddad=skrivskyddad,
            )
    except FlodenWebbFel as exc:
        if exc.status_kod == 500 and "LosarFel" in str(exc):
            # W6: lösarens besked (med råd) utan körnings-id och feltyp framför.
            text = str(exc)
            markor = "ekologi.konnektivitet: "
            if markor in text:
                text = text.split(markor, 1)[1]
            raise FlodenWebbFel(text, status_kod=400) from exc
        if "tidsgräns" in str(exc):
            raise FlodenWebbFel(
                f"{exc} {EKOLOGI_TIDSGRANS_RAD}", status_kod=exc.status_kod
            ) from exc
        raise
    return ekologi_svar(
        app.fragor,
        korning_id=k["korning_id"],
        analys=k["analys"],
        omrade_id=omrade_id,
        scenario=scenario if isinstance(scenario, str) else None,
        antal_flaskhalsar=antal_flaskhalsar,
        flaskhals_avstand_m=avstand_m,
        max_flackar=max_flackar,
        extra_varningar=extra_varning,
    )


def _kor_ekologi_geografi(
    app: FlodenApiApp,
    kalla: Projektkalla,
    *,
    scenario: str | None,
    over: Mapping[str, Any],
    cell_m: float,
    max_flackar: int,
    extra_varning: list[str],
    skrivskyddad: bool = False,
) -> dict[str, Any]:
    """Kör ekologisk konnektivitet (K45) synkront för ett projekt i en geografi.

    Använder projektets K1-bas (`vatten` om den finns, annars första mallen) och geografins
    NMD-lager (`indata.geografi`) när det finns; annars artprofil direkt på K1-markslag.
    """
    import hashlib

    from ekologi import kommunforval
    from geografi.modell import (
        MANIFEST_NAMN,
        GeografiFel,
        las_manifest,
        tolka_ref,
        versionsmapp,
    )
    from karna import ritlager as ritl
    from karna.geometri import las_byggnader
    from karna.scenario import Andring, Planscenario, ScenarioFel, skriv_scenario

    mall = kalla.mallar.get("vatten") or next(iter(kalla.mallar.values()), None)
    if mall is None:
        raise FlodenWebbFel(
            f"Projektet '{kalla.id}' saknar K1-bas för ekologianalys.", status_kod=404
        )

    manifest_fil: Path | None = None
    har_nmd = False
    kommun_id: str | None = None
    if kalla.geografi:
        try:
            gid, gver = tolka_ref(kalla.geografi)
            manifest, _ = las_manifest(app.geomapp, kalla.geografi, verifiera=False)
            manifest_fil = versionsmapp(app.geomapp, gid, gver) / MANIFEST_NAMN
            lager_map = manifest.get("lager")
            har_nmd = isinstance(lager_map, Mapping) and "nmd" in lager_map
            raw_k = manifest.get("kommun")
            if isinstance(raw_k, str) and raw_k.strip():
                kommun_id = raw_k.strip()
        except GeografiFel:
            manifest_fil = None

    par: dict[str, Any] = {"max_flackar": int(max_flackar)}
    indata_filer: dict[str, Path] = {}
    if over.get("artprofil") is not None:
        par["artprofil"] = str(over["artprofil"])
        par["cellstorlek_m"] = float(cell_m)
    elif over.get("natverk") is not None:
        if not har_nmd or manifest_fil is None:
            raise FlodenWebbFel(
                f"Geografin '{kalla.geografi}' saknar NMD-lager (lager.nmd) för nätverket "
                f"'{over['natverk']}'. Mappa geografin med --nmd eller ange 'artprofil'.",
                status_kod=400,
            )
        par["natverk"] = str(over["natverk"])
        if "cellstorlek_m" in over:
            par["cellstorlek_m"] = float(over["cellstorlek_m"])
        indata_filer["geografi"] = manifest_fil
    elif har_nmd and manifest_fil is not None:
        forval = kommunforval().get(kommun_id or "")
        default_nv = (
            forval.forval_server[0] if forval and forval.forval_server else "barrskog-nacka"
        )
        par["natverk"] = default_nv
        if "cellstorlek_m" in over:
            par["cellstorlek_m"] = float(over["cellstorlek_m"])
        indata_filer["geografi"] = manifest_fil
    else:
        par["artprofil"] = "pollinerare"
        par["cellstorlek_m"] = float(cell_m)
        extra_varning.append(
            "Geografin saknar NMD-lager; kör med föråldrad artprofil 'pollinerare' på "
            "K1-markslag (skiss utan källor)."
        )

    k9_fil: Path | None = None
    scen_nyckel = "nulage"
    efter_namn = "efter"

    def _las_projekt_scenarier() -> list[dict[str, Any]]:
        if kalla.mapp is None:
            return []
        sfil = kalla.mapp / "scenarier.json"
        if not sfil.is_file():
            return []
        try:
            raw = json.loads(sfil.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        lista = raw.get("scenarier") if isinstance(raw, Mapping) else None
        return [s for s in lista if isinstance(s, dict)] if isinstance(lista, list) else []

    if scenario is not None:
        if app.kartverktyg.finns_scenario(kalla.id, scenario):
            sc_dok = app.kartverktyg.hamta_scenario(kalla.id, scenario)
            recept = tuple(
                sha256_fil(r.mapp / "recept.json")
                for r in mall.rutor
                if (r.mapp / "recept.json").is_file()
            )
            if not recept:
                raise FlodenWebbFel(f"Basen {mall.bas} saknar recept.json.", status_kod=422)
            ids = {b.byggnad_id for r in mall.rutor for b in las_byggnader(r.mapp)}
            med: list[Andring] = []
            for a in sc_dok.get("andringar", []):
                if a.get("typ") in ("byggnad_hojd", "byggnad_bort"):
                    bid = str((a.get("egenskaper") or {}).get("byggnads_id", ""))
                    if bid not in ids:
                        continue
                try:
                    med.append(Andring.fran_dict(a))
                except (ScenarioFel, KeyError, TypeError, ValueError, OverflowError) as exc:
                    raise FlodenWebbFel(str(exc), status_kod=400) from exc
            sc_obj = Planscenario(
                scenario,
                recept,
                tuple(med),
                beskrivning=f"Ritat i kartan: {sc_dok.get('namn', scenario)}",
            )
            stangt = ritl.har_stangt_innehall(sc_dok.get("ritlager"), kalla.oppen)
            k9_sub = "k9_stangda" if stangt else "k9"
            k9_bas = (
                (app.fragor.cachemapp / "_ekologi_las" / kalla.id)
                if skrivskyddad
                else (app.kartverktyg.mapp / kalla.id)
            )
            k9_mapp = k9_bas / k9_sub
            k9_mapp.mkdir(parents=True, exist_ok=True)
            if stangt:
                skriv_atomiskt_text(
                    k9_mapp / "oppenhet.toml",
                    'kontrakt = "floden-oppenhet/v1"\noppen = false\n'
                    'kalla = "Förslag med objekt i ett stängt ritlager (K50)"\n',
                )
            k9_fil = k9_mapp / f"{scenario}__ekologi.json"
            skriv_scenario(sc_obj, k9_fil)
            scen_nyckel = sc_obj.nyckel
            efter_namn = "ritat"
        else:
            traff = next(
                (s for s in _las_projekt_scenarier() if s.get("slug") == scenario), None
            )
            rel_k9 = traff.get("k9_vatten") if isinstance(traff, Mapping) else None
            if (
                kalla.mapp is not None
                and isinstance(rel_k9, str)
                and (kalla.mapp / rel_k9).is_file()
            ):
                k9_fil = kalla.mapp / rel_k9
                scen_nyckel = sha256_fil(k9_fil)
            else:
                raise FlodenWebbFel(
                    f"Det finns inget sparat scenario '{scenario}'.", status_kod=404
                )
    else:
        for post in reversed(_las_projekt_scenarier()):
            rel_k9 = post.get("k9_vatten")
            if (
                kalla.mapp is not None
                and isinstance(rel_k9, str)
                and (kalla.mapp / rel_k9).is_file()
            ):
                k9_fil = kalla.mapp / rel_k9
                scen_nyckel = sha256_fil(k9_fil)
                break
        if k9_fil is None:
            extra_varning.append(
                "Projektet har inget sparat förslag/scenario; före och efter visar nuläget "
                "(ΔECA = 0)."
            )

    ekologi_fokus: list[float] | None = None
    eko_mall = kalla.mallar.get("ekologi")
    if eko_mall is not None:
        for a_eko in eko_mall.fraga.analyser:
            if a_eko.losare == "ekologi.konnektivitet" and a_eko.fokus is not None:
                ekologi_fokus = list(a_eko.fokus)
                break
    if ekologi_fokus is None:
        ekologi_fokus = app.kartverktyg._fallback_ekologi_fokus(kalla)

    fragedir = (
        (app.fragor.cachemapp / "_ekologi_las" / kalla.id)
        if skrivskyddad
        else (kalla.fragedir or app.kartverktyg.fragedir)
    )
    fragedir.mkdir(parents=True, exist_ok=True)
    tag = hashlib.sha256(
        json.dumps(
            {
                "p": par,
                "s": scen_nyckel,
                "k": kalla.id,
                "i": sorted(indata_filer),
                "f": ekologi_fokus,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:10]
    infix = (kalla.fraga_infix or "projekt").lower()[:24]
    fraga_id = f"api-ekologi-{infix}-{tag}"
    fil = fragedir / f"{fraga_id}.json"
    fil_mapp = fil.parent.resolve()
    rel_bas = Path(os.path.relpath(mall.bas.resolve(), fil_mapp)).as_posix()
    scenarier_k20: dict[str, Any] = {
        "fore": {"bas": rel_bas},
        efter_namn: {"bas": rel_bas},
    }
    if k9_fil is not None:
        scenarier_k20[efter_namn]["k9"] = [
            Path(os.path.relpath(k9_fil.resolve(), fil_mapp)).as_posix()
        ]
    analys_post: dict[str, Any] = {
        "id": "konnektivitet",
        "losare": "ekologi.konnektivitet",
        "scenarier": ["fore", efter_namn],
        "parametrar": par,
    }
    if ekologi_fokus is not None:
        analys_post["fokus"] = list(ekologi_fokus)
    if indata_filer:
        analys_post["indata"] = {
            roll: Path(os.path.relpath(p_fil.resolve(), fil_mapp)).as_posix()
            for roll, p_fil in indata_filer.items()
        }
    innehall = {
        "kontrakt": "K20/v1",
        "fraga_id": fraga_id,
        "beskrivning": f"Ekologisk konnektivitet (skiss) för projekt '{kalla.namn}'.",
        "scenarier": scenarier_k20,
        "analyser": [analys_post],
        "jamforelser": [
            {
                "analys": "konnektivitet",
                "utdata": "stromtathet",
                "fore": "fore",
                "efter": efter_namn,
                "troskel": 0.01,
            },
            {
                "analys": "konnektivitet",
                "utdata": "kansighet",
                "fore": "fore",
                "efter": efter_namn,
                "troskel": 0.01,
            },
        ],
    }
    skriv_atomiskt_text(fil, json.dumps(innehall, indent=2, ensure_ascii=False) + "\n")
    korning_id = f"api-ekologi-{tag}"
    if skrivskyddad:
        status, _ = app.fragor.kor_fil_synkront(fil, korning_id, kalla.id)
        return {
            "korning_id": korning_id,
            "status": status,
            "analys": "konnektivitet",
            "ref": fraga_id,
        }
    ref = next(
        (r for r, f in app.fragor._fragefiler().items() if f.resolve() == fil.resolve()),
        None,
    )
    if ref is None:
        raise FlodenWebbFel(
            "Den skapade ekologifrågan hittades inte i frågemapparna.", status_kod=500
        )
    status, _ = app.fragor.kor_synkront(ref, korning_id, kalla.id)
    return {"korning_id": korning_id, "status": status, "analys": "konnektivitet", "ref": ref}


def ekologi_natverk_lista(app: FlodenApiApp) -> dict[str, Any]:
    """Svar för `GET /api/ekologi/natverk`: habitatnätverken (K47) och kommunernas förval."""
    from ekologi import alla_natverk, kommunforval

    return {
        "format": "floden-ekologi-natverk/v1",
        "metodstatus": "skiss",
        "metodnotering": (
            "Parametrar källbelagda (kommunala modellval), biologisk säkerhet låg."
        ),
        "natverk": [n.katalogpost() for n in alla_natverk().values()],
        "kommuner": [
            {
                "kommun_id": k.kommun_id,
                "namn": k.namn,
                "forval_server": list(k.forval_server),
                "forval_lokalt": list(k.forval_lokalt),
                "kvalitetskallor": dict(k.kvalitetskallor),
                "anmarkning": k.anmarkning,
            }
            for k in kommunforval().values()
        ],
    }


def kor_buller_optimering_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/buller-skarmar`: CELF-skärmval + skuggzonsdetektor."""
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")

    bas_raw = payload.get("bas_niva_db")
    if not isinstance(bas_raw, list) or not (1 <= len(bas_raw) <= 5000):
        raise FlodenWebbFel("Fältet 'bas_niva_db' ska vara en lista med 1–5000 tal.")
    bas_arr = _till_andlig_vektor(bas_raw, "bas_niva_db")

    skarmar_raw = payload.get("skarm_reduktion_db")
    if not isinstance(skarmar_raw, Mapping) or len(skarmar_raw) > 200:
        raise FlodenWebbFel(
            "Fältet 'skarm_reduktion_db' ska vara ett objekt (max 200 skärmar)."
        )
    skarm_map: dict[str, NDArray[np.float64]] = {}
    for sid, lista in skarmar_raw.items():
        if not isinstance(sid, str) or not isinstance(lista, list):
            raise FlodenWebbFel("Varje post i 'skarm_reduktion_db' ska vara namn -> tal-lista.")
        skarm_map[sid] = _till_andlig_vektor(lista, f"Skärm '{sid}'")

    k_raw = payload.get("k", 5)
    if isinstance(k_raw, bool) or not isinstance(k_raw, int) or not (1 <= k_raw <= 50):
        raise FlodenWebbFel("Fältet 'k' ska vara ett heltal mellan 1 och 50.")
    riktvarde_db = _tolka_tal(payload, "riktvarde_db", STANDARD_RIKTVARDE_DB)
    mal = str(payload.get("mal", "overskridande_db"))

    try:
        valda = valj_bullerskarmar_k(
            bas_arr,
            skarm_map,
            k=k_raw,
            riktvarde_db=riktvarde_db,
            mal=mal,
        )
        bif_ut: list[dict[str, Any]] | None = None
        avstand_raw = payload.get("avstand_m")
        if avstand_raw is not None:
            if not isinstance(avstand_raw, list) or not (1 <= len(avstand_raw) <= 5000):
                raise FlodenWebbFel("Fältet 'avstand_m' ska vara en lista med 1–5000 tal.")
            avstand_arr = _till_andlig_vektor(avstand_raw, "avstand_m", over=0.0)
            h_kalla = _tolka_tal(payload, "h_kalla_m", 0.5)
            h_mott = _tolka_tal(payload, "h_mottagare_m", 4.0)
            dc_raw = payload.get("dc_dz_intervall", [-0.05, 0.05])
            if not isinstance(dc_raw, list | tuple) or len(dc_raw) != 2:
                raise FlodenWebbFel("Fältet 'dc_dz_intervall' ska vara [min, max].")
            dc_lo = _till_andligt_tal(dc_raw[0], "dc_dz_intervall[0]")
            dc_hi = _till_andligt_tal(dc_raw[1], "dc_dz_intervall[1]")
            bifs = detektera_akustiska_bifurkationer(
                avstand_arr,
                h_kalla,
                h_mott,
                dc_dz_intervall=(dc_lo, dc_hi),
            )
            bif_ut = [
                {
                    "mottagare_idx": b.mottagare_idx,
                    "avstand_m": b.avstand_m,
                    "kritisk_dc_dz_per_s": b.kritisk_dc_dz_per_s,
                    "skuggzon_bifurkation": b.skuggzon_bifurkation,
                    "monoton_garanterad": b.monoton_garanterad,
                }
                for b in bifs
            ]
    except BullerOptimeringFel as exc:
        raise FlodenWebbFel(f"Bulleroptimeringsfel: {exc}", status_kod=400) from exc

    svar: dict[str, Any] = {
        "format": "floden-buller-optimering/v1",
        "riktvarde_db": float(riktvarde_db),
        "mal": mal,
        "valda_skarmar": [
            {
                "skarm_id": v.skarm_id,
                "marginal_vinst": float(v.marginal_vinst),
                "kumulativ_vinst": float(v.kumulativ_vinst),
                "vinst_ensam": float(v.vinst_ensam),
                "nya_godkanda": int(v.nya_godkanda),
            }
            for v in valda
        ],
    }
    if bif_ut is not None:
        svar["akustiska_bifurkationer"] = bif_ut
    return svar


def kor_luft_mkn_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/luft-mkn`: monotont MKN-dygnsintervall (PM10)."""
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt krävs.")
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.")

    serie_raw = payload.get("timvis_lokal_ug_m3")
    if not isinstance(serie_raw, list) or not (24 <= len(serie_raw) <= 8784):
        raise FlodenWebbFel(
            "Fältet 'timvis_lokal_ug_m3' ska vara en lista med 24–8784 timvärden."
        )
    serie_arr = _till_andlig_vektor(serie_raw, "timvis_lokal_ug_m3", minst=0.0)

    bakgrund = _tolka_tal(payload, "bakgrund_ug_m3", 0.0)
    em_iv = app._tolka_intervall(payload, "emissionsfaktor_intervall", (0.8, 1.25))
    dep_iv = app._tolka_intervall(payload, "depositionsfaktor_intervall", (0.8, 1.25))
    grans = _tolka_tal(payload, "grans_dygn_ug_m3", 50.0)
    max_dygn_raw = payload.get("max_dygn_ar", 35)
    if isinstance(max_dygn_raw, bool) or not isinstance(max_dygn_raw, int) or max_dygn_raw < 0:
        raise FlodenWebbFel("Fältet 'max_dygn_ar' ska vara ett heltal >= 0.")

    try:
        iv = kor_monoton_mkn_intervall(
            serie_arr,
            bakgrund_ug_m3=bakgrund,
            emissionsfaktor_intervall=em_iv,
            depositionsfaktor_intervall=dep_iv,
            grans_dygn_ug_m3=grans,
            max_dygn_ar=max_dygn_raw,
        )
    except LuftFel as exc:
        raise FlodenWebbFel(f"MKN-intervallfel: {exc}", status_kod=400) from exc

    return {
        "format": "floden-luft-mkn-intervall/v1",
        "min_dygn_over_grans": int(iv.min_dygn_over_grans),
        "max_dygn_over_grans": int(iv.max_dygn_over_grans),
        "min_arsmedel_ug_m3": float(iv.min_arsmedel_ug_m3),
        "max_arsmedel_ug_m3": float(iv.max_arsmedel_ug_m3),
        "min_percentil_90_4_ug_m3": float(iv.min_percentil_90_4_ug_m3),
        "max_percentil_90_4_ug_m3": float(iv.max_percentil_90_4_ug_m3),
        "klarar_mkn_garanterat": bool(iv.klarar_mkn_garanterat),
        "bryter_mkn_garanterat": bool(iv.bryter_mkn_garanterat),
        "osaker_mkn_grans": bool(iv.osaker_mkn_grans),
        "emissionsfaktor_intervall": list(iv.emissionsfaktor_intervall),
        "depositionsfaktor_intervall": list(iv.depositionsfaktor_intervall),
    }


def _tolka_och_kor_celf(
    kropp_bytes: bytes,
) -> tuple[int, list[dict[str, Any]], float]:
    """Validerar `{k, kandidater}` och kör deterministisk submodulär CELF (max-täckning).

    För kandidater `a` med icke-negativa bidragsvektorer `x_a >= 0` (lika långa) maximeras
    den monotona submodulära täckningsfunktionen `f(S) = sum_j max_{a in S} x_{a,j}` med
    lazy greedy (CELF), vilket ger `(1 - 1/e)`-garanti utan dubbelräkning av överlappande
    åtgärder.
    """
    if not kropp_bytes.strip():
        raise FlodenWebbFel("Tom förfrågningskropp; JSON-objekt krävs.", status_kod=400)
    try:
        payload = json.loads(kropp_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}", status_kod=400) from exc
    if not isinstance(payload, Mapping):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.", status_kod=400)

    k_raw = payload.get("k")
    if isinstance(k_raw, bool) or not isinstance(k_raw, int) or not (1 <= k_raw <= 50):
        raise FlodenWebbFel("Fältet 'k' ska vara ett heltal mellan 1 och 50.", status_kod=400)

    kand_raw = payload.get("kandidater")
    if not isinstance(kand_raw, Mapping) or not (1 <= len(kand_raw) <= 100):
        raise FlodenWebbFel(
            "Fältet 'kandidater' ska vara ett objekt med 1–100 kandidater.",
            status_kod=400,
        )

    vektorer: dict[str, NDArray[np.float64]] = {}
    langd: int | None = None
    for aid in sorted(kand_raw):
        lista = kand_raw[aid]
        if not isinstance(aid, str) or not aid.strip():
            raise FlodenWebbFel(
                "Varje kandidatnyckel i 'kandidater' måste vara en icke-tom sträng.",
                status_kod=400,
            )
        if not isinstance(lista, list) or not (1 <= len(lista) <= 10_000):
            raise FlodenWebbFel(
                f"Kandidat '{aid}' ska vara en lista med 1–10000 icke-negativa tal.",
                status_kod=400,
            )
        arr = _till_andlig_vektor(lista, f"Kandidat '{aid}'", minst=0.0)
        if langd is None:
            langd = int(arr.size)
        elif int(arr.size) != langd:
            raise FlodenWebbFel(
                f"Alla kandidatvektorer måste ha samma längd ({langd}), "
                f"men '{aid}' har längd {arr.size}.",
                status_kod=400,
            )
        vektorer[aid] = arr

    assert langd is not None
    tackt = np.zeros(langd, dtype=np.float64)
    vinst_ensam: dict[str, float] = {}
    heap: list[tuple[float, str, int]] = []
    for aid, arr in vektorer.items():
        with np.errstate(over="ignore", invalid="ignore"):
            v0 = float(np.sum(arr))
        if not math.isfinite(v0):
            raise FlodenWebbFel(
                f"Kandidat '{aid}' ger numeriskt spill (icke-ändlig summa).",
                status_kod=400,
            )
        vinst_ensam[aid] = v0
        if v0 > 0.0:
            heapq.heappush(heap, (-v0, aid, 0))

    valda_ids: set[str] = set()
    valda_atgarder: list[dict[str, Any]] = []
    kumulativ = 0.0

    for steg in range(min(k_raw, len(vektorer))):
        if not heap:
            break
        vald_id: str | None = None
        vald_marg = 0.0
        while heap:
            neg_v, aid, utv_steg = heapq.heappop(heap)
            if aid in valda_ids:
                continue
            if utv_steg == steg:
                vald_id = aid
                vald_marg = -neg_v
                break
            with np.errstate(over="ignore", invalid="ignore"):
                ny_marg = float(np.sum(np.maximum(0.0, vektorer[aid] - tackt)))
            if not math.isfinite(ny_marg):
                raise FlodenWebbFel(
                    f"Kandidat '{aid}' ger numeriskt spill (icke-ändlig marginalvinst).",
                    status_kod=400,
                )
            if ny_marg > 0.0:
                heapq.heappush(heap, (-ny_marg, aid, steg))

        if vald_id is None or vald_marg <= 0.0:
            break

        ny_kum = kumulativ + vald_marg
        if not math.isfinite(ny_kum):
            raise FlodenWebbFel(
                "Kumulativ vinst gav numeriskt spill (icke-ändligt värde).",
                status_kod=400,
            )
        valda_ids.add(vald_id)
        tackt = np.maximum(tackt, vektorer[vald_id])
        kumulativ = ny_kum
        valda_atgarder.append(
            {
                "atgard_id": vald_id,
                "marginal_vinst": float(vald_marg),
                "kumulativ_vinst": float(kumulativ),
                "vinst_ensam": float(vinst_ensam[vald_id]),
            }
        )

    return k_raw, valda_atgarder, float(kumulativ)


def kor_ekologi_atgarder_celf(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/ekologi-atgarder`: submodulär CELF-optimering."""
    k_val, valda, total_vinst = app._tolka_och_kor_celf(kropp_bytes)
    return {
        "kontrakt": "floden-ekologi-celf/v1",
        "k": k_val,
        "valda_atgarder": valda,
        "total_vinst": total_vinst,
        "garanti_faktor": round(1.0 - math.exp(-1.0), 4),
    }


def kor_luft_atgarder_celf(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/luft-atgarder`: submodulär CELF-optimering."""
    k_val, valda, total_vinst = app._tolka_och_kor_celf(kropp_bytes)
    return {
        "kontrakt": "floden-luft-celf/v1",
        "k": k_val,
        "valda_atgarder": valda,
        "total_vinst": total_vinst,
    }


@_med_tung_plats("GYF-analysen")
def hamta_gyf_analys(app: FlodenApiApp, query: Mapping[str, list[str]]) -> dict[str, Any]:
    """Skrivlös `GET /api/analys/gyf`: Svensk GYF (U16, skiss) för `lasare`+."""
    from webb.gyf_utci import kor_gyf_analys, tolka_query_payload

    payload = tolka_query_payload(query, ("omrade_id", "profil", "scenario"))
    return kor_gyf_analys(
        app.kartverktyg,
        app.projekt,
        payload,
        lager_cache=app._varmestress_lager,
        spara=False,
    )


@_med_tung_plats("GYF-analysen")
def kor_gyf_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/gyf`: Svensk GYF (U16, skiss) med valfri före/efter."""
    from webb.gyf_utci import kor_gyf_analys, tolka_json_kropp

    return kor_gyf_analys(
        app.kartverktyg,
        app.projekt,
        tolka_json_kropp(kropp_bytes),
        lager_cache=app._varmestress_lager,
        spara=True,
    )


def _validera_troskel_query(
    app: FlodenApiApp, query: Mapping[str, Sequence[str]]
) -> tuple[str | None, str, str, float, str]:
    """Validerar parametrar till `GET /api/analys/troskel` och `/bild` (inkl. projekt-IDOR)."""
    raw_proj = (query.get("projekt") or [""])[0].strip()
    projekt = raw_proj or None
    korning_id = (query.get("korning_id") or [""])[0].strip()
    if not korning_id:
        raise FlodenWebbFel("Obligatorisk parameter 'korning_id' saknas.", status_kod=400)
    raw_scen = (query.get("scenario") or ["fore"])[0].strip() or "fore"
    if raw_scen not in ("fore", "efter"):
        raise FlodenWebbFel(
            f"Parametern 'scenario' måste vara 'fore' eller 'efter', fick {raw_scen!r}.",
            status_kod=400,
        )
    raw_min = (query.get("min_djup_m") or [""])[0].strip()
    if raw_min == "":
        min_djup_m = VATTEN_MIN_DJUP_STANDARD_M
    else:
        min_djup_m = _till_andligt_tal(raw_min, "min_djup_m", tillat_str=True)
        if min_djup_m < VATTEN_TROSKEL_MIN_M or min_djup_m > VATTEN_TROSKEL_MAX_M:
            raise FlodenWebbFel(
                f"Parametern 'min_djup_m' måste ligga mellan {VATTEN_TROSKEL_MIN_M:g} "
                f"och {VATTEN_TROSKEL_MAX_M:g} m, fick {raw_min!r}.",
                status_kod=400,
            )
    mask_lage = (query.get("mask_lage") or ["klasser"])[0].strip() or "klasser"
    if mask_lage not in VATTEN_MASK_LAGEN:
        giltiga = "', '".join(sorted(VATTEN_MASK_LAGEN))
        raise FlodenWebbFel(
            f"Parametern 'mask_lage' måste vara '{giltiga}', fick {mask_lage!r}.",
            status_kod=400,
        )
    if projekt is not None and app.projekt_for_korning(korning_id) != projekt:
        raise FlodenWebbFel(f"Okänd körning '{korning_id}'.", status_kod=404)
    return projekt, korning_id, raw_scen, min_djup_m, mask_lage


def hamta_troskel_analys(app: FlodenApiApp, query: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """`GET /api/analys/troskel`: deterministisk översvämningsyta och mask-URL."""
    projekt, korning_id, scenario, min_djup_m, mask_lage = app._validera_troskel_query(query)
    return app.fragor.troskel_analys(
        korning_id,
        scenario=scenario,
        min_djup_m=min_djup_m,
        mask_lage=mask_lage,
        projekt=projekt,
    )


def hamta_troskel_bild(app: FlodenApiApp, query: Mapping[str, Sequence[str]]) -> bytes:
    """`GET /api/analys/troskel/bild`: cachad transparent PNG för tröskelläget."""
    _, korning_id, scenario, min_djup_m, mask_lage = app._validera_troskel_query(query)
    return app.fragor.troskel_bild_png(
        korning_id,
        scenario=scenario,
        min_djup_m=min_djup_m,
        mask_lage=mask_lage,
    )


@_med_tung_plats("värmestressanalysen")
def hamta_varmestress_analys(app: FlodenApiApp, query: Mapping[str, list[str]]) -> dict[str, Any]:
    """Skrivlös `GET /api/analys/varmestress`: UTCI/T_mrt (U15, skiss) för `lasare`+."""
    from webb.gyf_utci import kor_varmestress_analys, tolka_query_payload

    payload = tolka_query_payload(
        query,
        (
            "omrade_id",
            "scenario",
            "forval",
            "kontrast",
            "t_luft_c",
            "relativ_fuktighet_pct",
            "vind_10m_m_s",
            "sol_direkt_w_m2",
            "sol_diffus_w_m2",
            "solhojd_grad",
            "solazimut_grad",
            "antal_riktningar",
        ),
    )
    return kor_varmestress_analys(
        app.kartverktyg,
        app.projekt,
        payload,
        lager_cache=app._varmestress_lager,
        spara=False,
    )


@_med_tung_plats("värmestressanalysen")
def kor_varmestress_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """Svar för `POST /api/analys/varmestress`: UTCI/T_mrt (U15, skiss, verklig SVF)."""
    from webb.gyf_utci import kor_varmestress_analys, tolka_json_kropp

    return kor_varmestress_analys(
        app.kartverktyg,
        app.projekt,
        tolka_json_kropp(kropp_bytes),
        lager_cache=app._varmestress_lager,
        spara=True,
    )


def varmestress_lager_png(
    app: FlodenApiApp, projekt: str, lager_id: str
) -> tuple[bytes, dict[str, str]]:
    """Hämtar renderad PNG-förhandsvisning för ett värmestresslager (`utci_c`/`t_mrt_c`/`gyf`)."""
    post = app._varmestress_lager.hamta(projekt, lager_id)
    if post is None:
        raise FlodenWebbFel(
            f"Värmestresslagret '{lager_id}' finns inte (kör värmestressanalysen på nytt).",
            status_kod=404,
        )
    png, u = post
    return png, {"X-Floden-Utbredning": f"{u.x_min},{u.y_min},{u.x_max},{u.y_max}"}


def varmestress_lager_tif(
    app: FlodenApiApp, projekt: str, lager_id: str
) -> tuple[bytes, dict[str, str]]:
    """Hämtar GeoTIFF (`float32`, EPSG:3011) för ett värmestresslager ur minnescache."""
    post = app._varmestress_lager.hamta_geotiff(projekt, lager_id)
    if post is None:
        raise FlodenWebbFel(
            f"GeoTIFF för värmestresslagret '{lager_id}' finns inte (kör analysen på nytt).",
            status_kod=404,
        )
    tif, u = post
    return tif, {
        "Content-Disposition": f'attachment; filename="{lager_id}.tif"',
        "X-Floden-Utbredning": f"{u.x_min},{u.y_min},{u.x_max},{u.y_max}",
    }


def importera_cad(
    app: FlodenApiApp,
    projekt_id: str,
    kropp_bytes: bytes,
    query: Mapping[str, list[str]],
) -> dict[str, Any]:
    """`POST /api/projekt/<id>/cad/importera`: läser GPKG/DXF/IFC/LandXML till K50."""
    from webb.cad_buller_api import importera_cad_fil

    return importera_cad_fil(app.kartverktyg, app.projekt, projekt_id, kropp_bytes, query)


def exportera_cad(
    app: FlodenApiApp,
    projekt_id: str,
    query: Mapping[str, list[str]],
) -> tuple[int, dict[str, str], bytes]:
    """`GET /api/projekt/<id>/cad/exportera`: exporterar GPKG/DXF/LandXML/OBJ/GLB (skrivlös)."""
    from webb.cad_buller_api import exportera_cad_fil

    data, content_type, _, extra = exportera_cad_fil(
        app.kartverktyg, app.projekt, projekt_id, query
    )
    status, huvud, ut = _binart_svar(200, data, content_type)
    return status, {**huvud, **extra}, ut


@_med_tung_plats("bulleranalysen")
def kor_buller_skiss_analys(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """`POST /api/analys/buller`: K21-skissanalys (`skiss`/`hybrid`/`nord2000`, alltid skiss)."""
    from webb.cad_buller_api import kor_buller_analys
    from webb.gyf_utci import tolka_json_kropp

    return kor_buller_analys(
        app.kartverktyg,
        app.projekt,
        tolka_json_kropp(kropp_bytes),
        lager_cache=app._buller_lager,
    )


def buller_lager_png(app: FlodenApiApp, projekt: str, bild_id: str) -> tuple[bytes, dict[str, str]]:
    """Hämtar takmaskad PNG-förhandsvisning för bullerlagret (`ekvivalent_ljudniva_dba`)."""
    post = app._buller_lager.hamta(projekt, bild_id)
    if post is None:
        raise FlodenWebbFel(
            f"Bullerlagret '{bild_id}' finns inte (kör buller-skissanalysen på nytt).",
            status_kod=404,
        )
    png, u = post
    return png, {"X-Floden-Utbredning": f"{u.x_min},{u.y_min},{u.x_max},{u.y_max}"}


def _projekt_mapp_eller_fel(
    app: FlodenApiApp, projekt_id: str, *, kraver_skrivbar: bool = False
) -> Path | None:
    """Löser projektmappen på disk (None bara för skrivlös läsning av `demokvarteret`)."""
    pid = projekt_id.strip()
    if not pid:
        raise FlodenWebbFel("Projekt-id saknas eller är tomt.", status_kod=400)
    if pid == PROJEKT_ID_DEMO:
        if kraver_skrivbar:
            raise FlodenWebbFel(
                "Demokvarteret är skrivskyddat och kan inte ändras.", status_kod=403
            )
        return None
    pm = app.kartverktyg.projektmapp(pid)
    if pm is None or not pm.is_dir():
        raise FlodenWebbFel(f"Okänt projekt '{pid}'.", status_kod=404)
    return pm


def hamta_projekt_trafik_endpoint(app: FlodenApiApp, projekt_id: str) -> dict[str, Any]:
    """`GET /api/projekt/<id>/trafik`: klippta väglänkar i EPSG:3011 med projektjusteringar."""
    from webb.cad_buller_api import (
        FORMAT_PROJEKT_TRAFIK_WEBB,
        KOORDINATSYSTEM_EPSG,
        hamta_projekt_trafik,
    )

    pm = app._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=False)
    if pm is None:
        return {
            "type": "FeatureCollection",
            "format": FORMAT_PROJEKT_TRAFIK_WEBB,
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3011"}},
            "koordinatsystem": KOORDINATSYSTEM_EPSG,
            "projekt_id": PROJEKT_ID_DEMO,
            "har_trafiklager": False,
            "geografi": None,
            "trafik_lager_sha256": None,
            "kalla": None,
            "licens": None,
            "sammanfattning": {
                "antal_lankar": 0,
                "antal_med_adt": 0,
                "antal_utan_adt": 0,
                "antal_med_prognos": 0,
                "antal_egna_justeringar": 0,
                "antal_osakra": 0,
            },
            "features": [],
            "varningar": [
                "Demokvarteret saknar trafiklager (lager.trafik); rita väg manuellt på kartan."
            ],
        }
    return hamta_projekt_trafik(pm, geo_rot=app.geomapp)


def spara_projekt_trafik_endpoint(
    app: FlodenApiApp, projekt_id: str, kropp_bytes: bytes
) -> dict[str, Any]:
    """`POST /api/projekt/<id>/trafik`: sparar projektets egna ÅDT-/prognosredigeringar."""
    from webb.cad_buller_api import spara_projekt_trafik

    pm = app._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=True)
    assert pm is not None
    return spara_projekt_trafik(pm, kropp_bytes, geo_rot=app.geomapp)


def hamta_projekt_vader_luft_endpoint(app: FlodenApiApp, projekt_id: str) -> dict[str, Any]:
    """`GET /api/projekt/<id>/vader_luft`: SMHI-vindros, UTCI-värmebölja och bakgrundsluft."""
    from webb.gyf_utci import hamta_projekt_vader_luft

    pm = app._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=False)
    return hamta_projekt_vader_luft(pm, geo_rot=app.geomapp)


def hamta_luft_skiss_analys_endpoint(
    app: FlodenApiApp, query: Mapping[str, list[str]]
) -> dict[str, Any]:
    """Skrivlös `GET /api/analys/luft_skiss`: hämtar sparad analys med vektorlager."""
    from webb.analys_lagring import las_sparad_luft_skiss
    from webb.gyf_utci import luft_skiss_vektorlager

    pid_vals = query.get("omrade_id") or query.get("projekt_id") or [""]
    omrade_id = pid_vals[0].strip()
    if not omrade_id:
        raise FlodenWebbFel("Obligatorisk parameter 'omrade_id' saknas.", status_kod=400)
    scen_ra = (query.get("scenario") or [""])[0].strip() or None
    pm = app._projekt_mapp_eller_fel(omrade_id, kraver_skrivbar=False)
    sparad = las_sparad_luft_skiss(pm, nyckel=scen_ra)
    if sparad is not None:
        if "vektorlager" not in sparad:
            vektor = luft_skiss_vektorlager(sparad)
            if vektor is not None:
                sparad = {**sparad, "vektorlager": vektor}
        return sparad

    raise FlodenWebbFel(
        f"Ingen sparad Luft-skissanalys finns för projektet '{omrade_id}'.",
        status_kod=404,
    )


def kor_luft_skiss_analys_endpoint(app: FlodenApiApp, kropp_bytes: bytes) -> dict[str, Any]:
    """`POST /api/analys/luft_skiss`: deterministisk Luft-skissanalys (SMHI + 3A)."""
    from webb.gyf_utci import kor_luft_skiss_analys, tolka_json_kropp

    payload = tolka_json_kropp(kropp_bytes)
    pid_ra = payload.get("omrade_id") or payload.get("projekt_id")
    pm: Path | None = None
    if isinstance(pid_ra, str) and pid_ra.strip():
        pm = app._projekt_mapp_eller_fel(pid_ra.strip(), kraver_skrivbar=False)
    return kor_luft_skiss_analys(pm, payload, geo_rot=app.geomapp, spara=True)


def hamta_projekt_ekologi_skrivbord_endpoint(app: FlodenApiApp, projekt_id: str) -> dict[str, Any]:
    """`GET /api/projekt/<id>/ekologi/skrivbord`: verifierat skrivbordsunderlag + fältlager."""
    from data_inlasning.artdatabanken import OSL_VARNING
    from geografi.ekologi_skrivbord import (
        bygg_nvi_faltchecklista,
        las_ekologi_faltlager,
        las_ekologi_skrivbord,
    )
    from geografi.modell import GeografiFel
    from webb.gyf_utci import _hitta_geografi_manifest

    pm = app._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=False)
    faltlager_dict: dict[str, Any] | None = None
    avgr: tuple[float, float, float, float] | None = None
    if pm is not None:
        try:
            falt = las_ekologi_faltlager(pm)
        except GeografiFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=409) from exc
        faltlager_dict = falt.som_dict() if falt is not None else None
        pfil = pm / "projekt.json"
        if pfil.is_file():
            try:
                pdok = json.loads(pfil.read_text(encoding="utf-8"))
                av_ra = pdok.get("avgransning_3011") if isinstance(pdok, Mapping) else None
                if isinstance(av_ra, list) and len(av_ra) == 4:
                    vals = tuple(float(v) for v in av_ra)
                    if (
                        all(math.isfinite(v) for v in vals)
                        and vals[0] < vals[2]
                        and vals[1] < vals[3]
                    ):
                        avgr = (vals[0], vals[1], vals[2], vals[3])
            except (OSError, ValueError, TypeError, OverflowError):
                avgr = None

    manifest_fil = (
        _hitta_geografi_manifest(pm, geo_rot=app.geomapp) if pm is not None else None
    )
    if manifest_fil is not None:
        try:
            underlag = las_ekologi_skrivbord(manifest_fil, karna_3011=avgr)
        except GeografiFel as exc:
            raise FlodenWebbFel(str(exc), status_kod=409) from exc
        return {
            "projekt_id": projekt_id,
            "har_skrivbord": bool(
                underlag.skyddad_natur_sha256
                or underlag.artfynd_sha256
                or underlag.vmi_sha256
                or underlag.trad_sha256
            ),
            **underlag.som_dict(),
            "faltlager": faltlager_dict,
        }

    tom_sam: dict[str, Any] = {
        "skyddad_natur_tillganglig": False,
        "artfynd_tillganglig": False,
        "vmi_tillganglig": False,
        "tradpunkter_tillganglig": False,
        "skyddade_omraden": {
            "antal": 0,
            "antal_overlappar_karna": 0,
            "overlapp_karna_m2": 0.0,
            "minsta_avstand_m": None,
            "per_skyddsform": {},
            "antal_natura2000": 0,
            "narmaste": None,
        },
        "skogliga_varden": {
            "antal": 0,
            "antal_overlappar_karna": 0,
            "overlapp_karna_m2": 0.0,
            "minsta_avstand_m": None,
            "per_kategori": {},
            "antal_nyckelbiotoper": 0,
            "antal_naturvarden": 0,
            "antal_sumpskogar": 0,
            "antal_biotopskydd": 0,
            "antal_naturvardsavtal": 0,
            "narmaste": None,
        },
        "vmi": {
            "tillganglig": False,
            "antal_polygoner": 0,
            "overlapp_karna_m2": 0.0,
            "minsta_avstand_m": None,
        },
        "artfynd_publika": None,
        "osl_varning": OSL_VARNING,
    }
    tom_fc: dict[str, Any] = {"type": "FeatureCollection", "features": []}
    return {
        "projekt_id": projekt_id,
        "har_skrivbord": False,
        "geografi": None,
        "manifest_sha256": None,
        "karna_3011": list(avgr) if avgr is not None else None,
        "lager_sha256": {
            "skyddad_natur": None,
            "artfynd_publika": None,
            "vmi": None,
            "tradpunkter": None,
        },
        "sammanfattning": tom_sam,
        "skyddade_omraden": tom_fc,
        "skogliga_varden": tom_fc,
        "publika_fynd": tom_fc,
        "artlista": None,
        "faltchecklista": list(bygg_nvi_faltchecklista(tom_sam)),
        "osl_varning": OSL_VARNING,
        "faltlager": faltlager_dict,
    }


def importera_projekt_ekologi_faltlager_endpoint(
    app: FlodenApiApp,
    projekt_id: str,
    kropp_bytes: bytes,
    query: Mapping[str, list[str]],
) -> dict[str, Any]:
    """`POST /api/projekt/<id>/ekologi/faltlager`: importerar NVI-/trädlager (0 PII, 10 MB)."""
    import base64
    import binascii

    from geografi.ekologi_skrivbord import MAX_FALTLAGER_BYTES, importera_ekologi_faltlager
    from geografi.modell import GeografiFel
    from webb.gyf_utci import tolka_json_kropp

    pm = app._projekt_mapp_eller_fel(projekt_id, kraver_skrivbar=True)
    assert pm is not None

    if len(kropp_bytes) > MAX_FALTLAGER_BYTES * 2:
        raise FlodenWebbFel(
            f"Uppladdningen överstiger maxgränsen ({MAX_FALTLAGER_BYTES} byte).",
            status_kod=413,
        )

    query_filnamn = (query.get("filnamn") or [""])[0].strip()
    filnamn: str
    fil_bytes: bytes

    ser_ut_som_json = kropp_bytes.lstrip().startswith(b"{")
    payload_ok: dict[str, Any] | None = None
    if not query_filnamn or ser_ut_som_json:
        try:
            cand = tolka_json_kropp(kropp_bytes)
            json_nycklar = (
                "filnamn",
                "innehall_base64",
                "data_base64",
                "fil_base64",
                "innehall_text",
                "text",
            )
            if any(k in cand for k in json_nycklar):
                payload_ok = cand
        except FlodenWebbFel:
            if not query_filnamn:
                raise

    if payload_ok is not None:
        filnamn_ra = payload_ok.get("filnamn") or query_filnamn
        if not isinstance(filnamn_ra, str) or not filnamn_ra.strip():
            raise FlodenWebbFel(
                "Obligatoriskt fält 'filnamn' saknas (.gpkg eller .geojson).", status_kod=400
            )
        filnamn = filnamn_ra.strip()
        b64_ra = (
            payload_ok.get("innehall_base64")
            if payload_ok.get("innehall_base64") is not None
            else payload_ok.get("data_base64")
            if payload_ok.get("data_base64") is not None
            else payload_ok.get("fil_base64")
        )
        text_ra = (
            payload_ok.get("innehall_text")
            if payload_ok.get("innehall_text") is not None
            else payload_ok.get("text")
        )
        if b64_ra is not None:
            if not isinstance(b64_ra, str) or not b64_ra.strip():
                raise FlodenWebbFel(
                    "Fältet 'innehall_base64' måste vara en base64-sträng.", status_kod=400
                )
            if len(b64_ra) > ((MAX_FALTLAGER_BYTES * 4) // 3 + 16):
                raise FlodenWebbFel(
                    f"Fältlagerfilen överstiger maxgränsen ({MAX_FALTLAGER_BYTES} byte).",
                    status_kod=413,
                )
            try:
                fil_bytes = base64.b64decode(b64_ra.strip(), validate=True)
            except (binascii.Error, ValueError) as exc:
                raise FlodenWebbFel(f"Ogiltig base64-kodning: {exc}", status_kod=400) from exc
        elif text_ra is not None:
            if not isinstance(text_ra, str) or not text_ra:
                raise FlodenWebbFel(
                    "Fältet 'innehall_text' måste vara en textsträng.", status_kod=400
                )
            fil_bytes = text_ra.encode("utf-8")
        else:
            raise FlodenWebbFel(
                "Filinnehåll saknas: ange 'innehall_base64' eller 'innehall_text' "
                "(eller skicka rå fil med ?filnamn=...).",
                status_kod=400,
            )
    else:
        if not query_filnamn:
            raise FlodenWebbFel(
                "Obligatoriskt fält 'filnamn' saknas.", status_kod=400
            )
        filnamn = query_filnamn
        fil_bytes = kropp_bytes

    if len(fil_bytes) > MAX_FALTLAGER_BYTES:
        raise FlodenWebbFel(
            f"Fältlagerfilen ({len(fil_bytes)} byte) överstiger maxgränsen "
            f"({MAX_FALTLAGER_BYTES} byte).",
            status_kod=413,
        )
    try:
        post = importera_ekologi_faltlager(pm, filnamn, fil_bytes)
    except GeografiFel as exc:
        kod = 413 if "maxgränsen" in str(exc).lower() else 400
        raise FlodenWebbFel(str(exc), status_kod=kod) from exc
    return post.som_dict()
