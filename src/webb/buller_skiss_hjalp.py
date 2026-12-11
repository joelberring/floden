"""Webb-API-hjälpare för Spår B bullerskiss och hybrid (`buller.skiss`, `buller.hybrid`).

Kapslerar metodval (`"skiss"`, `"hybrid"`, `"nord2000"`), L7-väglänksläsning ur
projektets ``lager.trafik``, servergränser och additiva svarsegenskaper så att
``webb.buller_hjalp`` hålls under modulgränsen i ``tests/webb/test_e6_modulgranser.py``.

Hårda invarianter:
- ``nord2000_konform`` är alltid ``False``.
- ``metodstatus`` är alltid ``"skiss"``.
- ``rapport_sparrad`` speglar ``RAPPORT_SPARRAD`` (``False`` med brasklappar).
- Saknat eller ofullständigt ``lager.trafik`` när ``vagsegment`` utelämnas ger
  deterministiskt HTTP 400 utan påhittade trafikvärden (L7).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, Literal, cast

from buller.losare_k21 import (
    METODSTATUS as BULLER_METODSTATUS,
)
from buller.losare_k21 import (
    RAPPORT_SPARRAD,
    BullerK21Fel,
    BullerNord2000,
)
from buller.losare_skiss import BullerHybrid, BullerSkiss
from karna.analyslosare import Analyslosare, LosarFel
from webb.fel import FlodenWebbFel

BullerWebbMetod = Literal["skiss", "hybrid", "nord2000"]

STANDARD_BULLER_WEBB_METOD: Final[BullerWebbMetod] = "skiss"
GILTIGA_BULLER_WEBB_METODER: Final[frozenset[str]] = frozenset(
    {"skiss", "hybrid", "nord2000"}
)
_STANDARD_MAX_TRAFIK_SEGMENT: Final[int] = 500


def _till_andligt_tal(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def validera_buller_webb_metod(metod_ra: Any) -> BullerWebbMetod:
    """Validerar begärt `metod`-fält (standard `'skiss'`)."""
    if metod_ra is None or metod_ra == "":
        return STANDARD_BULLER_WEBB_METOD
    if not isinstance(metod_ra, str) or metod_ra.strip() not in GILTIGA_BULLER_WEBB_METODER:
        raise FlodenWebbFel(
            "Ogiltigt fält 'metod' (måste vara 'skiss', 'hybrid' eller 'nord2000').",
            status_kod=400,
        )
    return cast(BullerWebbMetod, metod_ra.strip())


def ladda_vagsegment_fran_projekt_trafik(
    kartverktyg: Any,
    omrade_id: str,
    *,
    hamta_trafik_fn: Callable[..., dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Läser kompletta väglänkar ur projektets `lager.trafik` (L7: gissar aldrig trafik)."""
    pm = kartverktyg.projektmapp(omrade_id)
    if pm is None or not pm.is_dir():
        raise FlodenWebbFel(
            f"Projektet '{omrade_id}' saknar eget trafiklager (lager.trafik); ange "
            "'vagsegment' uttryckligen i EPSG:3011 med ÅDT, hastighet och tung andel.",
            status_kod=400,
        )

    trafik = hamta_trafik_fn(pm, geo_rot=getattr(kartverktyg, "geomapp", None))
    if not bool(trafik.get("har_trafiklager", False)):
        varn = " ".join(str(v).strip() for v in (trafik.get("varningar") or ()) if str(v).strip())
        raise FlodenWebbFel(
            f"Projektet '{omrade_id}' saknar trafiklager (lager.trafik) för automatisk "
            "bullerkörning."
            + (f" {varn}" if varn else "")
            + " Ange 'vagsegment' uttryckligen eller mappa om geografin med trafikdata.",
            status_kod=400,
        )

    features = list(trafik.get("features") or ())
    kandidater: list[tuple[float, str, dict[str, Any]]] = []
    saknar_adt = saknar_hastighet = saknar_andel_tung = saknar_geometri = 0

    for feat in features:
        if not isinstance(feat, Mapping):
            continue
        props = feat.get("properties")
        geom = feat.get("geometry")
        if not isinstance(props, Mapping) or not isinstance(geom, Mapping):
            continue
        koord = geom.get("coordinates")
        if not isinstance(koord, list) or len(koord) < 2:
            saknar_geometri += 1
            continue
        lank_id = str(props.get("lank_id") or feat.get("id") or "").strip()
        if not lank_id:
            continue
        adt = _till_andligt_tal(props.get("adt_fordon_dygn"))
        if adt is None or adt < 0.0:
            saknar_adt += 1
            continue
        hast = _till_andligt_tal(props.get("hastighet_km_h"))
        if hast is None or hast <= 0.0:
            saknar_hastighet += 1
            continue
        tung = _till_andligt_tal(props.get("andel_tung_pct"))
        if tung is None or not (0.0 <= tung <= 100.0):
            saknar_andel_tung += 1
            continue
        seg = {
            "id": lank_id,
            "koordinater": koord,
            "adt_fordon_dygn": adt,
            "hastighet_km_h": hast,
            "andel_tung_pct": tung,
        }
        kandidater.append((-adt, lank_id, seg))

    kandidater.sort(key=lambda item: (item[0], item[1]))
    valda = [item[2] for item in kandidater[:_STANDARD_MAX_TRAFIK_SEGMENT]]
    if not valda:
        varn = " ".join(str(v).strip() for v in (trafik.get("varningar") or ()) if str(v).strip())
        raise FlodenWebbFel(
            f"Projektets klippta trafiklager (lager.trafik) för '{omrade_id}' saknar kompletta "
            f"väglänkar med ÅDT, hastighet och tung andel (i utsnitt: {len(features)} länkar; "
            f"saknar ÅDT: {saknar_adt}, hastighet: {saknar_hastighet}, tung andel: "
            f"{saknar_andel_tung}, geometri: {saknar_geometri})."
            + (f" Skäl: {varn}" if varn else "")
            + " Ange 'vagsegment' uttryckligen eller komplettera trafikuppgifterna i projektet.",
            status_kod=400,
        )

    varningar: list[str] = [
        f"Läste {len(valda)} kompletta väglänkar ur projektets trafiklager (lager.trafik)."
    ]
    bort = saknar_adt + saknar_hastighet + saknar_andel_tung + saknar_geometri
    if bort > 0:
        varningar.append(
            f"{bort} ofullständiga väglänkar i lager.trafik hoppades över utan gissade värden "
            f"(saknar ÅDT: {saknar_adt}, hastighet: {saknar_hastighet}, tung andel: "
            f"{saknar_andel_tung}, geometri: {saknar_geometri})."
        )
    if len(kandidater) > _STANDARD_MAX_TRAFIK_SEGMENT:
        varningar.append(
            f"Antal väglänkar begränsades till de {_STANDARD_MAX_TRAFIK_SEGMENT} mest trafikerade."
        )
    return valda, varningar


