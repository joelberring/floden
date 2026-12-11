"""K21-skiss- och hybridlösare för vägtrafikbuller (`buller.skiss`, `buller.hybrid`).

Kopplar Spår A:s fysikkärna (`buller.skiss`), automatiska växel (`buller.vaxel`) och
punktvisa Nord2000-snabbläge (`buller.nord2000.snabblage`) till kärnans K20/K21-körmotor.

Hårda invarianter (se `AGENTS.md` och `docs/BESLUT.md`):
- `nord2000_konform` är alltid `False`.
- `metodstatus` är alltid `"skiss"`.
- `rapport_sparrad` är `False` (skissrapporter med obligatoriska brasklappar).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, ClassVar, Final, cast

import numpy as np
from numpy.typing import NDArray

from karna.analyslosare import Analyslosare, LosarKontext, LosarUtdata

_SKISS_EXTRA_PARAMETRAR: Final[frozenset[str]] = frozenset(
    {
        "riktvarden_db",
        "max_kritiska_punkter",
        "max_punkter",
        "nord2000_lage",
    }
)
_FLAGGA_NODATA_UINT8: Final[int] = 255


def _validera_riktvarden_param(ra: Any, namn: str) -> list[float]:
    from buller.losare_k21 import RIKTVARDE_HOG_DBA, RIKTVARDE_LAG_DBA, BullerK21Fel

    if ra is None:
        return [RIKTVARDE_LAG_DBA, RIKTVARDE_HOG_DBA]
    if not isinstance(ra, list | tuple) or len(ra) == 0:
        raise BullerK21Fel(
            f"{namn}: 'riktvarden_db' måste vara en icke-tom lista av ändliga tal."
        )
    ut: list[float] = []
    for i, v in enumerate(ra):
        if isinstance(v, bool) or not isinstance(v, int | float):
            raise BullerK21Fel(f"{namn}: riktvarden_db[{i}] måste vara ett tal, fick {v!r}.")
        try:
            fv = float(v)
        except OverflowError as exc:
            raise BullerK21Fel(
                f"{namn}: riktvarden_db[{i}] måste vara ändligt, fick {v!r}."
            ) from exc
        if not math.isfinite(fv):
            raise BullerK21Fel(f"{namn}: riktvarden_db[{i}] måste vara ändligt, fick {v!r}.")
        ut.append(fv)
    return ut


def _validera_gemensamma_skiss_parametrar(
    parametrar: Mapping[str, Any],
    namn: str,
    *,
    standard_karna: str,
) -> dict[str, Any]:
    from buller.losare_k21 import (
        _GILTIGA_IMPEDANSKLASSER,
        _GILTIGA_LANDER,
        _TILLATNA_PARAMETRAR,
        STANDARD_FASAD_AVSTAND_M,
        STANDARD_FASAD_STEG_M,
        STANDARD_MAX_RASTERCELLER,
        STANDARD_MOTTAGARHOJD_M,
        STANDARD_REFLEXORDNING,
        STANDARD_VANINGSHOJD_M,
        BullerK21Fel,
        _krav_tal,
        _valfritt_heltal,
        _valfritt_tal,
        _validera_bbox_3011,
        _validera_bullerskarmar,
        _validera_vagsegment,
    )
    from buller.skiss import STANDARD_MAX_SEGMENT_LANGD_M
    from buller.vaxel import STANDARD_MAX_PUNKTER

    tillatna_parametrar = _TILLATNA_PARAMETRAR | _SKISS_EXTRA_PARAMETRAR
    okanda = sorted(set(parametrar) - tillatna_parametrar)
    if okanda:
        raise BullerK21Fel(
            f"{namn}: okända parametrar {okanda}. Tillåtna: "
            f"{sorted(tillatna_parametrar)}."
        )
    vagsegment = _validera_vagsegment(parametrar.get("vagsegment"), namn)
    mottagarhojd = _valfritt_tal(
        parametrar, "mottagarhojd_m", STANDARD_MOTTAGARHOJD_M, namn, over=0.0
    )
    raster_cell_ra = parametrar.get("raster_cell_m")
    raster_cell = (
        None
        if raster_cell_ra is None
        else _krav_tal(parametrar, "raster_cell_m", namn, over=0.0)
    )
    max_rasterceller = _valfritt_heltal(
        parametrar, "max_rasterceller", STANDARD_MAX_RASTERCELLER, namn, minst=1
    )
    segment_langd = _valfritt_tal(
        parametrar, "segment_langd_m", STANDARD_MAX_SEGMENT_LANGD_M, namn, over=0.0
    )
    fasad_steg = _valfritt_tal(
        parametrar, "fasad_steg_m", STANDARD_FASAD_STEG_M, namn, over=0.0
    )
    fasad_avstand = _valfritt_tal(
        parametrar, "fasad_avstand_m", STANDARD_FASAD_AVSTAND_M, namn, over=0.0
    )
    vaningshojd = _valfritt_tal(
        parametrar, "vaningshojd_m", STANDARD_VANINGSHOJD_M, namn, over=0.0
    )
    max_van_ra = parametrar.get("max_vaningar")
    max_vaningar = (
        None
        if max_van_ra is None
        else _valfritt_heltal(parametrar, "max_vaningar", 1, namn, minst=1)
    )
    max_fp_ra = parametrar.get("max_fasadpunkter")
    max_fasadpunkter = (
        None
        if max_fp_ra is None
        else _valfritt_heltal(parametrar, "max_fasadpunkter", 1, namn, minst=1)
    )
    utsnitt_3011 = _validera_bbox_3011(parametrar.get("utsnitt_3011"), "utsnitt_3011", namn)
    fasad_utsnitt_3011 = _validera_bbox_3011(
        parametrar.get("fasad_utsnitt_3011"), "fasad_utsnitt_3011", namn
    )
    reflexordning = _valfritt_heltal(
        parametrar, "reflexordning", STANDARD_REFLEXORDNING, namn, minst=0, hogst=1
    )
    karna = parametrar.get("karna", standard_karna)
    if karna not in ("skiss", "nord2000", "baslinje"):
        raise BullerK21Fel(
            f"{namn}: 'karna' måste vara 'skiss', 'nord2000' eller 'baslinje', fick {karna!r}."
        )
    enhet = parametrar.get("enhet", "cpu")
    if not isinstance(enhet, str) or enhet not in ("cpu", "auto"):
        raise BullerK21Fel(
            f"{namn}: 'enhet' måste vara 'cpu' eller 'auto', fick {enhet!r}."
        )
    okand_klass = parametrar.get("okand_mark_klass")
    if okand_klass is not None and (
        not isinstance(okand_klass, str) or okand_klass not in _GILTIGA_IMPEDANSKLASSER
    ):
        raise BullerK21Fel(
            f"{namn}: 'okand_mark_klass' måste vara en av "
            f"{sorted(_GILTIGA_IMPEDANSKLASSER)}, fick {okand_klass!r}."
        )
    hal = parametrar.get("byggnader_med_hal", "dela")
    if hal not in ("fel", "dela", "yttre_ring"):
        raise BullerK21Fel(
            f"{namn}: 'byggnader_med_hal' måste vara 'fel', 'dela' eller 'yttre_ring', "
            f"fick {hal!r}."
        )
    land = parametrar.get("land")
    if land is not None and (not isinstance(land, str) or land not in _GILTIGA_LANDER):
        raise BullerK21Fel(
            f"{namn}: 'land' måste vara en av {sorted(_GILTIGA_LANDER)}, fick {land!r}."
        )
    bullerskarmar = _validera_bullerskarmar(parametrar.get("bullerskarmar"), namn)
    riktvarden_db = _validera_riktvarden_param(parametrar.get("riktvarden_db"), namn)

    max_kp: int | None = None
    if parametrar.get("max_kritiska_punkter") is not None:
        max_kp = _valfritt_heltal(
            parametrar, "max_kritiska_punkter", STANDARD_MAX_PUNKTER, namn, minst=0
        )
    if parametrar.get("max_punkter") is not None:
        max_p = _valfritt_heltal(parametrar, "max_punkter", STANDARD_MAX_PUNKTER, namn, minst=0)
        if max_kp is not None and max_kp != max_p:
            raise BullerK21Fel(
                f"{namn}: 'max_kritiska_punkter' ({max_kp}) och aliaset 'max_punkter' ({max_p}) "
                "får inte ha olika värden."
            )
        max_kp = max_p
    if max_kp is None:
        max_kp = STANDARD_MAX_PUNKTER

    nord2000_lage = parametrar.get("nord2000_lage", "oktav")
    if nord2000_lage not in ("oktav", "full"):
        raise BullerK21Fel(
            f"{namn}: 'nord2000_lage' måste vara 'oktav' eller 'full', fick {nord2000_lage!r}."
        )

    return {
        "vagsegment": vagsegment,
        "mottagarhojd_m": mottagarhojd,
        "raster_cell_m": raster_cell,
        "max_rasterceller": max_rasterceller,
        "segment_langd_m": segment_langd,
        "fasad_steg_m": fasad_steg,
        "fasad_avstand_m": fasad_avstand,
        "vaningshojd_m": vaningshojd,
        "max_vaningar": max_vaningar,
        "max_fasadpunkter": max_fasadpunkter,
        "reflexordning": reflexordning,
        "karna": karna,
        "enhet": enhet,
        "okand_mark_klass": okand_klass,
        "byggnader_med_hal": hal,
        "bullerskarmar": bullerskarmar,
        "land": land,
        "utsnitt_3011": utsnitt_3011,
        "fasad_utsnitt_3011": fasad_utsnitt_3011,
        "riktvarden_db": riktvarden_db,
        "max_kritiska_punkter": max_kp,
        "nord2000_lage": nord2000_lage,
    }


def _sanera_flyttal_raster(
    arr: NDArray[np.float32] | NDArray[np.float64],
    mask: NDArray[np.bool_],
) -> NDArray[np.float32]:
    ut = np.asarray(arr, dtype=np.float32).copy()
    ut[~np.isfinite(ut) | mask] = np.float32(np.nan)
    return ut


def _serialisera_topp_kallor(topp_kallor: Sequence[Any]) -> list[dict[str, Any]]:
    ut: list[dict[str, Any]] = []
    for kb in topp_kallor[:3]:
        niva = float(kb.niva_dba)
        ut.append(
            {
                "vag_id": str(kb.vag_id),
                "andel_pct": round(float(kb.andel_pct), 2),
                "niva_dba": round(niva, 4) if math.isfinite(niva) else None,
            }
        )
    return ut


def _kor_skiss_eller_hybrid(
    namn: str,
    version: str,
    metod: str,
    kontext: LosarKontext,
    p: dict[str, Any],
    *,
    kor_nord2000_pa_flaggade: bool,
) -> LosarUtdata:
    import shapely
    from scipy.spatial import cKDTree

    from buller.emission.modell import Trafikflode, Vagemission, Vagforhallanden
    from buller.losare_k21 import (
        _MIN_AVSTAND_KALLA_MOTTAGARE_M,
        FORMAT_BULLER_K21,
        METODSTATUS,
        NORD2000_KONFORM,
        PERIOD_DYGN_S,
        RAPPORT_SPARRAD,
        RIKTVARDE_HOG_DBA,
        RIKTVARDE_LAG_DBA,
        SKISSMARKNING_K21,
        SKISSVARNING,
        STANDARD_FASAD_HOJD_OVER_GOLV_M,
        BullerK21Fel,
        _FasadMeta,
        _flytta_bort_fran_kalla,
        _forbered_byggnader_for_raster,
        _klipp_vag_till_raster,
        _las_brytlinje_skarmar,
        _rensa_overlappande_byggnader,
        _skarm_till_byggnader,
        _SkarmLinje,
        _statistik_db,
        _valj_cellstorlek_m,
    )
    from buller.nord2000.snabblage import berakna_punkter_nord2000
    from buller.scen.bullerscen import Bullerscen, Vag
    from buller.scen.k1v2 import HalLage, _byggnader
    from buller.scen.kallsegment import dela_vagar
    from buller.skiss import SkissAkustikParametrar, kor_skiss
    from buller.typer import BullerFel, Kallsegment, Mottagare
    from buller.tyst_sida import FasadPunktNiva, sammanstall_tyst_sida
    from buller.vaxel import SkissFasadResultat, valj_kritiska_punkter
    from gemensamt.cog import skriv_komprimerad_cog
    from karna.geometri import GeometriFel, fasadpunkter
    from karna.geometri.lasa import alla_byggnader
    from karna.geometri.mosaik import bygg_ytmosaik

    rutor = kontext.rutor_att_lasa()
    if not rutor:
        raise BullerK21Fel(f"{namn}: scenariot saknar K1-rutor.")

    varningar: list[str] = [SKISSVARNING]

    utsnitt = p["utsnitt_3011"]
    cell_m = _valj_cellstorlek_m(
        rutor,
        p["raster_cell_m"],
        int(p["max_rasterceller"]),
        utsnitt_3011=utsnitt,
    )
    rut_mappar = [r.mapp for r in rutor]
    try:
        mos = bygg_ytmosaik(rut_mappar, cell_m)
        byggnads_poster = tuple(alla_byggnader(rut_mappar).values())
    except GeometriFel as exc:
        raise BullerK21Fel(f"{namn}: K1 v2-geometrin gick inte att läsa: {exc}") from exc

    varningar.extend(mos.varningar)
    if mos.saknade_celler:
        varningar.append(
            f"{mos.saknade_celler} rutnätsceller täcks inte av någon K1-ruta "
            "(markslag okänt, terräng medel)."
        )

    mos_terrang = mos.terrang_rh2000_m
    mos_markslag = mos.markslag
    e_min_m = float(mos.x_min_m)
    n_max_m = float(mos.y_max_m)
    n_rad, n_kol = mos.form
    if utsnitt is not None:
        ux0, uy0, ux1, uy1 = (float(v) for v in utsnitt)
        c0 = max(0, min(n_kol - 2, int(math.floor((ux0 - e_min_m) / cell_m))))
        c1 = max(c0 + 2, min(n_kol, int(math.ceil((ux1 - e_min_m) / cell_m))))
        r0 = max(0, min(n_rad - 2, int(math.floor((n_max_m - uy1) / cell_m))))
        r1 = max(r0 + 2, min(n_rad, int(math.ceil((n_max_m - uy0) / cell_m))))
        if r0 > 0 or r1 < n_rad or c0 > 0 or c1 < n_kol:
            mos_terrang = np.ascontiguousarray(mos_terrang[r0:r1, c0:c1])
            mos_markslag = np.ascontiguousarray(mos_markslag[r0:r1, c0:c1])
            e_min_m = e_min_m + c0 * cell_m
            n_max_m = n_max_m - r0 * cell_m
            n_rad, n_kol = mos_terrang.shape
    e_max_m = e_min_m + n_kol * cell_m
    n_min_m = n_max_m - n_rad * cell_m

    if utsnitt is not None and byggnads_poster:
        filtrerade_bygg = []
        for bp in byggnads_poster:
            pe = [float(pt[0]) for pt in bp.polygon]
            pn = [float(pt[1]) for pt in bp.polygon]
            if max(pe) < e_min_m or min(pe) > e_max_m or max(pn) < n_min_m or min(pn) > n_max_m:
                continue
            filtrerade_bygg.append(bp)
        byggnads_poster = tuple(filtrerade_bygg)

    hal_lage = cast(HalLage, str(p["byggnader_med_hal"]))
    try:
        riktiga_byggnader, _, bygg_varningar = _byggnader(byggnads_poster, hal_lage)
    except BullerFel as exc:
        raise BullerK21Fel(f"{namn}: {exc}") from exc
    varningar.extend(bygg_varningar)

    riktiga_byggnader, overlapp_varningar = _rensa_overlappande_byggnader(riktiga_byggnader)
    varningar.extend(overlapp_varningar)
    riktiga_byggnader, raster_bygg_varningar = _forbered_byggnader_for_raster(
        riktiga_byggnader,
        mos_terrang,
        e_min_m,
        n_max_m,
        cell_m,
    )
    varningar.extend(raster_bygg_varningar)

    byggnad_poly = [
        shapely.Polygon(np.column_stack([b.e_m, b.n_m])) for b in riktiga_byggnader
    ]

    skarm_linjer = _las_brytlinje_skarmar(rutor)
    if utsnitt is not None and skarm_linjer:
        skarm_linjer = [
            sk
            for sk in skarm_linjer
            if max(pt[0] for pt in sk.koordinater) >= e_min_m
            and min(pt[0] for pt in sk.koordinater) <= e_max_m
            and max(pt[1] for pt in sk.koordinater) >= n_min_m
            and min(pt[1] for pt in sk.koordinater) <= n_max_m
        ]
    for sk_dict in p["bullerskarmar"]:
        skarm_linjer.append(
            _SkarmLinje(
                skarm_id=str(sk_dict["id"]),
                koordinater=tuple((float(c[0]), float(c[1])) for c in sk_dict["koordinater"]),
                hojd_m=float(sk_dict["hojd_m"]),
                tjocklek_m=float(sk_dict["tjocklek_m"]),
                reflektionsforlust_db=float(sk_dict["reflektionsforlust_db"]),
            )
        )
    skarm_hinder, skarm_varningar = _skarm_till_byggnader(
        skarm_linjer,
        mos_terrang,
        e_min_m,
        n_max_m,
        cell_m,
        byggnad_poly,
        befintliga_idn=frozenset(str(b.id) for b in riktiga_byggnader),
    )
    varningar.extend(skarm_varningar)
    if skarm_hinder:
        skarm_id_set = frozenset(str(s.id) for s in skarm_hinder)
        alla_rensade, skarm_overlapp_varningar = _rensa_overlappande_byggnader(
            [*riktiga_byggnader, *skarm_hinder],
            skarm_ids=skarm_id_set,
        )
        varningar.extend(skarm_overlapp_varningar)
        riktiga_byggnader = [
            h for h in alla_rensade if str(h.id).split("#klipp", 1)[0] not in skarm_id_set
        ]
        skarm_hinder = [
            h for h in alla_rensade if str(h.id).split("#klipp", 1)[0] in skarm_id_set
        ]
        byggnad_poly = [
            shapely.Polygon(np.column_stack([b.e_m, b.n_m])) for b in riktiga_byggnader
        ]
        alla_hinder = tuple(alla_rensade)
    else:
        alla_hinder = tuple(riktiga_byggnader)

    vagar: list[Vag] = []
    vag_spec_per_nyckel: dict[tuple[str, int], dict[str, Any]] = {}
    klippta_vagsegment: list[dict[str, Any]] = []
    for seg in p["vagsegment"]:
        delar, klippt = _klipp_vag_till_raster(
            seg["koordinater"], e_min_m, n_min_m, e_max_m, n_max_m
        )
        if not delar:
            raise BullerK21Fel(
                f"{namn}: vägsegment '{seg['id']}' ligger helt utanför "
                "beräkningsområdets utsträckning."
            )
        if klippt:
            varningar.append(
                f"Vägsegment '{seg['id']}' sträcker sig utanför beräkningsområdet och "
                "klipptes till rastrets utbredning."
            )
        for del_nr, (ve, vn) in enumerate(delar):
            vid = str(seg["id"]) if len(delar) == 1 else f"{seg['id']}#{del_nr}"
            kf = int(seg["korfalt"])
            vagar.append(Vag(id=vid, e_m=ve, n_m=vn, korfalt=kf))
            vag_spec_per_nyckel[(vid, kf)] = seg
            klippta_vagsegment.append(
                {
                    "id": vid,
                    "korfalt": kf,
                    "koordinater": list(zip(ve.tolist(), vn.tolist(), strict=True)),
                    "adt_fordon_dygn": float(seg["adt_fordon_dygn"]),
                    "hastighet_km_h": float(seg["hastighet_km_h"]),
                    "andel_tung_pct": float(seg["andel_tung_pct"]),
                }
            )

    try:
        scen = Bullerscen(
            terrang_rh2000_m=mos_terrang,
            markslag=mos_markslag,
            e_min_m=e_min_m,
            n_max_m=n_max_m,
            cell_m=cell_m,
            byggnader=alla_hinder,
            vagar=tuple(vagar),
        )
    except BullerFel as exc:
        raise BullerK21Fel(f"{namn}: ogiltig bullerscen: {exc}") from exc

    emission = Vagemission()
    delkallhojder = emission.delkallhojder_m
    forhallanden = Vagforhallanden(land=p["land"]) if p["land"] is not None else None
    try:
        vagdelar = dela_vagar(scen.vagar, max_langd_m=float(p["segment_langd_m"]))
    except BullerFel as exc:
        raise BullerK21Fel(f"{namn}: {exc}") from exc

    aktiva_kallor: list[Kallsegment] = []
    lw_rader: list[NDArray[np.float64]] = []
    total_adt = sum(float(seg["adt_fordon_dygn"]) for seg in p["vagsegment"])
    if total_adt > 0.0:
        for vd in vagdelar:
            seg_spec = vag_spec_per_nyckel[(vd.vag_id, vd.korfalt)]
            adt = float(seg_spec["adt_fordon_dygn"])
            if adt <= 0.0:
                continue
            hast = float(seg_spec["hastighet_km_h"])
            tung_andel = float(seg_spec["andel_tung_pct"]) / 100.0
            trafik: list[Trafikflode] = []
            n_latt = adt * (1.0 - tung_andel)
            n_tung = adt * tung_andel
            if n_latt > 0.0:
                trafik.append(Trafikflode(1, n_latt, hast))
            if n_tung > 0.0:
                trafik.append(Trafikflode(3, n_tung, hast))
            lw_seg = emission.ljudeffekt_db(
                trafik, vd.langd_m, PERIOD_DYGN_S, delkallhojder, forhallanden
            )
            for h_idx, hojd_m in enumerate(delkallhojder):
                rad_db = lw_seg[h_idx, :]
                if not bool(np.any(np.isfinite(rad_db))):
                    continue
                aktiva_kallor.append(
                    Kallsegment(
                        id=len(aktiva_kallor),
                        e_m=vd.mitt_e_m,
                        n_m=vd.mitt_n_m,
                        hojd_over_mark_m=float(hojd_m),
                        langd_m=vd.langd_m,
                        vag_id=vd.vag_id,
                        korfalt=vd.korfalt,
                    )
                )
                lw_rader.append(rad_db)

    alla_poly = list(scen.polygoner)
    kalla_e_arr = np.asarray([k.e_m for k in aktiva_kallor], dtype=np.float64)
    kalla_n_arr = np.asarray([k.n_m for k in aktiva_kallor], dtype=np.float64)
    kalla_trad = (
        cKDTree(np.column_stack([kalla_e_arr, kalla_n_arr])) if kalla_e_arr.size > 0 else None
    )

    e_kol = e_min_m + (np.arange(n_kol, dtype=np.float64) + 0.5) * cell_m
    n_rad_koord = n_max_m - (np.arange(n_rad, dtype=np.float64) + 0.5) * cell_m
    grid_e, grid_n = np.meshgrid(e_kol, n_rad_koord)
    grid_pts = shapely.points(grid_e.ravel(), grid_n.ravel())
    byggnad_mask = np.asarray(mos_markslag == 9, dtype=np.bool_)
    if byggnad_poly:
        bygg_trad = shapely.STRtree(byggnad_poly)
        traff_b, _ = bygg_trad.query(grid_pts, predicate="intersects")
        if traff_b.size > 0:
            b_flat = byggnad_mask.ravel()
            b_flat[traff_b] = True
            byggnad_mask = b_flat.reshape((n_rad, n_kol))

    fasad_mottagare: list[Mottagare] | None = []
    fasad_meta: list[_FasadMeta] = []
    fasad_kalla = "ingen"
    if byggnads_poster:
        try:
            fp = fasadpunkter(
                rut_mappar,
                steg_m=float(p["fasad_steg_m"]),
                vaningshojd_m=float(p["vaningshojd_m"]),
                hojd_over_golv_m=STANDARD_FASAD_HOJD_OVER_GOLV_M,
            )
        except GeometriFel as exc:
            varningar.append(
                f"K11-fasadpunkter kunde inte läsas ({exc}); använder fallback-punkter."
            )
            fasad_mottagare = None
            fp = None

        if fp is not None and len(fp) > 0:
            avst = float(p["fasad_avstand_m"])
            max_van: int | None = p["max_vaningar"]
            max_fp: int | None = p["max_fasadpunkter"]
            fp_utsnitt = p["fasad_utsnitt_3011"]
            tillatna_bygg_idn = frozenset(bp.byggnad_id for bp in byggnads_poster)
            fp_e = fp.e_m + fp.normal_e * avst
            fp_n = fp.n_m + fp.normal_n * avst
            inom = scen.inom_raster(fp_e, fp_n)
            if fp_utsnitt is not None:
                fx0, fy0, fx1, fy1 = (float(v) for v in fp_utsnitt)
                inom_fokus = (fp_e >= fx0) & (fp_e <= fx1) & (fp_n >= fy0) & (fp_n <= fy1)
            else:
                inom_fokus = np.ones(fp_e.shape, dtype=np.bool_)
            i_hinder = np.zeros(fp_e.shape, dtype=np.bool_)
            if alla_poly and bool((inom & inom_fokus).any()):
                in_idx = np.flatnonzero(inom & inom_fokus)
                traff_f, _ = scen.byggnadstrad.query(
                    shapely.points(fp_e[in_idx], fp_n[in_idx]), predicate="intersects"
                )
                if traff_f.size > 0:
                    i_hinder[in_idx[traff_f]] = True

            if kalla_trad is not None and fp_e.size > 0:
                fp_kalla_dist, _ = kalla_trad.query(np.column_stack([fp_e, fp_n]))
                fp_behov_flytt = fp_kalla_dist < _MIN_AVSTAND_KALLA_MOTTAGARE_M
            else:
                fp_behov_flytt = np.zeros(fp_e.shape, dtype=np.bool_)

            kandidat_rader: list[tuple[str, str, int, float, float, float, float, float]] = []
            hoppade_fasad = 0
            for idx_fp in range(len(fp)):
                bid_str = str(fp.byggnad_id[idx_fp])
                if utsnitt is not None and bid_str not in tillatna_bygg_idn:
                    continue
                if not bool(inom_fokus[idx_fp]):
                    continue
                van = int(fp.vaning[idx_fp])
                if max_van is not None and van > max_van:
                    continue
                if not bool(inom[idx_fp]) or bool(i_hinder[idx_fp]):
                    hoppade_fasad += 1
                    continue
                e_fp = float(fp_e[idx_fp])
                n_fp = float(fp_n[idx_fp])
                if bool(fp_behov_flytt[idx_fp]):
                    e_fp, n_fp = _flytta_bort_fran_kalla(
                        e_fp, n_fp, kalla_e_arr, kalla_n_arr, scen, alla_poly
                    )
                kandidat_rader.append(
                    (
                        bid_str,
                        str(fp.fasadpunkt_id[idx_fp]),
                        van,
                        float(fp.hojd_over_mark_m[idx_fp]),
                        float(fp.z_rh2000[idx_fp]),
                        float(fp.normal_azimut_grader[idx_fp]),
                        e_fp,
                        n_fp,
                    )
                )
            if hoppade_fasad > 0:
                varningar.append(
                    f"{hoppade_fasad} K11-fasadpunkter hamnade utanför rastret eller i ett "
                    f"hinder efter {avst:g} m utflyttning och utelämnades."
                )
            if max_fp is not None and len(kandidat_rader) > max_fp:
                tot_kand = len(kandidat_rader)
                if kalla_trad is not None:
                    kand_dist, _ = kalla_trad.query(
                        np.asarray([(rad[6], rad[7]) for rad in kandidat_rader], dtype=np.float64)
                    )
                    ordning_fp = sorted(
                        range(tot_kand),
                        key=lambda i_k: (
                            float(kand_dist[i_k]),
                            kandidat_rader[i_k][0],
                            kandidat_rader[i_k][1],
                        ),
                    )
                    kandidat_rader = [kandidat_rader[i_k] for i_k in ordning_fp[:max_fp]]
                else:
                    kandidat_rader.sort(key=lambda rad: (rad[0], rad[1]))
                    kandidat_rader = kandidat_rader[:max_fp]
                varningar.append(
                    f"Snabbskiss utvärderade de {max_fp} fasadpunkter som ligger närmast aktiva "
                    f"vägsegment (av {tot_kand} i beräkningsområdet)."
                )
            kandidat_rader.sort(key=lambda rad: (rad[0], rad[1]))
            bas_id = n_rad * n_kol
            fasad_mott_lista: list[Mottagare] = []
            for offset, (bid, fid, van, h_mark, z_rh, norm_deg, e_fp, n_fp) in enumerate(
                kandidat_rader
            ):
                fasad_mott_lista.append(
                    Mottagare(
                        id=bas_id + offset,
                        e_m=e_fp,
                        n_m=n_fp,
                        hojd_over_mark_m=h_mark,
                        byggnad_id=bid,
                        vaning=van,
                        fasadnormal_deg=norm_deg,
                    )
                )
                fasad_meta.append(
                    _FasadMeta(
                        fasadpunkt_id=fid,
                        byggnad_id=bid,
                        vaning=van,
                        hojd_over_mark_m=h_mark,
                        z_rh2000_m=z_rh,
                        fasadnormal_deg=norm_deg,
                        e_m=e_fp,
                        n_m=n_fp,
                    )
                )
            fasad_mottagare = fasad_mott_lista
            fasad_kalla = "k11" if fasad_mott_lista else "ingen"
        elif fp is not None and len(fp) == 0 and alla_hinder:
            fasad_mottagare = None
    elif alla_hinder:
        fasad_mottagare = None

    mottagarhojd_m = float(p["mottagarhojd_m"])
    riktvarden = tuple(float(v) for v in p["riktvarden_db"])
    akustik_params = SkissAkustikParametrar(
        max_segment_langd_m=float(p["segment_langd_m"]),
        inkludera_reflexer=int(p["reflexordning"]) > 0,
        delkallhojder_m=emission.delkallhojder_m,
    )

    try:
        skiss_res = kor_skiss(
            scen,
            klippta_vagsegment,
            rutor=rutor if fasad_mottagare is None else None,
            mottagarhojd_m=mottagarhojd_m,
            raster_cell_m=cell_m,
            fasad_mottagare=fasad_mottagare,
            fasad_steg_m=float(p["fasad_steg_m"]),
            fasad_avstand_m=float(p["fasad_avstand_m"]),
            max_vaningar=p["max_vaningar"],
            inkluderar_raster=True,
            riktvarden_db=riktvarden,
            parametrar=akustik_params,
            land=p["land"],
            anvand_cache=True,
        )
    except BullerFel as exc:
        raise BullerK21Fel(f"{namn}: {exc}") from exc

    varningar.extend(skiss_res.varningar)
    if total_adt <= 0.0:
        varningar.append(
            "Total trafikvolym är 0 fordon/dygn; ingen trafikbullerenergi att beräkna."
        )

    if fasad_mottagare is None:
        fasad_kalla = "fallback" if skiss_res.fasadresultat else "ingen"
        if skiss_res.fasadresultat:
            fb_e = np.asarray([pt.e_m for pt in skiss_res.fasadresultat], dtype=np.float64)
            fb_n = np.asarray([pt.n_m for pt in skiss_res.fasadresultat], dtype=np.float64)
            fb_mark = scen.markhojd_m(fb_e, fb_n)
            for idx_fb, pt in enumerate(skiss_res.fasadresultat):
                fasad_meta.append(
                    _FasadMeta(
                        fasadpunkt_id=pt.fasadpunkt_id,
                        byggnad_id=pt.byggnad_id,
                        vaning=pt.vaning,
                        hojd_over_mark_m=pt.hojd_over_mark_m,
                        z_rh2000_m=float(fb_mark[idx_fb]) + pt.hojd_over_mark_m,
                        fasadnormal_deg=(
                            float(pt.fasadnormal_deg) if pt.fasadnormal_deg is not None else 0.0
                        ),
                        e_m=pt.e_m,
                        n_m=pt.n_m,
                    )
                )
        fasad_skiss_pts: tuple[SkissFasadResultat, ...] = skiss_res.fasadresultat
    else:
        fasad_skiss_pts = tuple(
            replace(pt, fasadpunkt_id=meta.fasadpunkt_id, ar_k11=True)
            for pt, meta in zip(skiss_res.fasadresultat, fasad_meta, strict=True)
        )

    urval = valj_kritiska_punkter(
        fasad_skiss_pts,
        riktvarden_db=riktvarden,
        max_punkter=int(p["max_kritiska_punkter"]),
    )

    n_fasad_m = len(fasad_skiss_pts)
    fasad_laeq = np.asarray([pt.laeq_dba for pt in fasad_skiss_pts], dtype=np.float64)
    fasad_lmin = np.asarray([pt.ljudniva_min_dba for pt in fasad_skiss_pts], dtype=np.float64)
    fasad_lmax = np.asarray([pt.ljudniva_max_dba for pt in fasad_skiss_pts], dtype=np.float64)
    berakningsmetod_per_punkt = ["skiss"] * n_fasad_m

    antal_banor = 0
    reserv_antal = 0
    antal_nord2000_omraknade = 0
    karna_namn = "BullerSkiss"
    karna_version = "1.0.0"

    if kor_nord2000_pa_flaggade and urval.valda and aktiva_kallor:
        mott_for_fid: dict[str, tuple[int, Mottagare]] = {}
        if fasad_mottagare is not None:
            for idx_p, (meta, m_obj) in enumerate(zip(fasad_meta, fasad_mottagare, strict=True)):
                mott_for_fid[meta.fasadpunkt_id] = (idx_p, m_obj)
        else:
            for idx_p, pt in enumerate(fasad_skiss_pts):
                mott_for_fid[pt.fasadpunkt_id] = (
                    idx_p,
                    Mottagare(
                        id=idx_p,
                        e_m=pt.e_m,
                        n_m=pt.n_m,
                        hojd_over_mark_m=pt.hojd_over_mark_m,
                        byggnad_id=pt.byggnad_id or None,
                        vaning=pt.vaning or None,
                        fasadnormal_deg=pt.fasadnormal_deg,
                    ),
                )

        valda_index_och_mott = [mott_for_fid[pt.fasadpunkt_id] for pt in urval.valda]
        valda_mottagare = [m for _, m in valda_index_och_mott]
        lw_db = np.vstack(lw_rader)
        lage = cast(Any, str(p["nord2000_lage"]))
        try:
            snabblage_res = berakna_punkter_nord2000(
                scen,
                valda_mottagare,
                aktiva_kallor,
                lw_db,
                lage=lage,
                maxradie_m=float(akustik_params.maxradie_m),
                reflexordning=int(p["reflexordning"]),
                egen_fasad_reflex=False,
                steg_m=max(1.0, min(cell_m, 4.0)),
                okand_klass=p["okand_mark_klass"],
            )
        except BullerFel as exc:
            raise BullerK21Fel(f"{namn}: Nord2000-omräkning misslyckades: {exc}") from exc

        varningar.extend(snabblage_res.varningar)
        antal_banor = int(snabblage_res.antal_banor)
        reserv_antal = int(snabblage_res.antal_reservbanor)
        antal_nord2000_omraknade = len(valda_mottagare)
        karna_namn = "BullerSkiss + Nord2000Karna"
        etikett_n2k = f"nord2000_{lage}"
        for local_i, (orig_idx, _) in enumerate(valda_index_och_mott):
            v_n2k = float(snabblage_res.niva_a_db[local_i])
            fasad_laeq[orig_idx] = v_n2k if math.isfinite(v_n2k) else np.nan
            berakningsmetod_per_punkt[orig_idx] = etikett_n2k

    # Rensa rasterskärning och byggnadsfotavtryck (aldrig -inf i GeoTIFF).
    raster_laeq = _sanera_flyttal_raster(skiss_res.ekvivalent_ljudniva_dba, byggnad_mask)
    raster_lmin = _sanera_flyttal_raster(skiss_res.ljudniva_min_dba, byggnad_mask)
    raster_lmax = _sanera_flyttal_raster(skiss_res.ljudniva_max_dba, byggnad_mask)
    raster_flagga = np.asarray(skiss_res.flagga_mask, dtype=np.uint8).copy()
    raster_flagga[byggnad_mask] = np.uint8(_FLAGGA_NODATA_UINT8)

    skriv_komprimerad_cog(
        kontext.utmapp / "ekvivalent_ljudniva_dba.tif",
        raster_laeq,
        x_min=e_min_m,
        y_max=n_max_m,
        pixelstorlek=cell_m,
        epsg=3011,
        nodata=float("nan"),
    )
    skriv_komprimerad_cog(
        kontext.utmapp / "ljudniva_min_dba.tif",
        raster_lmin,
        x_min=e_min_m,
        y_max=n_max_m,
        pixelstorlek=cell_m,
        epsg=3011,
        nodata=float("nan"),
    )
    skriv_komprimerad_cog(
        kontext.utmapp / "ljudniva_max_dba.tif",
        raster_lmax,
        x_min=e_min_m,
        y_max=n_max_m,
        pixelstorlek=cell_m,
        epsg=3011,
        nodata=float("nan"),
    )
    skriv_komprimerad_cog(
        kontext.utmapp / "flagga_mask.tif",
        raster_flagga,
        x_min=e_min_m,
        y_max=n_max_m,
        pixelstorlek=cell_m,
        epsg=3011,
        nodata=_FLAGGA_NODATA_UINT8,
    )

    fasad_avrundade: list[tuple[float | None, float | None, float | None]] = []
    tyst_indata: list[FasadPunktNiva] = []
    for idx_f, meta in enumerate(fasad_meta):
        laeq_val = float(fasad_laeq[idx_f])
        laeq_json = round(laeq_val, 4) if math.isfinite(laeq_val) else None
        lmin_val = float(fasad_lmin[idx_f])
        lmin_json = round(lmin_val, 4) if math.isfinite(lmin_val) else None
        lmax_val = float(fasad_lmax[idx_f])
        lmax_json = round(lmax_val, 4) if math.isfinite(lmax_val) else None
        fasad_avrundade.append((laeq_json, lmin_json, lmax_json))
        tyst_indata.append(
            FasadPunktNiva(
                byggnad_id=meta.byggnad_id,
                vaning=meta.vaning,
                laeq_24h_dba=laeq_json,
                lafmax_dba=None,
            )
        )
    tyst_sida_sam, tyst_per_vaning = sammanstall_tyst_sida(tyst_indata)

    fasad_features: list[dict[str, Any]] = []
    for meta, pt, (laeq_json, lmin_json, lmax_json), b_metod in zip(
        fasad_meta,
        fasad_skiss_pts,
        fasad_avrundade,
        berakningsmetod_per_punkt,
        strict=True,
    ):
        fasad_features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [round(meta.e_m, 4), round(meta.n_m, 4)],
                },
                "properties": {
                    "fasadpunkt_id": meta.fasadpunkt_id,
                    "byggnad_id": meta.byggnad_id,
                    "vaning": meta.vaning,
                    "hojd_over_mark_m": round(meta.hojd_over_mark_m, 4),
                    "z_rh2000_m": round(meta.z_rh2000_m, 4),
                    "fasadnormal_deg": (
                        round(float(pt.fasadnormal_deg), 4)
                        if pt.fasadnormal_deg is not None
                        else None
                    ),
                    "laeq_24h_dba": laeq_json,
                    "ljudniva_min_dba": lmin_json,
                    "ljudniva_max_dba": lmax_json,
                    "lafmax_dba": None,
                    "felgrans_db": None,
                    "over_55_dba": bool(laeq_json is not None and laeq_json > RIKTVARDE_LAG_DBA),
                    "over_60_dba": bool(laeq_json is not None and laeq_json > RIKTVARDE_HOG_DBA),
                    "har_tyst_sida_vaning": bool(
                        tyst_per_vaning.get((meta.byggnad_id, meta.vaning), False)
                    ),
                    "flaggor": int(pt.flaggor),
                    "topp_kallor": _serialisera_topp_kallor(pt.topp_kallor),
                    "berakningsmetod": b_metod,
                },
            }
        )

    fasad_fc: dict[str, Any] = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3011"}},
        "properties": {
            "format": FORMAT_BULLER_K21,
            "epsg": 3011,
            "hojdsystem": "RH 2000",
            "nord2000_konform": NORD2000_KONFORM,
            "metodstatus": METODSTATUS,
            "rapport_sparrad": RAPPORT_SPARRAD,
            "markning": SKISSMARKNING_K21,
            "metod": metod,
        },
        "features": fasad_features,
    }
    (kontext.utmapp / "fasad_buller.geojson").write_text(
        json.dumps(fasad_fc, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    raster_stat = _statistik_db(np.asarray(raster_laeq, dtype=np.float64).ravel())
    fasad_stat = _statistik_db(
        np.asarray(
            [np.nan if v[0] is None else v[0] for v in fasad_avrundade], dtype=np.float64
        )
    )
    unika_varningar = list(dict.fromkeys(varningar))

    sammanfattning: dict[str, Any] = {
        "format": FORMAT_BULLER_K21,
        "losare": namn,
        "metod": metod,
        "version": version,
        "koordinatsystem": "EPSG:3011",
        "hojdsystem": "RH 2000",
        "nord2000_konform": NORD2000_KONFORM,
        "metodstatus": METODSTATUS,
        "rapport_sparrad": RAPPORT_SPARRAD,
        "markning": SKISSMARKNING_K21,
        "skissvarning": SKISSVARNING,
        "karna": {
            "namn": karna_namn,
            "version": karna_version,
            "nord2000_konform": NORD2000_KONFORM,
            "enhet": str(p["enhet"]),
            "berakningsplats": "cpu_f64",
        },
        "laeq_max_dba": raster_stat["max"],
        "laeq_medel_dba": raster_stat["medel"],
        "laeq_energimedel_dba": raster_stat["energimedel"],
        "laeq_min_dba": raster_stat["min"],
        "andel_over_55_dba_pct": raster_stat["over_55_pct"],
        "andel_over_60_dba_pct": raster_stat["over_60_pct"],
        "antal_fasadpunkter": n_fasad_m,
        "fasad_laeq_max_dba": fasad_stat["max"],
        "fasad_laeq_medel_dba": fasad_stat["medel"],
        "fasad_lafmax_max_dba": None,
        "fasad_andel_over_55_dba_pct": fasad_stat["over_55_pct"] if n_fasad_m > 0 else None,
        "fasad_andel_over_60_dba_pct": fasad_stat["over_60_pct"] if n_fasad_m > 0 else None,
        "tyst_sida": tyst_sida_sam,
        "lafmax_notering": (
            "LAFmax beräknas inte i 3-bands snabbskiss (buller.skiss/buller.hybrid); None."
        ),
        "mottagarhojd_m": mottagarhojd_m,
        "raster_cell_m": cell_m,
        "reflexordning": int(p["reflexordning"]),
        "antal_giltiga_rasterceller": int(np.count_nonzero(np.isfinite(raster_laeq))),
        "antal_maskade_byggnadsceller": int(np.count_nonzero(byggnad_mask)),
        "antal_vagsegment": len(p["vagsegment"]),
        "antal_kallsegment": len(aktiva_kallor),
        "antal_banor": antal_banor,
        "antal_byggnader": len(byggnads_poster),
        "antal_bullerskarmar": len(skarm_hinder),
        "antal_baslinje_reservbanor": reserv_antal,
        "garanterad_klustringsfelgrans_max_db": None,
        "vaxel_avklippt": bool(urval.avklippt),
        "antal_overblivna": int(urval.antal_overblivna),
        "antal_flaggade_fasadpunkter": int(urval.antal_flaggade),
        "antal_nord2000_omraknade": antal_nord2000_omraknade,
        "fasad_kalla": fasad_kalla,
        "varningar": unika_varningar,
    }
    (kontext.utmapp / "buller_sammanfattning.json").write_text(
        json.dumps(sammanfattning, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    matvarden: dict[str, Any] = {
        "laeq_max_dba": raster_stat["max"],
        "laeq_medel_dba": raster_stat["medel"],
        "laeq_energimedel_dba": raster_stat["energimedel"],
        "andel_over_55_dba_pct": raster_stat["over_55_pct"],
        "andel_over_60_dba_pct": raster_stat["over_60_pct"],
        "antal_fasadpunkter": n_fasad_m,
        "fasad_laeq_max_dba": fasad_stat["max"],
        "fasad_lafmax_max_dba": None,
        "metod": metod,
        "nord2000_konform": NORD2000_KONFORM,
        "metodstatus": METODSTATUS,
        "rapport_sparrad": RAPPORT_SPARRAD,
        "karna_namn": karna_namn,
        "karna_version": karna_version,
        "enhet": str(p["enhet"]),
        "berakningsplats": "cpu_f64",
        "mottagarhojd_m": mottagarhojd_m,
        "raster_cell_m": cell_m,
        "antal_giltiga_rasterceller": int(np.count_nonzero(np.isfinite(raster_laeq))),
        "antal_maskade_byggnadsceller": int(np.count_nonzero(byggnad_mask)),
        "antal_vagsegment": len(p["vagsegment"]),
        "antal_kallsegment": len(aktiva_kallor),
        "antal_byggnader": len(byggnads_poster),
        "antal_bullerskarmar": len(skarm_hinder),
        "antal_baslinje_reservbanor": reserv_antal,
        "garanterad_klustringsfelgrans_max_db": None,
        "vaxel_avklippt": bool(urval.avklippt),
        "antal_overblivna": int(urval.antal_overblivna),
        "antal_flaggade_fasadpunkter": int(urval.antal_flaggade),
        "antal_nord2000_omraknade": antal_nord2000_omraknade,
    }
    return LosarUtdata(
        filer={
            "ekvivalent_ljudniva": "ekvivalent_ljudniva_dba.tif",
            "ljudniva_min": "ljudniva_min_dba.tif",
            "ljudniva_max": "ljudniva_max_dba.tif",
            "flagga_mask": "flagga_mask.tif",
            "fasad_buller": "fasad_buller.geojson",
            "buller_sammanfattning": "buller_sammanfattning.json",
        },
        matvarden=matvarden,
        varningar=tuple(unika_varningar),
    )


class BullerSkiss(Analyslosare):
    """K21-skisslösare `buller.skiss` (snabb 3-bands 2.5D-skiss med osäkerhetsintervall)."""

    namn: ClassVar[str] = "buller.skiss"
    doman: ClassVar[str] = "buller"
    version: ClassVar[str] = "1"
    beskrivning: ClassVar[str] = (
        "Snabb 3-bands 2.5D-skisslösare för vägtrafikbuller (LAeq,24h i dB(A)) med monotont "
        "osäkerhetsintervall [L_min, L_max], bitmaskflaggor och källfördelning. "
        "NORD2000_KONFORM = False."
    )
    indataroller: ClassVar[tuple[str, ...]] = ()
    valfria_indataroller: ClassVar[tuple[str, ...]] = ()
    utdataroller: ClassVar[tuple[str, ...]] = (
        "ekvivalent_ljudniva",
        "ljudniva_min",
        "ljudniva_max",
        "flagga_mask",
        "fasad_buller",
        "buller_sammanfattning",
    )

    def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
        return _validera_gemensamma_skiss_parametrar(
            parametrar, self.namn, standard_karna="skiss"
        )

    def paverkansradie_m(self, parametrar: Mapping[str, Any]) -> float | None:
        return None

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        p = self.validera_parametrar(kontext.parametrar)
        return _kor_skiss_eller_hybrid(
            self.namn,
            self.version,
            "skiss",
            kontext,
            p,
            kor_nord2000_pa_flaggade=False,
        )


class BullerHybrid(Analyslosare):
    """K21-hybridlösare `buller.hybrid`: `buller.skiss`-raster + Nord2000 på flaggade fasader."""

    namn: ClassVar[str] = "buller.hybrid"
    doman: ClassVar[str] = "buller"
    version: ClassVar[str] = "1"
    beskrivning: ClassVar[str] = (
        "Flernivå-bullerlösare (LAeq,24h i dB(A)): kombinerar snabb 3-bands 2.5D-skiss "
        "med punktvis Nord2000-omräkning (oktav- eller fulläge) på flaggade K11-fasadpunkter "
        "ur buller.vaxel. NORD2000_KONFORM = False."
    )
    indataroller: ClassVar[tuple[str, ...]] = ()
    valfria_indataroller: ClassVar[tuple[str, ...]] = ()
    utdataroller: ClassVar[tuple[str, ...]] = (
        "ekvivalent_ljudniva",
        "ljudniva_min",
        "ljudniva_max",
        "flagga_mask",
        "fasad_buller",
        "buller_sammanfattning",
    )

    def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
        return _validera_gemensamma_skiss_parametrar(
            parametrar, self.namn, standard_karna="nord2000"
        )

    def paverkansradie_m(self, parametrar: Mapping[str, Any]) -> float | None:
        return None

    def kor(self, kontext: LosarKontext) -> LosarUtdata:
        p = self.validera_parametrar(kontext.parametrar)
        return _kor_skiss_eller_hybrid(
            self.namn,
            self.version,
            "hybrid",
            kontext,
            p,
            kor_nord2000_pa_flaggade=True,
        )