def skapa_buller_losare_och_param(
    metod: BullerWebbMetod,
    losar_param_in: dict[str, Any],
    *,
    rust_aktiv: bool,
    max_raster: int,
    max_fasad: int,
    max_raster_env: str,
    max_fasad_env: str,
) -> tuple[Analyslosare, dict[str, Any], list[str]]:
    """Instansierar K21-lösare (`skiss`/`hybrid`/`nord2000`), validerar indata & gränser."""
    varningar: list[str] = []
    if metod == "nord2000":
        if "reflexordning" not in losar_param_in:
            if rust_aktiv:
                losar_param_in["reflexordning"] = 1
            else:
                losar_param_in["reflexordning"] = 0
                varningar.append(
                    "Snabbskiss i Steg 2 använder direkta banor och skärmning (reflexordning=0) "
                    "för låg svarstid och begränsad minnesanvändning; ange reflexordning=1 "
                    "uttryckligen för första ordningens fasadreflexer."
                )
        losare: Analyslosare = BullerNord2000()
    elif metod == "hybrid":
        losare = BullerHybrid()
    else:
        losare = BullerSkiss()

    try:
        validerade_param = losare.validera_parametrar(losar_param_in)
    except (BullerK21Fel, LosarFel, ValueError) as exc:
        raise FlodenWebbFel(str(exc), status_kod=400) from exc

    if (
        "max_rasterceller" in losar_param_in
        and int(validerade_param["max_rasterceller"]) > max_raster
    ):
        raise FlodenWebbFel(
            f"Begärt 'max_rasterceller' ({validerade_param['max_rasterceller']}) överstiger "
            f"serverns gräns på {max_raster} mottagarceller ({max_raster_env}). "
            "Minska max_rasterceller eller öka raster_cell_m.",
            status_kod=400,
        )
    if (rust_aktiv and "max_rasterceller" not in losar_param_in) or (
        int(validerade_param["max_rasterceller"]) > max_raster
    ):
        validerade_param["max_rasterceller"] = max_raster

    if (
        "max_fasadpunkter" in losar_param_in
        and validerade_param["max_fasadpunkter"] is not None
        and int(validerade_param["max_fasadpunkter"]) > max_fasad
    ):
        raise FlodenWebbFel(
            f"Begärt 'max_fasadpunkter' ({validerade_param['max_fasadpunkter']}) överstiger "
            f"serverns gräns på {max_fasad} fasadpunkter ({max_fasad_env}). "
            "Minska max_fasadpunkter eller öka fasad_steg_m.",
            status_kod=400,
        )
    if metod in ("skiss", "hybrid") and (
        "max_fasadpunkter" not in losar_param_in or validerade_param["max_fasadpunkter"] is None
    ):
        validerade_param["max_fasadpunkter"] = max_fasad

    return losare, validerade_param, varningar


def berika_skiss_sammanfattning(
    sam: dict[str, Any],
    fasad_fc: Mapping[str, Any] | None,
    *,
    metod: BullerWebbMetod,
) -> dict[str, Any]:
    """Säkerställer bevarade + additiva Spår B-fält i sammanfattningsobjektet."""
    ut = dict(sam)
    ut["metod"] = metod
    ut["nord2000_konform"] = False
    ut["metodstatus"] = BULLER_METODSTATUS
    ut["rapport_sparrad"] = RAPPORT_SPARRAD

    if metod not in ("skiss", "hybrid"):
        return ut

    ut.setdefault("fasad_lafmax_max_dba", None)
    ut.setdefault("vaxel_avklippt", False)
    ut.setdefault("antal_overblivna", 0)
    ut.setdefault("antal_flaggade_fasadpunkter", 0)
    ut.setdefault("antal_nord2000_omraknade", 0)

    lmin_vals: list[float] = []
    lmax_vals: list[float] = []
    agg_flaggor = 0
    hogsta_laeq = -math.inf
    hogsta_kallor: list[dict[str, Any]] = []

    features: Sequence[Any] = (
        list(fasad_fc.get("features") or ()) if isinstance(fasad_fc, Mapping) else ()
    )
    for feat in features:
        if not isinstance(feat, Mapping):
            continue
        props = feat.get("properties")
        if not isinstance(props, Mapping):
            continue
        lmin = _till_andligt_tal(props.get("ljudniva_min_dba"))
        lmax = _till_andligt_tal(props.get("ljudniva_max_dba"))
        if lmin is not None:
            lmin_vals.append(lmin)
        if lmax is not None:
            lmax_vals.append(lmax)
        flg = props.get("flaggor")
        if isinstance(flg, int) and not isinstance(flg, bool) and flg > 0:
            agg_flaggor |= flg
        kallor_ra = props.get("topp_kallor")
        laeq = _till_andligt_tal(props.get("laeq_24h_dba"))
        if isinstance(kallor_ra, list) and kallor_ra:
            k_list = [dict(k) for k in kallor_ra[:3] if isinstance(k, Mapping)]
            if k_list and (laeq is not None and laeq > hogsta_laeq or not hogsta_kallor):
                if laeq is not None:
                    hogsta_laeq = laeq
                hogsta_kallor = k_list

    ut["ljudniva_min_dba"] = (
        round(min(lmin_vals), 4) if lmin_vals else ut.get("laeq_min_dba")
    )
    ut["ljudniva_max_dba"] = (
        round(max(lmax_vals), 4) if lmax_vals else ut.get("laeq_max_dba")
    )
    ut["flaggor"] = agg_flaggor
    ut["topp_kallor"] = hogsta_kallor
    return ut


def komplettera_buller_svarsfalt(
    svar: dict[str, Any],
    aktiv_sam: Mapping[str, Any],
    *,
    metod: BullerWebbMetod,
) -> dict[str, Any]:
    """Lägger till additiva Spår B-toppfält i `POST /api/analys/buller`-svaret."""
    svar["metod"] = metod
    svar["vaxel_avklippt"] = bool(aktiv_sam.get("vaxel_avklippt", False))
    svar["antal_overblivna"] = int(aktiv_sam.get("antal_overblivna", 0))
    for nyckel in ("ljudniva_min_dba", "ljudniva_max_dba", "flaggor", "topp_kallor"):
        if nyckel in aktiv_sam:
            svar[nyckel] = aktiv_sam[nyckel]
    return svar


__all__ = [
    "BullerWebbMetod",
    "GILTIGA_BULLER_WEBB_METODER",
    "STANDARD_BULLER_WEBB_METOD",
    "berika_skiss_sammanfattning",
    "komplettera_buller_svarsfalt",
    "ladda_vagsegment_fran_projekt_trafik",
    "skapa_buller_losare_och_param",
    "validera_buller_webb_metod",
]
