# ruff: noqa: E501
"""Vattenytor ur baskartans strandlinjer: kanaler och sjöar som en plan yta på en känd nivå.

Kommunens höjdmodell (Göteborg 2022) innehåller bottnen i kanaler (Rosenlundskanalen ned till -7 m RH 2000).
Räknar skyfallet på den fylls kanalen med regnvatten som en grop. Här läses strandlinjerna (hydrografi_l,
typ Strandlinje, PolylineZ med z = vattenytans nivå) och markmodellen får en plan vattenyta:

1. Varje cell får närmaste strandlinjepunkts nivå (linjen förtätas så att nivån interpoleras längs den).
2. Celler vars markhöjd ligger minst `marginal_m` under den nivån är kandidater.
3. Fyllning från strandlinjen: bara kandidatområden (4-sammanhängande, även över rutgränser när flera
   rutor beräknas tillsammans via `vattenytor_for_rutor`) som har en cell högst `max_avstand_m`
   från en strandlinje blir vatten. En sänka på land som inte når någon strandlinje fylls inte.
4. Varje sammanhängande vattenyta får en gemensam plan nivå (global median av strandlinjens z längs
   hela ytans strand, i RH 2000), och markslaget sätts till vatten (8).

Lösaren (K1/K6) har inget randvillkor för fast vattennivå eller utlopp: ytan är en plan yta med markslag 8, och
manifestet anmärker det.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

from kommuner.filpaket import vsizip, zip_medlemmar
from kommuner.konfig import BroarKonfig, VattenKonfig
from kommuner.wfs import KommunKallaFel
from markmodell.hinder_oppningar import Oppning, _distans_till_segment, _punkter_i_polygon
from markmodell.rutnat import Ruta

Linje = NDArray[np.float64]  # (n, 3): E, N (EPSG:3011), z (RH 2000)

_LOGG = logging.getLogger(__name__)

# Trösklar för rimlighetskontroll av vattenkomponenter (P1-7).
STANDARD_MAX_OVERHOJD_OVER_OMGIVNING_M = 15.0
"""Om en föreslagen vattenyta ligger mer än så här många meter ÖVER omgivande torr mark (median)
avvisas komponenten som ett uppenbart felaktigt z-värde i strandlinjen. Giltiga bergsdammar ligger
i eller under omgivande marknivå och berörs inte."""

_MAX_OVERHOJD_UTAN_OMGIVNING_M = 50.0
"""Fallback-gräns när en komponent täcker hela rutan och saknar torr omgivning."""

_HOG_VATTENNIVA_LOGG_M = 20.0
"""Komponenter med godkänd nivå >= denna höjd (RH 2000) loggas separat för spårbarhet."""

STANDARD_RECIPIENT_MIN_YTA_M2 = 2_500.0
"""Minsta sammanhängande yta (m²) för att en sluten vattenyta utan rand- eller huvudvattendragsstöd ska räknas som öppen recipient."""

STANDARD_MAX_SPILLED_DJUP_M = 10.0
"""Tröskel (m) för geometriskt överrinningsskydd: en komponent som sjunker > 10 m under sin strandlinjenivå
samtidigt som strandlinjestödet är orimligt litet (eller innehåller celler > 5 m över sin egen nivå via
Voronoi-skarv mellan högt och lågt vatten) avvisas som läckande höjd-damm även utan NMD."""

STANDARD_MIN_NMD_VATTEN_ANDEL_STOR = 0.05
"""Minsta andel NMD-vattenceller (kod 61/62) i stora vattenkomponenter (>= recipient_min_yta_m2 och >= 100
giltiga NMD-celler), för att hindra att en enstaka damm med ett par NMD-vattenpixlar översvämmar omgivande
skogs- eller grässluttning."""


def komplettera_nmd_recipienter(
    slag_grund: NDArray[np.uint8] | None,
    rec_mask: NDArray[np.bool_] | None,
    *,
    ruta: Ruta,
    recipient_min_yta_m2: float = STANDARD_RECIPIENT_MIN_YTA_M2,
    ytter_bbox_3011: tuple[float, float, float, float] | None = None,
) -> NDArray[np.bool_] | None:
    """Kompletterar `recipient_mask` över samlad vattenmask (`strandlinjer | NMD-vatten`).

    Stora öppna vattendrag/hav ur NMD (`markslag == 8`, t.ex. Göta älv) som inte täcktes av
    baskartans strandlinjekluster klassas som öppna recipienter (`HAV_NOD_ID`) när komponenten
    ansluter till befintlig recipient, har yta >= `recipient_min_yta_m2` eller når domänens
    ytterrand. Isolerade smådammar (< 2 500 m²) förblir stängda (`False`).
    """
    from scipy.ndimage import label as nd_label

    from markmodell.hinder_oppningar import VATTEN

    if slag_grund is None:
        return rec_mask
    vatten_mask = np.asarray(slag_grund == VATTEN, dtype=bool)
    if not bool(np.any(vatten_mask)):
        return rec_mask

    ut_rec = (
        np.array(rec_mask, dtype=bool, copy=True)
        if rec_mask is not None
        else np.zeros(vatten_mask.shape, dtype=bool)
    )
    etiketter, antal = nd_label(vatten_mask)
    if antal == 0:
        return ut_rec

    px = float(ruta.upplosning_m)
    min_celler = max(1, int(math.ceil(float(recipient_min_yta_m2) / (px * px))))
    storlekar = np.bincount(etiketter.ravel(), minlength=antal + 1)

    godkanda = np.zeros(antal + 1, dtype=bool)
    godkanda[1:] = storlekar[1:] >= min_celler

    if bool(np.any(ut_rec)):
        traff_ids = np.unique(etiketter[ut_rec & vatten_mask])
        godkanda[traff_ids[traff_ids > 0]] = True

    if ytter_bbox_3011 is not None and vatten_mask.shape[0] > 0 and vatten_mask.shape[1] > 0:
        e0, n0, e1, n1 = ruta.yttre_bbox
        ye0, yn0, ye1, yn1 = ytter_bbox_3011
        tol = 1.5 * px
        if e0 <= ye0 + tol:
            ids = np.unique(etiketter[:, 0])
            godkanda[ids[ids > 0]] = True
        if e1 >= ye1 - tol:
            ids = np.unique(etiketter[:, -1])
            godkanda[ids[ids > 0]] = True
        if n0 <= yn0 + tol:
            ids = np.unique(etiketter[-1, :])
            godkanda[ids[ids > 0]] = True
        if n1 >= yn1 - tol:
            ids = np.unique(etiketter[0, :])
            godkanda[ids[ids > 0]] = True

    ut_rec |= godkanda[etiketter]
    return ut_rec


@dataclass(frozen=True)
class VattenKomponentDiagnos:
    """Per-komponent-diagnostik från `vattenytor_for_rutor` (RH 2000)."""

    komponent_id: int
    antal_celler: int
    yta_m2: float
    niva_median_m: float
    strand_z_min_m: float
    strand_z_max_m: float
    antal_strandceller: int
    komponent_z_min_m: float
    komponent_z_max_m: float
    omgivning_z_median_m: float | None
    overhojd_over_omgivning_m: float | None
    status: Literal["godkand", "avvisad_outlier", "avvisad_land"]
    skal: str = ""
    ar_recipient: bool = False


@dataclass(frozen=True)
class BroSpan:
    """Vattenkorsande brospann ur baskartan för obruten kanal och automatisk `Oppning`."""

    linje: tuple[tuple[float, float], ...]
    bredd_m: float
    fotavtryck_xy: tuple[tuple[float, float], ...]
    kalla_id: str = ""


_NMD_EXPLOATERAD_KODER = (51, 52, 53)
_NMD_VATTEN_KODER = (61, 62)


def las_barriarlinjer(
    paket: Sequence[Path],
    vatten: VattenKonfig,
    *,
    bbox_publicering: tuple[float, float, float, float],
    epsg_publicering: int,
) -> list[Linje]:
    """Läser kaj- och strandbarriärlinjer (2D eller 3D) ur baskartan i EPSG:3011 för att hindra vattenläckage in på land."""
    if not vatten.barriar_monster:
        return []
    import pyogrio
    from pyproj import Transformer

    monster = re.compile(vatten.lager_monster)
    barriar_re = re.compile(vatten.barriar_monster)
    tr = Transformer.from_crs(epsg_publicering, 3011, always_xy=True)
    linjer: list[Linje] = []
    for p in paket:
        hittat_i_paket = False
        for andelse in (".gpkg", ".shp"):
            for m in zip_medlemmar(p, (andelse,)):
                sokv = vsizip(p, m)
                if andelse == ".gpkg":
                    lager: list[str | None] = [
                        str(r[0]) for r in pyogrio.list_layers(sokv) if monster.search(str(r[0]))
                    ]
                else:
                    lager = [None] if monster.search(Path(m).stem) else []
                for lg in lager:
                    hittat_i_paket = True
                    kw: dict[str, Any] = {"bbox": bbox_publicering, "columns": [vatten.objekt_falt]}
                    gdf = pyogrio.read_dataframe(sokv, layer=lg, **kw) if lg else pyogrio.read_dataframe(sokv, **kw)
                    if vatten.objekt_falt not in gdf.columns:
                        continue
                    varden = gdf[vatten.objekt_falt].astype(str)
                    valda = varden.map(lambda x: bool(barriar_re.search(x)))
                    for g in gdf.geometry[valda.to_numpy()]:
                        if g is None or g.is_empty:
                            continue
                        for d in (list(g.geoms) if hasattr(g, "geoms") else [g]):
                            if d.geom_type not in ("LineString", "LinearRing"):
                                continue
                            c = np.asarray(d.coords, dtype=np.float64)
                            if len(c) < 2:
                                continue
                            e, n = tr.transform(c[:, 0], c[:, 1])
                            z_col = c[:, 2] if c.shape[1] > 2 else np.zeros(len(c), dtype=np.float64)
                            linjer.append(np.column_stack([e, n, z_col]))
            if hittat_i_paket:
                break
    return linjer


def _rasterisera_barriar(linjer: Sequence[Linje], ruta: Ruta) -> NDArray[np.bool_]:
    """Rasteriserar barriärlinjer (kajkant/strandlinje) 4-sammanhängande på rutans rutnät."""
    from markmodell.brytlinjer import _supercover_segment

    rader, kol = ruta.form_rc
    mask = np.zeros((rader, kol), dtype=bool)
    if not linjer:
        return mask
    e0, n0, e1, n1 = ruta.yttre_bbox
    px = float(ruta.upplosning_m)
    for arr in linjer:
        if len(arr) < 2:
            continue
        if (
            float(np.max(arr[:, 0])) < e0 - px
            or float(np.min(arr[:, 0])) > e1 + px
            or float(np.max(arr[:, 1])) < n0 - px
            or float(np.min(arr[:, 1])) > n1 + px
        ):
            continue
        for i in range(len(arr) - 1):
            x0, y0 = float(arr[i, 0]), float(arr[i, 1])
            x1, y1 = float(arr[i + 1, 0]), float(arr[i + 1, 1])
            if not (math.isfinite(x0) and math.isfinite(y0) and math.isfinite(x1) and math.isfinite(y1)):
                continue
            for rr, cc in _supercover_segment(x0, y0, x1, y1, ruta):
                if 0 <= rr < rader and 0 <= cc < kol:
                    mask[rr, cc] = True
    return mask


def _las_linjer_och_polygoner(
    paket: Sequence[Path],
    *,
    lager_monster: str,
    objekt_falt: str,
    objekt_monster: str,
    bbox_publicering: tuple[float, float, float, float],
    epsg_publicering: int,
    huvud_monster: str = "",
    kaj_monster: str = "",
    kaj_ut: list[Linje] | None = None,
) -> tuple[list[tuple[Any, str, str]], list[Linje]]:
    """Läser vektorobjekt (2D/3D) ur baskartan i EPSG:3011."""
    import pyogrio
    from pyproj import Transformer
    from shapely.geometry import LineString, Polygon

    monster = re.compile(lager_monster)
    obj_re = re.compile(objekt_monster)
    huvud_re = re.compile(huvud_monster) if huvud_monster else None
    kaj_re = re.compile(kaj_monster) if kaj_monster else None
    tr = Transformer.from_crs(epsg_publicering, 3011, always_xy=True)
    poster: list[tuple[Any, str, str]] = []
    huvud_linjer: list[Linje] = []

    for p in paket:
        hittat_i_paket = False
        for andelse in (".gpkg", ".shp"):
            for m in zip_medlemmar(p, (andelse,)):
                sokv = vsizip(p, m)
                if andelse == ".gpkg":
                    lager: list[str | None] = [
                        str(r[0]) for r in pyogrio.list_layers(sokv) if monster.search(str(r[0]))
                    ]
                else:
                    lager = [None] if monster.search(Path(m).stem) else []
                for lg in lager:
                    hittat_i_paket = True
                    gdf = (
                        pyogrio.read_dataframe(sokv, layer=lg, bbox=bbox_publicering)
                        if lg
                        else pyogrio.read_dataframe(sokv, bbox=bbox_publicering)
                    )
                    if objekt_falt not in gdf.columns:
                        continue
                    varden = gdf[objekt_falt].astype(str)
                    valda = varden.map(lambda x: bool(obj_re.search(x)))
                    mask_np = valda.to_numpy()
                    id_kol = "idnr" if "idnr" in gdf.columns else None
                    id_lista: Sequence[Any] = (
                        gdf[id_kol][mask_np].tolist()
                        if id_kol is not None
                        else [None] * int(np.count_nonzero(mask_np))
                    )
                    for idx_rad, (g, typ_val, raw_kid) in enumerate(
                        zip(gdf.geometry[mask_np], varden[mask_np], id_lista, strict=True)
                    ):
                        if g is None or g.is_empty:
                            continue
                        if (
                            id_kol is not None
                            and raw_kid is not None
                            and not (isinstance(raw_kid, float) and math.isnan(raw_kid))
                        ):
                            kid = str(raw_kid)
                        else:
                            kid = str(idx_rad)
                        delar = list(g.geoms) if hasattr(g, "geoms") else [g]
                        for d in delar:
                            if d.geom_type in ("Polygon",):
                                ext = np.asarray(d.exterior.coords, dtype=np.float64)
                                if len(ext) < 3:
                                    continue
                                e, n = tr.transform(ext[:, 0], ext[:, 1])
                                geom_3011 = Polygon(np.column_stack([e, n]))
                                if not geom_3011.is_valid:
                                    geom_3011 = geom_3011.buffer(0)
                                poster.append((geom_3011, str(typ_val), kid))
                            elif d.geom_type in ("LineString", "LinearRing"):
                                c = np.asarray(d.coords, dtype=np.float64)
                                if len(c) < 2:
                                    continue
                                e, n = tr.transform(c[:, 0], c[:, 1])
                                z_col = c[:, 2] if c.shape[1] > 2 else np.zeros(len(c), dtype=np.float64)
                                arr_3d = np.column_stack([e, n, z_col])
                                sluten = (
                                    len(e) >= 4
                                    and math.hypot(float(e[0] - e[-1]), float(n[0] - n[-1])) <= 1e-3
                                )
                                if sluten or d.geom_type == "LinearRing":
                                    geom_3011 = Polygon(np.column_stack([e, n]))
                                    if not geom_3011.is_valid:
                                        geom_3011 = geom_3011.buffer(0)
                                else:
                                    geom_3011 = LineString(np.column_stack([e, n]))
                                poster.append((geom_3011, str(typ_val), kid))
                                if huvud_re is not None and huvud_re.search(str(typ_val)):
                                    huvud_linjer.append(arr_3d)
                                elif kaj_ut is not None and kaj_re is not None and kaj_re.search(str(typ_val)):
                                    kaj_ut.append(arr_3d)
            if hittat_i_paket:
                break
    return poster, huvud_linjer


def _bestam_bro_spann_linje(
    poly: Any,
    hydro_linjer: Sequence[NDArray[np.float64]],
    *,
    min_bredd_m: float,
    max_spann_m: float,
    forlang_m: float,
) -> tuple[tuple[tuple[float, float], ...], float] | None:
    """Härleder kanalens passeringslinje och bredd över ett brofotavtryck."""
    rect = poly.minimum_rotated_rectangle
    if rect is None or rect.is_empty or rect.geom_type != "Polygon":
        return None
    coords = np.asarray(rect.exterior.coords, dtype=np.float64)
    if len(coords) < 4:
        return None
    c0, c1, c2, c3 = coords[0], coords[1], coords[2], coords[3]
    v_a = c1 - c0
    v_b = c2 - c1
    len_a = float(math.hypot(v_a[0], v_a[1]))
    len_b = float(math.hypot(v_b[0], v_b[1]))
    if len_a <= 1e-6 or len_b <= 1e-6:
        return None

    mid_a0 = 0.5 * (c0 + c3)
    mid_a1 = 0.5 * (c1 + c2)
    mid_b0 = 0.5 * (c0 + c1)
    mid_b1 = 0.5 * (c3 + c2)
    u_a = v_a / len_a
    u_b = v_b / len_b

    # Poängsätt vilket axelpar (A eller B) som går längs närliggande vattendrag/strandlinjer.
    poang_a = 0.0
    poang_b = 0.0
    for h_arr in hydro_linjer:
        if len(h_arr) < 2:
            continue
        diffs = h_arr[1:, :2] - h_arr[:-1, :2]
        seg_len = np.hypot(diffs[:, 0], diffs[:, 1])
        ok = seg_len > 1e-6
        if not np.any(ok):
            continue
        unit = diffs[ok] / seg_len[ok, None]
        w = seg_len[ok]
        poang_a += float(np.sum(np.abs(unit @ u_a) * w))
        poang_b += float(np.sum(np.abs(unit @ u_b) * w))

    kand_a_ok = len_a <= max_spann_m
    kand_b_ok = len_b <= max_spann_m
    if not kand_a_ok and not kand_b_ok:
        return None

    if kand_a_ok and not kand_b_ok:
        val_a = True
    elif kand_b_ok and not kand_a_ok:
        val_a = False
    elif abs(poang_a - poang_b) > 1e-6:
        val_a = poang_a >= poang_b
    else:
        val_a = len_a <= len_b

    if val_a:
        u_vec = u_a
        v_vec = u_b
        p0_bas = mid_a0
        p1_bas = mid_a1
        len_u = len_a
        len_perp = len_b
    else:
        u_vec = u_b
        v_vec = u_a
        p0_bas = mid_b0
        p1_bas = mid_b1
        len_u = len_b
        len_perp = len_a

    # Begränsa spannbredden till verklig kanalbredd mellan bankar när banklinjer finns på båda sidor.
    mid_xy = 0.5 * (p0_bas + p1_bas)
    v_neg: list[float] = []
    v_pos: list[float] = []
    min_bank_halv = 0.5 * float(min_bredd_m)
    for h_arr in hydro_linjer:
        if len(h_arr) < 2:
            continue
        diffs = h_arr[1:, :2] - h_arr[:-1, :2]
        seg_len = np.hypot(diffs[:, 0], diffs[:, 1])
        ok = seg_len > 1e-6
        if not np.any(ok):
            continue
        unit = diffs[ok] / seg_len[ok, None]
        # Bara segment som löper ungefär längs kanalen (undvik ändavslut som korsar kanalen).
        langsg = np.abs(unit @ u_vec) >= 0.45
        if not np.any(langsg):
            continue
        seg_mid = 0.5 * (h_arr[1:, :2] + h_arr[:-1, :2])[ok][langsg]
        rel = seg_mid - mid_xy
        u_p = rel @ u_vec
        v_p = rel @ v_vec
        nara = (np.abs(u_p) <= 0.5 * len_u + 10.0) & (np.abs(v_p) <= 0.5 * len_perp + 2.0)
        if not np.any(nara):
            continue
        for vv in v_p[nara].tolist():
            if vv <= -min_bank_halv:
                v_neg.append(float(vv))
            elif vv >= min_bank_halv:
                v_pos.append(float(vv))

    if v_neg and v_pos:
        vn = max(v_neg)
        vp = min(v_pos)
        kanal_bredd = vp - vn
        v_shift = 0.5 * (vn + vp)
        bredd = max(float(min_bredd_m), min(len_perp, kanal_bredd))
        p0 = p0_bas - u_vec * forlang_m + v_vec * v_shift
        p1 = p1_bas + u_vec * forlang_m + v_vec * v_shift
    else:
        p0 = p0_bas - u_vec * forlang_m
        p1 = p1_bas + u_vec * forlang_m
        bredd = max(float(min_bredd_m), len_perp)

    linje = ((float(p0[0]), float(p0[1])), (float(p1[0]), float(p1[1])))
    return linje, bredd


def las_broar_och_kaj(
    paket: Sequence[Path],
    broar: BroarKonfig,
    *,
    bbox_publicering: tuple[float, float, float, float],
    epsg_publicering: int,
) -> tuple[list[BroSpan], list[Linje], list[Linje], list[str]]:
    """Läser vattenkorsande broar (filtrerar bort torra landviadukter), huvudvattendrag och kajkopplingar."""
    from shapely.geometry import LineString
    from shapely.strtree import STRtree

    varn: list[str] = []
    kaj_linjer: list[Linje] = []
    hydro_poster, huvud_linjer = _las_linjer_och_polygoner(
        paket,
        lager_monster=broar.vatten_lager_monster,
        objekt_falt=broar.objekt_falt,
        objekt_monster=broar.vatten_objekt_monster,
        bbox_publicering=bbox_publicering,
        epsg_publicering=epsg_publicering,
        huvud_monster=broar.huvudvattendrag_monster,
        kaj_monster=broar.kaj_koppling_monster,
        kaj_ut=kaj_linjer,
    )
    if not hydro_poster:
        return [], huvud_linjer, kaj_linjer, varn

    bro_poster, _ = _las_linjer_och_polygoner(
        paket,
        lager_monster=broar.lager_monster,
        objekt_falt=broar.objekt_falt,
        objekt_monster=broar.objekt_monster,
        bbox_publicering=bbox_publicering,
        epsg_publicering=epsg_publicering,
    )
    if not bro_poster:
        return [], huvud_linjer, kaj_linjer, varn

    hydro_geoms = [g for g, _, _ in hydro_poster]
    hydro_tree = STRtree(hydro_geoms)
    forlang_m = max(1.0, 0.5 * float(broar.vatten_avstand_m))
    span_lista: list[BroSpan] = []

    for geom, _typ_val, kid in bro_poster:
        if geom.geom_type == "LineString":
            poly = geom.buffer(max(1.0, 0.5 * float(broar.min_bredd_m)))
        else:
            poly = geom
        if poly.is_empty or poly.geom_type != "Polygon":
            continue

        nara_idx = hydro_tree.query(poly.buffer(float(broar.vatten_avstand_m)))
        if len(nara_idx) == 0:
            continue
        min_d = min(float(poly.distance(hydro_geoms[int(i)])) for i in nara_idx)
        if min_d > float(broar.vatten_avstand_m):
            continue

        nara_linjer: list[NDArray[np.float64]] = []
        sokruta = poly.buffer(float(broar.vatten_avstand_m) + float(broar.max_spann_m))
        for i in hydro_tree.query(sokruta):
            hg = hydro_geoms[int(i)]
            if isinstance(hg, LineString):
                nara_linjer.append(np.asarray(hg.coords, dtype=np.float64))
            elif hasattr(hg, "exterior"):
                nara_linjer.append(np.asarray(hg.exterior.coords, dtype=np.float64))

        spann = _bestam_bro_spann_linje(
            poly,
            nara_linjer,
            min_bredd_m=float(broar.min_bredd_m),
            max_spann_m=float(broar.max_spann_m),
            forlang_m=forlang_m,
        )
        if spann is None:
            continue
        linje, bredd_m = spann
        fotavtryck = tuple((float(x), float(y)) for x, y in poly.exterior.coords)
        span_lista.append(
            BroSpan(
                linje=linje,
                bredd_m=bredd_m,
                fotavtryck_xy=fotavtryck,
                kalla_id=kid,
            )
        )

    if span_lista:
        _LOGG.info(
            "Broar: %d vattenkorsande brospann valda (av %d broobjekt), %d huvudvattendragslinjer, %d kajlinjer.",
            len(span_lista),
            len(bro_poster),
            len(huvud_linjer),
            len(kaj_linjer),
        )
    return span_lista, huvud_linjer, kaj_linjer, varn


def las_broar(
    paket: Sequence[Path],
    broar: BroarKonfig,
    *,
    bbox_publicering: tuple[float, float, float, float],
    epsg_publicering: int,
) -> tuple[list[BroSpan], list[Linje], list[str]]:
    """Läser vattenkorsande broar ur baskartan (filtrerar bort torra landviadukter) och huvudvattendrag."""
    span_lista, huvud_linjer, _kaj_linjer, varn = las_broar_och_kaj(
        paket,
        broar,
        bbox_publicering=bbox_publicering,
        epsg_publicering=epsg_publicering,
    )
    return span_lista, huvud_linjer, varn


def _rasterisera_bro_fotavtryck(bro_span: Sequence[BroSpan], ruta: Ruta) -> NDArray[np.bool_]:
    """Rasteriserar broars fotavtryck på rutans rutnät för NMD-undantag."""
    rader, kol = ruta.form_rc
    mask = np.zeros((rader, kol), dtype=bool)
    if not bro_span:
        return mask
    e0, n0, e1, n1 = ruta.yttre_bbox
    e_vek, n_vek = ruta.cell_centra_en()
    px = float(ruta.upplosning_m)
    for span in bro_span:
        poly = span.fotavtryck_xy
        if len(poly) < 3:
            mask |= _rasterisera_bro_korridor(span, ruta)
            continue
        pe = [p[0] for p in poly]
        pn = [p[1] for p in poly]
        if max(pe) < e0 - px or min(pe) > e1 + px or max(pn) < n0 - px or min(pn) > n1 + px:
            continue
        k0 = max(0, int(math.floor((min(pe) - e0) / px)) - 1)
        k1 = min(kol, int(math.ceil((max(pe) - e0) / px)) + 1)
        r0 = max(0, int(math.floor((n1 - max(pn)) / px)) - 1)
        r1 = min(rader, int(math.ceil((n1 - min(pn)) / px)) + 1)
        if k1 <= k0 or r1 <= r0:
            continue
        sub_e, sub_n = np.meshgrid(e_vek[k0:k1], n_vek[r0:r1])
        mask[r0:r1, k0:k1] |= _punkter_i_polygon(sub_e, sub_n, poly)
    return mask


def _rasterisera_bro_korridor(span: BroSpan, ruta: Ruta) -> NDArray[np.bool_]:
    """Rasteriserar en enskild bros vattenpassage (4-sammanhängande supercover + halvbredd)."""
    from markmodell.brytlinjer import _supercover_segment

    rader, kol = ruta.form_rc
    mask = np.zeros((rader, kol), dtype=bool)
    if len(span.linje) < 2:
        return mask
    halv_b = 0.5 * float(span.bredd_m)
    le = [p[0] for p in span.linje]
    ln = [p[1] for p in span.linje]
    e0, n0, e1, n1 = ruta.yttre_bbox
    if (
        max(le) + halv_b < e0
        or min(le) - halv_b > e1
        or max(ln) + halv_b < n0
        or min(ln) - halv_b > n1
    ):
        return mask
    px = float(ruta.upplosning_m)
    k0 = max(0, int(math.floor((min(le) - halv_b - e0) / px)) - 1)
    k1 = min(kol, int(math.ceil((max(le) + halv_b - e0) / px)) + 1)
    r0 = max(0, int(math.floor((n1 - (max(ln) + halv_b)) / px)) - 1)
    r1 = min(rader, int(math.ceil((n1 - (min(ln) - halv_b)) / px)) + 1)
    if k1 <= k0 or r1 <= r0:
        return mask
    e_vek, n_vek = ruta.cell_centra_en()
    sub_e, sub_n = np.meshgrid(e_vek[k0:k1], n_vek[r0:r1])
    sub_m = np.zeros(sub_e.shape, dtype=bool)
    for i in range(len(span.linje) - 1):
        x0, y0 = span.linje[i]
        x1, y1 = span.linje[i + 1]
        sub_m |= _distans_till_segment(sub_e, sub_n, x0, y0, x1, y1) <= halv_b
        for rr, cc in _supercover_segment(x0, y0, x1, y1, ruta):
            if r0 <= rr < r1 and k0 <= cc < k1:
                sub_m[rr - r0, cc - k0] = True
    mask[r0:r1, k0:k1] = sub_m
    return mask


def skapa_bro_oppningar(
    bro_span: Sequence[BroSpan],
    rutor_och_vatten: Sequence[tuple[Ruta, NDArray[np.bool_], NDArray[np.float32]]],
) -> list[Oppning]:
    """Skapar automatiska `Oppning(typ='passage', kalla='baskarta_bro')` för vattenkorsande broar.

    Öppningens mittlinje och bredd härleds strikt ur den angränsande vattenfåran (`vmask`)
    under bron så att torra kajer och landfästen utanför vattenkanalen aldrig schaktas ned.
    """
    if not bro_span or not rutor_och_vatten:
        return []
    oppningar: list[Oppning] = []
    for span in bro_span:
        if len(span.linje) < 2:
            continue
        p0_arr = np.asarray(span.linje[0], dtype=np.float64)
        p1_arr = np.asarray(span.linje[-1], dtype=np.float64)
        diff = p1_arr - p0_arr
        langd = float(math.hypot(float(diff[0]), float(diff[1])))
        if langd <= 1e-6:
            continue
        u_vec = diff / langd
        v_vec = np.array([-u_vec[1], u_vec[0]], dtype=np.float64)
        mid = 0.5 * (p0_arr + p1_arr)

        px_ref = float(rutor_och_vatten[0][0].upplosning_m)
        marg = max(5.0, 0.5 * langd + 0.5 * float(span.bredd_m) + 3.0 * px_ref)
        b_e0, b_e1 = float(mid[0]) - marg, float(mid[0]) + marg
        b_n0, b_n1 = float(mid[1]) - marg, float(mid[1]) + marg

        vm_e: list[NDArray[np.float64]] = []
        vm_n: list[NDArray[np.float64]] = []
        vm_z: list[NDArray[np.float32]] = []
        dry_e: list[NDArray[np.float64]] = []
        dry_n: list[NDArray[np.float64]] = []
        for ruta, vmask, vniva in rutor_och_vatten:
            re0, rn0, re1, rn1 = ruta.yttre_bbox
            if re1 < b_e0 or re0 > b_e1 or rn1 < b_n0 or rn0 > b_n1:
                continue
            px = float(ruta.upplosning_m)
            px_ref = min(px_ref, px)
            rader, kol = ruta.form_rc
            k0 = max(0, int(math.floor((b_e0 - re0) / px)))
            k1 = min(kol, int(math.ceil((b_e1 - re0) / px)))
            r0 = max(0, int(math.floor((rn1 - b_n1) / px)))
            r1 = min(rader, int(math.ceil((rn1 - b_n0) / px)))
            if k1 <= k0 or r1 <= r0:
                continue
            e_vek, n_vek = ruta.cell_centra_en()
            sub_e, sub_n = np.meshgrid(e_vek[k0:k1], n_vek[r0:r1])
            sub_v = vmask[r0:r1, k0:k1]
            if np.any(sub_v):
                vals = vniva[r0:r1, k0:k1][sub_v]
                vals = vals[np.isfinite(vals)]
                if vals.size > 0:
                    vm_e.append(sub_e[sub_v])
                    vm_n.append(sub_n[sub_v])
                    vm_z.append(vals)
            sub_d = ~sub_v
            if np.any(sub_d):
                dry_e.append(sub_e[sub_d])
                dry_n.append(sub_n[sub_d])
        if not vm_e or not vm_z:
            continue
        botten = float(np.median(np.concatenate(vm_z).astype(np.float64)))
        if not math.isfinite(botten):
            continue

        ev = np.concatenate(vm_e)
        nv = np.concatenate(vm_n)
        uc = (ev - mid[0]) * u_vec[0] + (nv - mid[1]) * u_vec[1]
        vc = (ev - mid[0]) * v_vec[0] + (nv - mid[1]) * v_vec[1]

        # Kräv vattenkontakt på båda sidor av brospannet (sortera bort torra viadukter).
        u_halv_kand = 0.1 * langd if langd >= 4.0 * px_ref else 0.0
        if not (bool(np.any(uc <= -u_halv_kand)) and bool(np.any(uc >= u_halv_kand))):
            continue

        in_span = (np.abs(uc) <= 0.5 * langd) & (np.abs(vc) <= 0.5 * float(span.bredd_m) + px_ref)
        if not bool(np.any(in_span)):
            continue

        v_lo = float(np.min(vc[in_span]))
        v_hi = float(np.max(vc[in_span]))
        sl_0 = in_span & (uc <= -u_halv_kand)
        sl_1 = in_span & (uc >= u_halv_kand)
        sl_m = in_span & (np.abs(uc) <= 0.25 * langd)
        if bool(np.any(sl_0)) and bool(np.any(sl_1)):
            v_lo = max(v_lo, float(np.min(vc[sl_0])), float(np.min(vc[sl_1])))
            v_hi = min(v_hi, float(np.max(vc[sl_0])), float(np.max(vc[sl_1])))
        if bool(np.any(sl_m)):
            v_lo = max(v_lo, float(np.min(vc[sl_m])))
            v_hi = min(v_hi, float(np.max(vc[sl_m])))
        if v_hi < v_lo:
            v_mid = float(np.median(vc[in_span]))
            v_lo, v_hi = v_mid - 0.5 * px_ref, v_mid + 0.5 * px_ref
        v_mid = 0.5 * (v_lo + v_hi)

        # Korta ned ändarna om en spets når utanför vmask (undvik att rundade kapseländar skär torr kaj).
        u_lo, u_hi = -0.5 * langd, 0.5 * langd
        cl_pts = in_span & (np.abs(vc - v_mid) <= max(1.0, px_ref))
        if bool(np.any(cl_pts)):
            u_lo = max(u_lo, float(np.min(uc[cl_pts])))
            u_hi = min(u_hi, float(np.max(uc[cl_pts])))
        if u_hi - u_lo < px_ref:
            u_lo, u_hi = -0.5 * langd, 0.5 * langd

        c0 = mid + u_lo * u_vec + v_mid * v_vec
        c1 = mid + u_hi * u_vec + v_mid * v_vec
        bredd_opp = max(px_ref, min(float(span.bredd_m), v_hi - v_lo + px_ref))
        if dry_e:
            from markmodell.brytlinjer import _supercover_segment

            ed = np.concatenate(dry_e)
            nd = np.concatenate(dry_n)
            # Prova sidolägen i [v_lo, v_hi] och välj det som maximerar minsta avståndet till torr kaj.
            if v_hi - v_lo > 0.25 * px_ref:
                kand_v = list(np.linspace(v_lo, v_hi, 9))
                kand_v.append(v_mid)
                bast_d = -1.0
                bast_v = v_mid
                for kv in kand_v:
                    kc0 = mid + u_lo * u_vec + float(kv) * v_vec
                    kc1 = mid + u_hi * u_vec + float(kv) * v_vec
                    kd = float(np.min(_distans_till_segment(ed, nd, float(kc0[0]), float(kc0[1]), float(kc1[0]), float(kc1[1]))))
                    if kd > bast_d + 1e-6 or (abs(kd - bast_d) <= 1e-6 and abs(float(kv) - v_mid) < abs(bast_v - v_mid)):
                        bast_d = kd
                        bast_v = float(kv)
                v_mid = bast_v
                c0 = mid + u_lo * u_vec + v_mid * v_vec
                c1 = mid + u_hi * u_vec + v_mid * v_vec

            # Dra in ändar som tangerar torr mark eller där supercover stegar utanför vmask.
            for _ in range(6):
                d_c0 = float(np.min(np.hypot(ed - c0[0], nd - c0[1])))
                d_c1 = float(np.min(np.hypot(ed - c1[0], nd - c1[1])))
                super_traff_torr = False
                for ruta, vmask, _ in rutor_och_vatten:
                    re0, rn0, re1, rn1 = ruta.yttre_bbox
                    if re1 < min(c0[0], c1[0]) - px_ref or re0 > max(c0[0], c1[0]) + px_ref:
                        continue
                    if rn1 < min(c0[1], c1[1]) - px_ref or rn0 > max(c0[1], c1[1]) + px_ref:
                        continue
                    rr_bad = [
                        (rr, cc)
                        for rr, cc in _supercover_segment(float(c0[0]), float(c0[1]), float(c1[0]), float(c1[1]), ruta)
                        if 0 <= rr < vmask.shape[0] and 0 <= cc < vmask.shape[1] and not bool(vmask[rr, cc])
                    ]
                    if rr_bad:
                        super_traff_torr = True
                        re_v, rn_v = ruta.cell_centra_en()
                        for rr_b, cc_b in rr_bad:
                            db0 = math.hypot(float(re_v[cc_b] - c0[0]), float(rn_v[rr_b] - c0[1]))
                            db1 = math.hypot(float(re_v[cc_b] - c1[0]), float(rn_v[rr_b] - c1[1]))
                            if (u_hi - u_lo) <= 2.0 * px_ref:
                                break
                            if db0 <= db1:
                                u_lo += 0.5 * px_ref
                            else:
                                u_hi -= 0.5 * px_ref
                        c0 = mid + u_lo * u_vec + v_mid * v_vec
                        c1 = mid + u_hi * u_vec + v_mid * v_vec
                        break
                if super_traff_torr and (u_hi - u_lo) > 2.0 * px_ref:
                    continue
                if d_c0 <= 0.65 * px_ref and (u_hi - u_lo) > 2.0 * px_ref:
                    u_lo += 0.5 * px_ref
                    c0 = mid + u_lo * u_vec + v_mid * v_vec
                elif d_c1 <= 0.65 * px_ref and (u_hi - u_lo) > 2.0 * px_ref:
                    u_hi -= 0.5 * px_ref
                    c1 = mid + u_hi * u_vec + v_mid * v_vec
                else:
                    break

            d_min = float(np.min(_distans_till_segment(ed, nd, float(c0[0]), float(c0[1]), float(c1[0]), float(c1[1]))))
            if d_min > 0.25 * px_ref:
                bredd_opp = max(0.2 * px_ref, min(bredd_opp, 2.0 * (d_min - 0.1 * px_ref)))
            else:
                bredd_opp = min(bredd_opp, 0.2 * px_ref)

        oppningar.append(
            Oppning(
                typ="passage",
                bredd_m=float(bredd_opp),
                botten_rh2000=botten,
                kalla="baskarta_bro",
                linje=((float(c0[0]), float(c0[1])), (float(c1[0]), float(c1[1]))),
            )
        )
    return oppningar


def las_strandlinjer(
    paket: Sequence[Path],
    vatten: VattenKonfig,
    *,
    bbox_publicering: tuple[float, float, float, float],
    epsg_publicering: int,
) -> tuple[list[Linje], list[str]]:
    """Strandlinjer med z ur Shapefile/GeoPackage i paketen, klippta till bbox och omräknade till EPSG:3011."""
    import pyogrio
    from pyproj import Transformer

    monster = re.compile(vatten.lager_monster)
    objekt = re.compile(vatten.objekt_monster)
    linjer: list[Linje] = []
    varn: list[str] = []
    utan_z = 0
    sedda: set[str] = set()
    hittat_lager = False
    tr = Transformer.from_crs(epsg_publicering, 3011, always_xy=True)
    for p in paket:
        hittat_i_paket = False
        for andelse in (".gpkg", ".shp"):
            for m in zip_medlemmar(p, (andelse,)):
                sokv = vsizip(p, m)
                if andelse == ".gpkg":
                    lager: list[str | None] = [str(r[0]) for r in pyogrio.list_layers(sokv) if monster.search(str(r[0]))]
                else:
                    lager = [None] if monster.search(Path(m).stem) else []
                for lg in lager:
                    hittat_i_paket = True
                    hittat_lager = True
                    kw: dict[str, Any] = {"bbox": bbox_publicering, "columns": [vatten.objekt_falt]}
                    gdf = pyogrio.read_dataframe(sokv, layer=lg, **kw) if lg else pyogrio.read_dataframe(sokv, **kw)
                    if vatten.objekt_falt not in gdf.columns:
                        raise KommunKallaFel(f"Baskartans lager {m} saknar fältet '{vatten.objekt_falt}' ([filpaket.baskarta.vatten] objekt_falt).")
                    varden = gdf[vatten.objekt_falt].astype(str)
                    valda = varden.map(lambda x: bool(objekt.search(x)))
                    sedda.update(varden[~valda].unique().tolist()[:50])
                    for g in gdf.geometry[valda.to_numpy()]:
                        if g is None or g.is_empty:
                            continue
                        for d in (list(g.geoms) if hasattr(g, "geoms") else [g]):
                            if d.geom_type not in ("LineString", "LinearRing") or not d.has_z:
                                utan_z += d.geom_type in ("LineString", "LinearRing")
                                continue
                            c = np.asarray(d.coords, dtype=np.float64)
                            e, n = tr.transform(c[:, 0], c[:, 1])
                            linjer.append(np.column_stack([e, n, c[:, 2]]))
            if hittat_i_paket:
                break
    if not hittat_lager:
        varn.append(f"Vattenytor: inget lager i baskartan matchar '{vatten.lager_monster}'; inga vattenytor.")
    elif not linjer:
        varn.append(
            f"Vattenytor: inga strandlinjer med {vatten.objekt_falt} som matchar '{vatten.objekt_monster}' i området"
            + (f" (värden som finns: {', '.join(sorted(sedda)[:20])})" if sedda else "") + "."
        )
    if utan_z:
        varn.append(f"Vattenytor: {utan_z} strandlinjer saknar höjd (2D) och hoppades över.")
    return linjer, varn


def skriv_strandlinjer(linjer: Sequence[Linje], ut: Path) -> Path:
    """Sparar strandlinjerna (EPSG:3011, med z) i geografins rådata, så att skyfallsrutan kan byggas om."""
    import geopandas as gpd
    from shapely.geometry import LineString

    ut.parent.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame(
        {"nr": list(range(len(linjer)))}, geometry=[LineString(c) for c in linjer], crs="EPSG:3011"
    ).to_file(ut, driver="GPKG", layer="strandlinjer")
    return ut


def las_strandlinjer_fil(fil: Path) -> list[Linje]:
    import geopandas as gpd

    gdf = gpd.read_file(fil, layer="strandlinjer")
    return [np.asarray(g.coords, dtype=np.float64) for g in gdf.geometry if g is not None and not g.is_empty and g.has_z]


def _punkter(linjer: Sequence[Linje], steg_m: float) -> NDArray[np.float64]:
    """Förtätar linjerna så att ingen punkt är längre än `steg_m` från nästa; z interpoleras linjärt."""
    pts, _ = _punkter_med_linje_id(linjer, steg_m)
    return pts


def _punkter_med_linje_id(
    linjer: Sequence[Linje], steg_m: float
) -> tuple[NDArray[np.float64], NDArray[np.int32]]:
    """Förtätar linjerna och returnerar även källinjeindex per punkt."""
    ut: list[NDArray[np.float64]] = []
    ids: list[NDArray[np.int32]] = []
    for li, c in enumerate(linjer):
        c_arr = np.asarray(c, dtype=np.float64)
        if len(c_arr) == 0:
            continue
        if len(c_arr) < 2:
            arr = c_arr
        else:
            d = np.hypot(np.diff(c_arr[:, 0]), np.diff(c_arr[:, 1]))
            s = np.concatenate([[0.0], np.cumsum(d)])
            if s[-1] <= 0.0:
                arr = c_arr[:1]
            else:
                t = np.arange(0.0, s[-1], steg_m)
                t = np.append(t, s[-1])
                arr = np.column_stack([np.interp(t, s, c_arr[:, k]) for k in range(3)])
        ut.append(arr)
        ids.append(np.full(len(arr), li, dtype=np.int32))
    if not ut:
        return np.empty((0, 3), dtype=np.float64), np.empty(0, dtype=np.int32)
    return np.vstack(ut), np.concatenate(ids)


@dataclass
class _RutKandidat:
    ex: NDArray[np.float64]
    ny: NDArray[np.float64]
    gx: NDArray[np.float64]
    gy: NDArray[np.float64]
    avst: NDArray[np.float64]
    lokal_niva: NDArray[np.float64]
    punkt_idx: NDArray[np.intp]
    kand_raw: NDArray[np.bool_]
    kandidat: NDArray[np.bool_]
    barriar_mask: NDArray[np.bool_] | None
    bro_fot_mask: NDArray[np.bool_] | None
    exploaterad_utan_bro: NDArray[np.bool_] | None


def _berakna_rut_kandidat(
    ruta: Ruta,
    z: NDArray[np.float32],
    trad: Any,
    punkter: NDArray[np.float64],
    *,
    marginal_m: float,
    barriar_linjer: Sequence[Linje] = (),
    nmd_arr: NDArray[np.uint8] | None = None,
    bro_span: Sequence[BroSpan] = (),
) -> _RutKandidat:
    """Delad per-ruta-kandidatberäkning (används av både `vattenytor_for_rutor` och `stadsbatch`)."""
    e0, _, _, n1 = ruta.yttre_bbox
    px = float(ruta.upplosning_m)
    rader, kol = z.shape
    ex = e0 + (np.arange(kol, dtype=np.float64) + 0.5) * px
    ny = n1 - (np.arange(rader, dtype=np.float64) + 0.5) * px
    gx, gy = np.meshgrid(ex, ny)
    d, idx = trad.query(np.column_stack([gx.ravel(), gy.ravel()]))
    avst = np.asarray(d, dtype=np.float64).reshape(z.shape)
    punkt_idx = np.asarray(idx, dtype=np.intp).reshape(z.shape)
    lokal_niva = punkter[punkt_idx, 2]
    with np.errstate(invalid="ignore"):
        kand_raw = np.isfinite(z) & (z < lokal_niva - marginal_m)

    barriar_mask = _rasterisera_barriar(barriar_linjer, ruta) if barriar_linjer else None
    bro_fot_mask = _rasterisera_bro_fotavtryck(bro_span, ruta) if bro_span else None
    exploaterad_utan_bro: NDArray[np.bool_] | None = None
    if nmd_arr is not None:
        if nmd_arr.shape != z.shape:
            raise ValueError(
                f"NMD-raster för {ruta.namn} har form {nmd_arr.shape}, förväntade {z.shape}."
            )
        exploaterad_utan_bro = np.isin(nmd_arr, _NMD_EXPLOATERAD_KODER)
        exploaterad = exploaterad_utan_bro.copy()
        if bro_fot_mask is not None:
            exploaterad &= ~bro_fot_mask
        kand_raw &= ~exploaterad

    kandidat = kand_raw & (~barriar_mask) if barriar_mask is not None else kand_raw.copy()
    return _RutKandidat(
        ex=ex,
        ny=ny,
        gx=gx,
        gy=gy,
        avst=avst,
        lokal_niva=lokal_niva,
        punkt_idx=punkt_idx,
        kand_raw=kand_raw,
        kandidat=kandidat,
        barriar_mask=barriar_mask,
        bro_fot_mask=bro_fot_mask,
        exploaterad_utan_bro=exploaterad_utan_bro,
    )


def _applicera_bro_kontinuitet(
    rutor_och_kand: Sequence[tuple[Ruta, NDArray[np.float32], _RutKandidat]],
    bro_span: Sequence[BroSpan],
) -> None:
    """Öppnar sammanhängande vattenkanal under vattenkorsande broar utan att ta med torra kajfästen."""
    if not bro_span or not rutor_och_kand:
        return
    if not any(bool(np.any(rk.kandidat)) for _, _, rk in rutor_och_kand):
        return
    from scipy import ndimage

    px = float(rutor_och_kand[0][0].upplosning_m)
    kand_bas_lista = [rk.kandidat.copy() for _, _, rk in rutor_och_kand]
    subm_lista: list[NDArray[np.bool_]] = []
    for _, z, rk in rutor_och_kand:
        with np.errstate(invalid="ignore"):
            subm = np.isfinite(z) & (z < rk.lokal_niva - min(0.02, 0.25 * max(0.02, px * 0.02)))
        if rk.exploaterad_utan_bro is not None:
            subm &= ~rk.exploaterad_utan_bro
        if rk.barriar_mask is not None:
            subm &= ~rk.barriar_mask
        subm |= rk.kandidat
        subm_lista.append(subm)

    for span in bro_span:
        if len(span.linje) < 2:
            continue
        p0 = np.asarray(span.linje[0], dtype=np.float64)
        p1 = np.asarray(span.linje[-1], dtype=np.float64)
        diff = p1 - p0
        langd = float(math.hypot(float(diff[0]), float(diff[1])))
        if langd <= 1e-6:
            continue
        u_vec = diff / langd
        v_vec = np.array([-u_vec[1], u_vec[0]], dtype=np.float64)
        mid = 0.5 * (p0 + p1)

        if len(span.fotavtryck_xy) >= 3:
            fot_pts = np.asarray(span.fotavtryck_xy, dtype=np.float64)
            fot_u = (fot_pts - mid) @ u_vec
            u_fot_min, u_fot_max = float(np.min(fot_u)), float(np.max(fot_u))
        else:
            u_fot_min, u_fot_max = -0.5 * langd, 0.5 * langd

        pad = max(30.0, 0.5 * langd + 0.5 * float(span.bredd_m) + 12.0)
        lat_lim = 0.5 * float(span.bredd_m) + max(3.0, 2.0 * px)

        loc_tiles: list[tuple[int, Ruta, NDArray[np.float32], _RutKandidat, NDArray[np.bool_]]] = []
        pts_uc: list[NDArray[np.float64]] = []
        pts_vc: list[NDArray[np.float64]] = []
        for ti, (ruta, z, rk) in enumerate(rutor_och_kand):
            e0, n0, e1, n1 = ruta.yttre_bbox
            if e1 < mid[0] - pad or e0 > mid[0] + pad or n1 < mid[1] - pad or n0 > mid[1] + pad:
                continue
            loc_m = (np.abs(rk.gx - mid[0]) <= pad) & (np.abs(rk.gy - mid[1]) <= pad)
            m_sub = loc_m & subm_lista[ti]
            if not np.any(m_sub):
                loc_tiles.append((ti, ruta, z, rk, np.zeros_like(m_sub)))
                continue
            lbl_ra, _ = ndimage.label(m_sub)
            lbl = np.asarray(lbl_ra, dtype=np.int32)
            hit = np.unique(lbl[m_sub & kand_bas_lista[ti]])
            kv = np.isin(lbl, hit) if hit.size > 0 else np.zeros_like(m_sub)
            loc_tiles.append((ti, ruta, z, rk, kv))
            if np.any(kv):
                de = rk.gx[kv] - mid[0]
                dn = rk.gy[kv] - mid[1]
                pts_uc.append(de * u_vec[0] + dn * u_vec[1])
                pts_vc.append(de * v_vec[0] + dn * v_vec[1])
        if not pts_uc:
            continue

        uc = np.concatenate(pts_uc)
        vc = np.concatenate(pts_vc)
        m_up = (uc >= u_fot_min - 15.0) & (uc <= u_fot_min + 0.5 * px) & (np.abs(vc) <= lat_lim)
        m_dn = (uc >= u_fot_max - 0.5 * px) & (uc <= u_fot_max + 15.0) & (np.abs(vc) <= lat_lim)
        if not bool(np.any(m_up)) or not bool(np.any(m_dn)):
            m_up = (uc >= -0.5 * langd - 12.0) & (uc < 0.0) & (np.abs(vc) <= lat_lim)
            m_dn = (uc > 0.0) & (uc <= 0.5 * langd + 12.0) & (np.abs(vc) <= lat_lim)
        if not bool(np.any(m_up)) or not bool(np.any(m_dn)):
            continue

        u0_face = float(np.max(uc[m_up]))
        u1_face = float(np.min(uc[m_dn]))
        up_near_v = vc[m_up & (uc >= u0_face - 2.0 * px)]
        dn_near_v = vc[m_dn & (uc <= u1_face + 2.0 * px)]
        v_int_lo = max(float(np.min(up_near_v)), float(np.min(dn_near_v)))
        v_int_hi = min(float(np.max(up_near_v)), float(np.max(dn_near_v)))
        if v_int_hi - v_int_lo < 2.0 * px:
            v_mid = 0.5 * (
                0.5 * (float(np.min(up_near_v)) + float(np.max(up_near_v)))
                + 0.5 * (float(np.min(dn_near_v)) + float(np.max(dn_near_v)))
            )
            v_int_lo = v_mid - 1.5 * px
            v_int_hi = v_mid + 1.5 * px

        u_korr_lo = min(u0_face, -0.5 * langd) - 1.5 * px
        u_korr_hi = max(u1_face, 0.5 * langd) + 1.5 * px
        u_nb_lim = max(12.0, 0.5 * langd + 10.0)
        for _ti, ruta, z, rk, kv in loc_tiles:
            f_sp = (
                _rasterisera_bro_fotavtryck([span], ruta)
                if len(span.fotavtryck_xy) >= 3
                else _rasterisera_bro_korridor(span, ruta)
            )
            de = rk.gx - mid[0]
            dn = rk.gy - mid[1]
            t_uc = de * u_vec[0] + dn * u_vec[1]
            t_vc = de * v_vec[0] + dn * v_vec[1]
            korr = (
                (t_uc >= u_korr_lo)
                & (t_uc <= u_korr_hi)
                & (t_vc >= v_int_lo - 0.5 * px)
                & (t_vc <= v_int_hi + 0.5 * px)
            )
            with np.errstate(invalid="ignore"):
                under_niva = np.isfinite(z) & (z < rk.lokal_niva - 0.02)
            bridged = korr & (f_sp | under_niva)
            rk.kandidat |= bridged | (
                kv & (np.abs(t_uc) <= u_nb_lim) & (np.abs(t_vc) <= lat_lim)
            )


def _absorbera_barriar_strand(
    vmask: NDArray[np.bool_],
    vniva: NDArray[np.float32],
    rmask: NDArray[np.bool_],
    kand_raw: NDArray[np.bool_],
    barriar_mask: NDArray[np.bool_] | None,
) -> None:
    """Inkluderar nedsänkta strand-/kajbarriärceller direkt angränsande till godkänt vatten utan landläckage."""
    if barriar_mask is None or not bool(np.any(vmask)):
        return
    kand_barriar = kand_raw & barriar_mask
    if not bool(np.any(kand_barriar & (~vmask))):
        return
    for _ in range(3):
        kand_nya = kand_barriar & (~vmask)
        if not bool(np.any(kand_nya)):
            break
        lagt_till = False
        for src_sl, dst_sl in (
            ((slice(None, -1), slice(None)), (slice(1, None), slice(None))),
            ((slice(1, None), slice(None)), (slice(None, -1), slice(None))),
            ((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
            ((slice(None), slice(1, None)), (slice(None), slice(None, -1))),
        ):
            traff = kand_nya[dst_sl] & vmask[src_sl]
            if bool(np.any(traff)):
                vmask[dst_sl][traff] = True
                vniva[dst_sl][traff] = vniva[src_sl][traff]
                rmask[dst_sl][traff] |= rmask[src_sl][traff]
                lagt_till = True
        if not lagt_till:
            break


def _propagera_huvud_strandlinjer(
    linjer: Sequence[Linje],
    huvudvattendrag_linjer: Sequence[Linje],
    bro_span: Sequence[BroSpan],
    seed_open_linjer: set[int],
    *,
    huvud_strand_avst_m: float,
    kaj_koppling_linjer: Sequence[Linje] = (),
) -> NDArray[np.bool_]:
    """Markerar strandlinjepolylinjer som hör till huvudvattendrag eller öppna recipientnät.

    `huvudvattendrag_linjer` (t.ex. Bäck/Å/Älv) får så direkt, medan `kaj_koppling_linjer`
    (t.ex. `Kaj, brygga, fundament etc`) bara får överbrygga när de redan är förankrade i
    en öppen recipient (rand, `>= 2 500 m²` eller `Bäck`) med kompatibel vattennivå (`|Δz| <= 0,6 m`).
    """
    from collections import deque

    from shapely.geometry import LineString, Polygon
    from shapely.strtree import STRtree

    n_s = len(linjer)
    ar_huvud = np.zeros(n_s, dtype=bool)
    if n_s == 0:
        return ar_huvud

    def _median_z(arr: Linje) -> float | None:
        a = np.asarray(arr, dtype=np.float64)
        if a.ndim != 2 or a.shape[1] < 3:
            return None
        zv = a[:, 2]
        zv = zv[np.isfinite(zv)]
        return float(np.median(zv)) if zv.size > 0 else None

    s_geoms: list[Any] = [
        LineString(arr[:, :2]) if len(arr) >= 2 else None for arr in linjer
    ]
    s_z: list[float | None] = [_median_z(arr) if len(arr) >= 2 else None for arr in linjer]
    gilt_idx = [i for i, g in enumerate(s_geoms) if g is not None and not g.is_empty]
    if not gilt_idx:
        return ar_huvud

    for i in seed_open_linjer:
        if 0 <= i < n_s:
            ar_huvud[i] = True

    # Direkta huvudvattendrag (Bäck m.fl.) sår med höjdförenlighet (|Δz| <= 0.6 m).
    kaj_koppl_avst = huvud_strand_avst_m
    if huvudvattendrag_linjer:
        h_par: list[tuple[Any, float | None]] = [
            (LineString(np.asarray(h, dtype=np.float64)[:, :2]), _median_z(h))
            for h in huvudvattendrag_linjer
            if len(h) >= 2
        ]
        h_geoms = [g for g, _ in h_par]
        h_z = [hz for _, hz in h_par]
        if h_geoms:
            h_tree = STRtree(h_geoms)
            for i in gilt_idx:
                sg = s_geoms[i]
                sz = s_z[i]
                for hi in h_tree.query(sg.buffer(kaj_koppl_avst)):
                    hi_int = int(hi)
                    if float(sg.distance(h_geoms[hi_int])) <= kaj_koppl_avst:
                        hz = h_z[hi_int]
                        if sz is not None and hz is not None and abs(sz - hz) > 0.6:
                            continue
                        ar_huvud[i] = True
                        break

    if not bool(np.any(ar_huvud)):
        return ar_huvud

    gilt_geoms = [s_geoms[i] for i in gilt_idx]
    s_tree = STRtree(gilt_geoms)
    bro_buffs = [
        Polygon(sp.fotavtryck_xy).buffer(5.0)
        for sp in bro_span
        if len(sp.fotavtryck_xy) >= 3
    ]

    k_geoms: list[Any] = []
    k_z: list[float | None] = []
    if kaj_koppling_linjer:
        for kl in kaj_koppling_linjer:
            if len(kl) >= 2:
                kg = LineString(np.asarray(kl, dtype=np.float64)[:, :2])
                if not kg.is_empty:
                    k_geoms.append(kg)
                    k_z.append(_median_z(kl))
    k_tree = STRtree(k_geoms) if k_geoms else None
    kaj_aktiv = np.zeros(len(k_geoms), dtype=bool)

    def _hojd_nara(za: float | None, zb: float | None) -> bool:
        return za is None or zb is None or abs(za - zb) <= 0.6

    ko: deque[int] = deque(int(i) for i in np.flatnonzero(ar_huvud).tolist())
    kaj_ko: deque[int] = deque()
    while ko or kaj_ko:
        while ko:
            cur = ko.popleft()
            sg = s_geoms[cur]
            if sg is None or sg.is_empty:
                continue
            for pos in s_tree.query(sg.buffer(2.5)):
                nb = gilt_idx[int(pos)]
                if (
                    not ar_huvud[nb]
                    and _hojd_nara(s_z[cur], s_z[nb])
                    and float(sg.distance(s_geoms[nb])) <= 2.5
                ):
                    ar_huvud[nb] = True
                    ko.append(nb)
            for bp in bro_buffs:
                if sg.intersects(bp):
                    for pos in s_tree.query(bp):
                        nb = gilt_idx[int(pos)]
                        if (
                            not ar_huvud[nb]
                            and _hojd_nara(s_z[cur], s_z[nb])
                            and s_geoms[nb].intersects(bp)
                        ):
                            ar_huvud[nb] = True
                            ko.append(nb)
            if k_tree is not None:
                for ki in k_tree.query(sg.buffer(kaj_koppl_avst)):
                    ki_int = int(ki)
                    if (
                        not kaj_aktiv[ki_int]
                        and _hojd_nara(s_z[cur], k_z[ki_int])
                        and float(sg.distance(k_geoms[ki_int])) <= kaj_koppl_avst
                    ):
                        kaj_aktiv[ki_int] = True
                        kaj_ko.append(ki_int)
        while kaj_ko:
            cur_k = kaj_ko.popleft()
            kg = k_geoms[cur_k]
            for pos in s_tree.query(kg.buffer(kaj_koppl_avst)):
                nb = gilt_idx[int(pos)]
                if (
                    not ar_huvud[nb]
                    and _hojd_nara(k_z[cur_k], s_z[nb])
                    and float(kg.distance(s_geoms[nb])) <= kaj_koppl_avst
                ):
                    ar_huvud[nb] = True
                    ko.append(nb)
            if k_tree is not None:
                for ki2 in k_tree.query(kg.buffer(2.5)):
                    ki2_int = int(ki2)
                    if (
                        not kaj_aktiv[ki2_int]
                        and _hojd_nara(k_z[cur_k], k_z[ki2_int])
                        and float(kg.distance(k_geoms[ki2_int])) <= 2.5
                    ):
                        kaj_aktiv[ki2_int] = True
                        kaj_ko.append(ki2_int)
    return ar_huvud


def _sammanfoga_komponentpar(
    a_arr: NDArray[np.int32],
    b_arr: NDArray[np.int32],
    off_a: int,
    off_b: int,
    uf_parent: list[int],
) -> None:
    """Slår samman lokala vattenkomponenter som möts i en rutskarv eller ett överlapp."""
    gem = (a_arr > 0) & (b_arr > 0)
    if not np.any(gem):
        return
    par = np.unique(np.column_stack([a_arr[gem], b_arr[gem]]), axis=0)

    def _hitta(x: int) -> int:
        while uf_parent[x] != x:
            uf_parent[x] = uf_parent[uf_parent[x]]
            x = uf_parent[x]
        return x

    for ca, cb in par.tolist():
        ra = _hitta(off_a + int(ca) - 1)
        rb = _hitta(off_b + int(cb) - 1)
        if ra != rb:
            if ra < rb:
                uf_parent[rb] = ra
            else:
                uf_parent[ra] = rb


def vattenytor_for_rutor(
    rutor_och_z: Sequence[tuple[Ruta, NDArray[np.float32]]],
    linjer: Sequence[Linje],
    *,
    marginal_m: float,
    max_avstand_m: float,
    max_overhojd_over_omgivning_m: float | None = STANDARD_MAX_OVERHOJD_OVER_OMGIVNING_M,
    diagnostik: list[VattenKomponentDiagnos] | None = None,
    barriar_linjer: Sequence[Linje] = (),
    nmd_per_ruta: Sequence[NDArray[np.uint8] | None] | None = None,
    bro_span: Sequence[BroSpan] = (),
    recipient_min_yta_m2: float = STANDARD_RECIPIENT_MIN_YTA_M2,
    huvudvattendrag_linjer: Sequence[Linje] = (),
    huvudvattendrag_avstand_m: float | None = None,
    ytter_bbox_3011: tuple[float, float, float, float] | None = None,
    recipient_ut: list[NDArray[np.bool_]] | None = None,
    kaj_koppling_linjer: Sequence[Linje] = (),
) -> list[tuple[NDArray[np.bool_], NDArray[np.float32]]]:
    """Beräknar vattenmask och global plan RH 2000-nivå skarvlöst över en eller flera rutor.

    Sammanhängande vattenytor som korsar rutgränser eller överlapp slås ihop till en gemensam
    komponent över hela mappningsområdet och får en enda global mediannivå (RH 2000) från
    alla unika strandnära celler längs vattenytan, så att grannrutor får exakt samma nivå (0 m steg).

    Om `max_overhojd_over_omgivning_m` anges (förval 15,0 m) avvisas uppenbart korrupta
    strandlinje-outliers vars mediannivå ligger mer än gränsen över omgivande torr mark (median),
    medan giltiga högt belägna dammar (där omgivande mark ligger vid eller över vattenytan)
    bevaras och loggas. Per-komponent-diagnostik skrivs till `diagnostik` om en lista ges.

    Om `recipient_ut` ges fylls den med boolska masker för öppna recipienter per ruta (vattenytor
    som når ytterranden, har yta >= `recipient_min_yta_m2` eller ansluter till `huvudvattendrag_linjer`).
    """
    from scipy import ndimage
    from scipy.spatial import cKDTree

    if max_overhojd_over_omgivning_m is not None and (
        not math.isfinite(max_overhojd_over_omgivning_m) or max_overhojd_over_omgivning_m <= 0.0
    ):
        raise ValueError(
            "max_overhojd_over_omgivning_m måste vara ett ändligt positivt tal eller None."
        )
    if not math.isfinite(recipient_min_yta_m2) or recipient_min_yta_m2 < 0.0:
        raise ValueError("recipient_min_yta_m2 måste vara ett ändligt icke-negativt tal.")

    if not rutor_och_z:
        if recipient_ut is not None:
            recipient_ut.clear()
        return []

    px = float(rutor_och_z[0][0].upplosning_m)
    for ruta, z in rutor_och_z:
        if not math.isclose(ruta.upplosning_m, px, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError(
                f"Rutorna måste ha samma upplösning för global vattenyta ({ruta.upplosning_m} != {px})."
            )
        if z.shape != ruta.form_rc:
            raise ValueError(
                f"Höjdraster för {ruta.namn} har form {z.shape}, förväntade {ruta.form_rc}."
            )

    tomma = [
        (np.zeros(z.shape, dtype=bool), np.full(z.shape, np.nan, dtype=np.float32))
        for _, z in rutor_och_z
    ]

    def _tom_recipient() -> None:
        if recipient_ut is not None:
            recipient_ut.clear()
            recipient_ut.extend(np.zeros(z.shape, dtype=bool) for _, z in rutor_och_z)

    punkter, punkter_linje_id = _punkter_med_linje_id(linjer, 0.5 * px)
    if len(punkter) == 0:
        _tom_recipient()
        return tomma
    andliga = np.all(np.isfinite(punkter), axis=1)
    punkter = punkter[andliga]
    punkter_linje_id = punkter_linje_id[andliga]
    if len(punkter) == 0:
        _tom_recipient()
        return tomma

    ue0 = min(r.yttre_bbox[0] for r, _ in rutor_och_z)
    un0 = min(r.yttre_bbox[1] for r, _ in rutor_och_z)
    ue1 = max(r.yttre_bbox[2] for r, _ in rutor_och_z)
    un1 = max(r.yttre_bbox[3] for r, _ in rutor_och_z)
    marg = max(max_avstand_m, 5.0 * px) + 50.0
    inom_bbox = (
        (punkter[:, 0] > ue0 - marg)
        & (punkter[:, 0] < ue1 + marg)
        & (punkter[:, 1] > un0 - marg)
        & (punkter[:, 1] < un1 + marg)
    )
    punkter = punkter[inom_bbox]
    punkter_linje_id = punkter_linje_id[inom_bbox]
    if len(punkter) == 0:
        _tom_recipient()
        return tomma

    trad = cKDTree(punkter[:, :2])
    huvud_trad: Any = None
    if huvudvattendrag_linjer:
        huvud_pts = _punkter(huvudvattendrag_linjer, 0.5 * px)
        if len(huvud_pts) > 0:
            huvud_pts = huvud_pts[np.all(np.isfinite(huvud_pts[:, :2]), axis=1)]
            huvud_pts = huvud_pts[
                (huvud_pts[:, 0] > ue0 - marg)
                & (huvud_pts[:, 0] < ue1 + marg)
                & (huvud_pts[:, 1] > un0 - marg)
                & (huvud_pts[:, 1] < un1 + marg)
            ]
            if len(huvud_pts) > 0:
                huvud_trad = cKDTree(huvud_pts[:, :2])

    rk_lista: list[_RutKandidat] = []
    for ti, (ruta, z) in enumerate(rutor_och_z):
        nmd_arr = (
            np.asarray(nmd_per_ruta[ti], dtype=np.uint8)
            if (nmd_per_ruta is not None and ti < len(nmd_per_ruta) and nmd_per_ruta[ti] is not None)
            else None
        )
        rk_lista.append(
            _berakna_rut_kandidat(
                ruta,
                z,
                trad,
                punkter,
                marginal_m=marginal_m,
                barriar_linjer=barriar_linjer,
                nmd_arr=nmd_arr,
                bro_span=bro_span,
            )
        )

    if bro_span:
        _applicera_bro_kontinuitet(
            [(ruta, z, rk) for (ruta, z), rk in zip(rutor_och_z, rk_lista, strict=True)],
            bro_span,
        )

    delar_lista: list[NDArray[np.int32]] = []
    antal_lista: list[int] = []
    offset_lista: list[int] = []
    strand_prover: list[
        tuple[
            NDArray[np.int32],
            NDArray[np.int64],
            NDArray[np.int64],
            NDArray[np.float64],
            NDArray[np.int32],
            NDArray[np.bool_],
        ]
    ] = []
    tot_komp = 0
    seed_max_avst = min(float(max_avstand_m), max(2.5, 2.0 * px))

    for (_ruta, _z), rk in zip(rutor_och_z, rk_lista, strict=True):
        delar_ra, antal_ra = ndimage.label(rk.kandidat)  # 4-sammanhängande
        delar = np.asarray(delar_ra, dtype=np.int32)
        antal = int(antal_ra)
        delar_lista.append(delar)
        antal_lista.append(antal)
        offset_lista.append(tot_komp)
        tot_komp += antal

        fron = rk.kandidat & (rk.avst <= max_avstand_m)
        fr_r, fr_c = np.nonzero(fron)
        if fr_r.size > 0:
            fr_comp = delar[fr_r, fr_c]
            # Cellcentra ligger på (heltal + 0,5) * px; dra bort 0,5 före rint så varje cell får unik nyckel.
            fr_e = np.rint((rk.ex[fr_c] - ue0) / px - 0.5).astype(np.int64)
            fr_n = np.rint((rk.ny[fr_r] - un0) / px - 0.5).astype(np.int64)
            fr_z = np.asarray(rk.lokal_niva[fr_r, fr_c], dtype=np.float64)
            fr_lid = punkter_linje_id[rk.punkt_idx[fr_r, fr_c]]
            fr_nara = np.asarray(rk.avst[fr_r, fr_c] <= seed_max_avst, dtype=bool)
            strand_prover.append((fr_comp, fr_e, fr_n, fr_z, fr_lid, fr_nara))
        else:
            strand_prover.append(
                (
                    np.empty(0, dtype=np.int32),
                    np.empty(0, dtype=np.int64),
                    np.empty(0, dtype=np.int64),
                    np.empty(0, dtype=np.float64),
                    np.empty(0, dtype=np.int32),
                    np.empty(0, dtype=bool),
                )
            )

    if tot_komp == 0:
        _tom_recipient()
        return tomma

    uf_parent = list(range(tot_komp))
    tol = 1e-6 * max(1.0, px)
    n_rutor = len(rutor_och_z)
    for ia in range(n_rutor):
        if antal_lista[ia] == 0:
            continue
        da = delar_lista[ia]
        off_a = offset_lista[ia]
        ea0, na0, ea1, na1 = rutor_och_z[ia][0].yttre_bbox
        for ib in range(ia + 1, n_rutor):
            if antal_lista[ib] == 0:
                continue
            db = delar_lista[ib]
            off_b = offset_lista[ib]
            eb0, nb0, eb1, nb1 = rutor_och_z[ib][0].yttre_bbox
            gem_e0 = max(ea0, eb0)
            gem_e1 = min(ea1, eb1)
            gem_n0 = max(na0, nb0)
            gem_n1 = min(na1, nb1)

            if gem_e1 > gem_e0 + tol and gem_n1 > gem_n0 + tol:
                # Överlappande rutor: sammanfoga lokala komponenter i gemensamma celler
                ka0 = max(0, round((gem_e0 - ea0) / px))
                ka1 = min(da.shape[1], round((gem_e1 - ea0) / px))
                ra0 = max(0, round((na1 - gem_n1) / px))
                ra1 = min(da.shape[0], round((na1 - gem_n0) / px))
                kb0 = max(0, round((gem_e0 - eb0) / px))
                kb1 = min(db.shape[1], round((gem_e1 - eb0) / px))
                rb0 = max(0, round((nb1 - gem_n1) / px))
                rb1 = min(db.shape[0], round((nb1 - gem_n0) / px))
                if (ra1 - ra0) == (rb1 - rb0) > 0 and (ka1 - ka0) == (kb1 - kb0) > 0:
                    _sammanfoga_komponentpar(
                        da[ra0:ra1, ka0:ka1], db[rb0:rb1, kb0:kb1], off_a, off_b, uf_parent
                    )
            elif gem_n1 > gem_n0 + tol and (abs(ea1 - eb0) <= tol or abs(eb1 - ea0) <= tol):
                # Öst-västlig rutskarv (4-grannar över den vertikala gränsen)
                ra0 = max(0, round((na1 - gem_n1) / px))
                ra1 = min(da.shape[0], round((na1 - gem_n0) / px))
                rb0 = max(0, round((nb1 - gem_n1) / px))
                rb1 = min(db.shape[0], round((nb1 - gem_n0) / px))
                if (ra1 - ra0) == (rb1 - rb0) > 0:
                    if abs(ea1 - eb0) <= tol:
                        _sammanfoga_komponentpar(
                            da[ra0:ra1, -1], db[rb0:rb1, 0], off_a, off_b, uf_parent
                        )
                    else:
                        _sammanfoga_komponentpar(
                            da[ra0:ra1, 0], db[rb0:rb1, -1], off_a, off_b, uf_parent
                        )
            elif gem_e1 > gem_e0 + tol and (abs(na1 - nb0) <= tol or abs(nb1 - na0) <= tol):
                # Syd-nordlig rutskarv (4-grannar över den horisontella gränsen; rad 0 är längst norrut)
                ka0 = max(0, round((gem_e0 - ea0) / px))
                ka1 = min(da.shape[1], round((gem_e1 - ea0) / px))
                kb0 = max(0, round((gem_e0 - eb0) / px))
                kb1 = min(db.shape[1], round((gem_e1 - eb0) / px))
                if (ka1 - ka0) == (kb1 - kb0) > 0:
                    if abs(na1 - nb0) <= tol:
                        _sammanfoga_komponentpar(
                            da[0, ka0:ka1], db[-1, kb0:kb1], off_a, off_b, uf_parent
                        )
                    else:
                        _sammanfoga_komponentpar(
                            da[-1, ka0:ka1], db[0, kb0:kb1], off_a, off_b, uf_parent
                        )

    def _hitta(x: int) -> int:
        while uf_parent[x] != x:
            uf_parent[x] = uf_parent[uf_parent[x]]
            x = uf_parent[x]
        return x

    # Samla unika strandnära celler per global komponent så överlapp aldrig dubbelräknas i medianen.
    strand_per_rot: dict[int, dict[tuple[int, int], float]] = {}
    strand_linjer_per_rot: dict[int, set[int]] = {}
    strand_seed_linjer_per_rot: dict[int, set[int]] = {}
    for ti, (fr_comp, fr_e, fr_n, fr_z, fr_lid, fr_nara) in enumerate(strand_prover):
        off_ti = offset_lista[ti]
        for c_id, e_i, n_i, z_v, lid, ar_nara in zip(
            fr_comp.tolist(),
            fr_e.tolist(),
            fr_n.tolist(),
            fr_z.tolist(),
            fr_lid.tolist(),
            fr_nara.tolist(),
            strict=True,
        ):
            rot = _hitta(off_ti + int(c_id) - 1)
            strand_per_rot.setdefault(rot, {})[(int(e_i), int(n_i))] = float(z_v)
            strand_linjer_per_rot.setdefault(rot, set()).add(int(lid))
            if ar_nara:
                strand_seed_linjer_per_rot.setdefault(rot, set()).add(int(lid))

    if not strand_per_rot:
        _tom_recipient()
        return tomma

    global_niva: dict[int, np.float32] = {
        rot: np.float32(np.median(np.fromiter(celler.values(), dtype=np.float64, count=len(celler))))
        for rot, celler in strand_per_rot.items()
    }

    # Per-komponent-diagnostik och rimlighetskontroll mot omgivande torr DTM (P1-7).
    rot_till_idx = {rot: idx for idx, rot in enumerate(sorted(global_niva))}
    n_rot = len(rot_till_idx)
    komp_celler = np.zeros(n_rot, dtype=np.int64)
    komp_nmd_vatten = np.zeros(n_rot, dtype=np.int64)
    komp_nmd_giltig = np.zeros(n_rot, dtype=np.int64)
    komp_z_min = np.full(n_rot, np.inf, dtype=np.float64)
    komp_z_max = np.full(n_rot, -np.inf, dtype=np.float64)
    komp_nar_ytterrand = np.zeros(n_rot, dtype=bool)
    komp_huvudvattendrag = np.zeros(n_rot, dtype=bool)
    omgivning_z: list[list[NDArray[np.float32]]] = [[] for _ in range(n_rot)]
    huvud_max_avst = max(float(max_avstand_m), 2.0 * px)

    for ti, (ruta, z) in enumerate(rutor_och_z):
        antal = antal_lista[ti]
        if antal == 0:
            continue
        delar = delar_lista[ti]
        off_ti = offset_lista[ti]
        lut_idx = np.full(antal + 1, -1, dtype=np.int32)
        for c_id in range(1, antal + 1):
            rot = _hitta(off_ti + c_id - 1)
            r_idx = rot_till_idx.get(rot)
            if r_idx is not None:
                lut_idx[c_id] = r_idx
        idx_karta = lut_idx[delar]
        if not np.any(idx_karta >= 0):
            continue

        # Kontrollera om komponenten når geografins/mosaikens ytterrand (aldrig inre rutskarvar).
        re0, rn0, re1, rn1 = ruta.yttre_bbox
        rader_t, kol_t = z.shape
        ex_t = re0 + (np.arange(kol_t, dtype=np.float64) + 0.5) * px
        ny_t = rn1 - (np.arange(rader_t, dtype=np.float64) + 0.5) * px
        if ytter_bbox_3011 is not None:
            ye0, yn0, ye1, yn1 = ytter_bbox_3011
            if rn1 >= yn1 - tol:
                top_ids = idx_karta[0, :]
                for u_id in np.unique(top_ids[top_ids >= 0]).tolist():
                    komp_nar_ytterrand[int(u_id)] = True
            if rn0 <= yn0 + tol:
                bot_ids = idx_karta[-1, :]
                for u_id in np.unique(bot_ids[bot_ids >= 0]).tolist():
                    komp_nar_ytterrand[int(u_id)] = True
            if re0 <= ye0 + tol:
                left_ids = idx_karta[:, 0]
                for u_id in np.unique(left_ids[left_ids >= 0]).tolist():
                    komp_nar_ytterrand[int(u_id)] = True
            if re1 >= ye1 - tol:
                right_ids = idx_karta[:, -1]
                for u_id in np.unique(right_ids[right_ids >= 0]).tolist():
                    komp_nar_ytterrand[int(u_id)] = True
        else:
            ytter_top = np.ones(kol_t, dtype=bool)
            ytter_bot = np.ones(kol_t, dtype=bool)
            ytter_left = np.ones(rader_t, dtype=bool)
            ytter_right = np.ones(rader_t, dtype=bool)
            for tj in range(n_rutor):
                if tj == ti:
                    continue
                eb0, nb0, eb1, nb1 = rutor_och_z[tj][0].yttre_bbox
                if nb1 > rn1 + tol and nb0 <= rn1 + tol:
                    ytter_top &= ~((ex_t >= eb0 - tol) & (ex_t <= eb1 + tol))
                if nb0 < rn0 - tol and nb1 >= rn0 - tol:
                    ytter_bot &= ~((ex_t >= eb0 - tol) & (ex_t <= eb1 + tol))
                if eb0 < re0 - tol and eb1 >= re0 - tol:
                    ytter_left &= ~((ny_t >= nb0 - tol) & (ny_t <= nb1 + tol))
                if eb1 > re1 + tol and eb0 <= re1 + tol:
                    ytter_right &= ~((ny_t >= nb0 - tol) & (ny_t <= nb1 + tol))
            for edge_ids in (
                idx_karta[0, ytter_top],
                idx_karta[-1, ytter_bot],
                idx_karta[ytter_left, 0],
                idx_karta[ytter_right, -1],
            ):
                for u_id in np.unique(edge_ids[edge_ids >= 0]).tolist():
                    komp_nar_ytterrand[int(u_id)] = True

        if huvud_trad is not None:
            akt_r, akt_c = np.nonzero(idx_karta >= 0)
            if akt_r.size > 0:
                hd, _ = huvud_trad.query(np.column_stack([ex_t[akt_c], ny_t[akt_r]]))
                traff = np.asarray(hd, dtype=np.float64) <= huvud_max_avst
                if np.any(traff):
                    for u_id in np.unique(idx_karta[akt_r[traff], akt_c[traff]]).tolist():
                        komp_huvudvattendrag[int(u_id)] = True

        # Räkna celler och markhöjdsintervall i rutans inre del (undvik dubbelräkning av överlapp).
        o = int(round(ruta.overlapp_m / px))
        inre_idx = idx_karta[o : idx_karta.shape[0] - o, o : idx_karta.shape[1] - o] if o else idx_karta
        inre_z = z[o : z.shape[0] - o, o : z.shape[1] - o] if o else z
        aktiva = inre_idx >= 0
        if np.any(aktiva):
            akt_idx = inre_idx[aktiva]
            akt_z = inre_z[aktiva].astype(np.float64, copy=False)
            komp_celler += np.bincount(akt_idx, minlength=n_rot)
            np.minimum.at(komp_z_min, akt_idx, akt_z)
            np.maximum.at(komp_z_max, akt_idx, akt_z)
            if nmd_per_ruta is not None and ti < len(nmd_per_ruta) and nmd_per_ruta[ti] is not None:
                nmd_arr = np.asarray(nmd_per_ruta[ti], dtype=np.uint8)
                inre_nmd = nmd_arr[o : nmd_arr.shape[0] - o, o : nmd_arr.shape[1] - o] if o else nmd_arr
                akt_nmd = inre_nmd[aktiva]
                gilt_nmd = akt_nmd > 0
                if np.any(gilt_nmd):
                    komp_nmd_giltig += np.bincount(akt_idx[gilt_nmd], minlength=n_rot)
                vat_nmd = np.isin(akt_nmd, _NMD_VATTEN_KODER)
                if np.any(vat_nmd):
                    komp_nmd_vatten += np.bincount(akt_idx[vat_nmd], minlength=n_rot)

        # Samla torr omgivning (4-grannar som ligger utanför vattenkomponenterna).
        torr = (idx_karta < 0) & np.isfinite(z)
        if np.any(torr) and np.any(idx_karta >= 0):
            for src_sl, dst_sl in (
                ((slice(None, -1), slice(None)), (slice(1, None), slice(None))),
                ((slice(1, None), slice(None)), (slice(None, -1), slice(None))),
                ((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
                ((slice(None), slice(1, None)), (slice(None), slice(None, -1))),
            ):
                granne_idx = idx_karta[src_sl]
                traff = torr[dst_sl] & (granne_idx >= 0)
                if np.any(traff):
                    g_ids = granne_idx[traff]
                    g_z = z[dst_sl][traff]
                    for u_id in np.unique(g_ids).tolist():
                        omgivning_z[int(u_id)].append(g_z[g_ids == u_id])

    godkanda_rotter: dict[int, np.float32] = {}
    recipient_rotter: set[int] = set()
    diagnos_lista: list[VattenKomponentDiagnos] = []
    cell_yta_m2 = px * px

    komp_prelim: list[
        tuple[int, int, int, float, float, float, float, float | None, float | None, Literal["godkand", "avvisad_outlier", "avvisad_land"], str]
    ] = []
    seed_open_linjer: set[int] = set()

    for rot, r_idx in rot_till_idx.items():
        niva_m = float(global_niva[rot])
        n_cell = int(komp_celler[r_idx])
        yta_m2 = float(n_cell) * cell_yta_m2
        kz_min = float(komp_z_min[r_idx]) if math.isfinite(float(komp_z_min[r_idx])) else niva_m
        kz_max = float(komp_z_max[r_idx]) if math.isfinite(float(komp_z_max[r_idx])) else niva_m

        omg_median: float | None = None
        overhojd: float | None = None
        if omgivning_z[r_idx]:
            omg_alla = np.concatenate(omgivning_z[r_idx]).astype(np.float64, copy=False)
            omg_median = float(np.median(omg_alla))
            overhojd = niva_m - omg_median

        status: Literal["godkand", "avvisad_outlier", "avvisad_land"] = "godkand"
        skal = ""
        antal_strand_rot = len(strand_per_rot[rot])
        nmd_gilt_n = int(komp_nmd_giltig[r_idx])
        nmd_vat_n = int(komp_nmd_vatten[r_idx])
        nmd_vat_andel = (float(nmd_vat_n) / float(nmd_gilt_n)) if nmd_gilt_n > 0 else None
        if nmd_gilt_n > 0 and nmd_vat_n == 0:
            status = "avvisad_land"
            skal = (
                f"Komponent ({yta_m2:.0f} m²) saknar stöd av NMD-vatten (kod 61/62) bland "
                f"{nmd_gilt_n} NMD-celler; avvisas som låglänt land bakom kaj/strand."
            )
        elif (
            nmd_vat_andel is not None
            and nmd_gilt_n >= 100
            and yta_m2 >= max(1_000.0, float(recipient_min_yta_m2))
            and nmd_vat_andel < STANDARD_MIN_NMD_VATTEN_ANDEL_STOR
        ):
            status = "avvisad_land"
            skal = (
                f"Stor komponent ({yta_m2:.0f} m²) har endast {nmd_vat_andel * 100:.1f} % "
                f"NMD-vattenstöd ({nmd_vat_n}/{nmd_gilt_n} celler, gräns "
                f"{STANDARD_MIN_NMD_VATTEN_ANDEL_STOR * 100:.0f} %); avvisas som läckande "
                "höjd-damm eller låglänt land."
            )
        elif (
            n_cell > 0
            and (niva_m - kz_min) > STANDARD_MAX_SPILLED_DJUP_M
            and (
                antal_strand_rot < 0.25 * math.sqrt(float(n_cell))
                or (kz_max - niva_m) > 5.0
            )
        ):
            status = "avvisad_land"
            skal = (
                f"Komponent ({yta_m2:.0f} m², nivå {niva_m:.2f} m RH 2000) sjunker "
                f"{niva_m - kz_min:.2f} m under strandnivån (z=[{kz_min:.2f}, {kz_max:.2f}] m) "
                f"med endast {antal_strand_rot} strandceller; avvisas som läckande höjd-damm "
                "över sluttning/låglänt land."
            )
        elif max_overhojd_over_omgivning_m is not None:
            if overhojd is not None and overhojd > max_overhojd_over_omgivning_m:
                status = "avvisad_outlier"
                skal = (
                    f"Vattennivå {niva_m:.2f} m RH 2000 ligger {overhojd:.2f} m över omgivande "
                    f"torr mark (median={omg_median:.2f} m, gräns {max_overhojd_over_omgivning_m:.1f} m)."
                )
            elif overhojd is None and (niva_m - kz_max) > max(
                _MAX_OVERHOJD_UTAN_OMGIVNING_M, max_overhojd_over_omgivning_m
            ):
                status = "avvisad_outlier"
                skal = (
                    f"Vattennivå {niva_m:.2f} m RH 2000 saknar torr omgivning och ligger "
                    f"{niva_m - kz_max:.2f} m över högsta cell i komponenten ({kz_max:.2f} m)."
                )

        if status == "godkand" and (
            bool(komp_nar_ytterrand[r_idx])
            or yta_m2 >= recipient_min_yta_m2
            or bool(komp_huvudvattendrag[r_idx])
        ):
            seed_open_linjer.update(strand_seed_linjer_per_rot.get(rot, ()))

        komp_prelim.append(
            (rot, r_idx, n_cell, yta_m2, niva_m, kz_min, kz_max, omg_median, overhojd, status, skal)
        )

    huvud_strand_avst = (
        float(huvudvattendrag_avstand_m)
        if huvudvattendrag_avstand_m is not None
        else max(float(max_avstand_m), 5.0)
    )
    huvud_strand = _propagera_huvud_strandlinjer(
        linjer,
        huvudvattendrag_linjer,
        bro_span,
        seed_open_linjer,
        huvud_strand_avst_m=huvud_strand_avst,
        kaj_koppling_linjer=kaj_koppling_linjer,
    )

    for rot, r_idx, n_cell, yta_m2, niva_m, kz_min, kz_max, omg_median, overhojd, status, skal in komp_prelim:
        strand_varden = np.fromiter(
            strand_per_rot[rot].values(), dtype=np.float64, count=len(strand_per_rot[rot])
        )
        strand_traff = any(
            0 <= lid < len(huvud_strand) and bool(huvud_strand[lid])
            for lid in strand_linjer_per_rot.get(rot, ())
        )
        ar_recipient = status == "godkand" and (
            bool(komp_nar_ytterrand[r_idx])
            or yta_m2 >= recipient_min_yta_m2
            or bool(komp_huvudvattendrag[r_idx])
            or strand_traff
        )
        diag = VattenKomponentDiagnos(
            komponent_id=int(rot),
            antal_celler=n_cell,
            yta_m2=yta_m2,
            niva_median_m=niva_m,
            strand_z_min_m=float(np.min(strand_varden)),
            strand_z_max_m=float(np.max(strand_varden)),
            antal_strandceller=int(strand_varden.size),
            komponent_z_min_m=kz_min,
            komponent_z_max_m=kz_max,
            omgivning_z_median_m=omg_median,
            overhojd_over_omgivning_m=overhojd,
            status=status,
            skal=skal,
            ar_recipient=ar_recipient,
        )
        diagnos_lista.append(diag)
        if status == "godkand":
            godkanda_rotter[rot] = global_niva[rot]
            if ar_recipient:
                recipient_rotter.add(rot)
            if niva_m >= _HOG_VATTENNIVA_LOGG_M:
                _LOGG.info(
                    "Vattenyta på hög nivå (komponent %d): %.0f m² vid %.2f m RH 2000 "
                    "(omgivning median=%s m, strand %.2f–%.2f m).",
                    diag.komponent_id,
                    diag.yta_m2,
                    diag.niva_median_m,
                    f"{diag.omgivning_z_median_m:.2f}" if diag.omgivning_z_median_m is not None else "okänd",
                    diag.strand_z_min_m,
                    diag.strand_z_max_m,
                )
        else:
            _LOGG.warning(
                "Avvisar misstänkt strandlinje-outlier (komponent %d, %.0f m²): %s",
                diag.komponent_id,
                diag.yta_m2,
                diag.skal,
            )

    if diagnostik is not None:
        diagnostik.extend(diagnos_lista)

    if godkanda_rotter:
        nivaer = [float(v) for v in godkanda_rotter.values()]
        _LOGG.info(
            "Vattenytor: %d godkända komponenter (öppna recipienter: %d, avvisade outliers: %d), nivå %.2f–%.2f m RH 2000.",
            len(godkanda_rotter),
            len(recipient_rotter),
            len(diagnos_lista) - len(godkanda_rotter),
            min(nivaer),
            max(nivaer),
        )

    resultat: list[tuple[NDArray[np.bool_], NDArray[np.float32]]] = []
    rec_lista: list[NDArray[np.bool_]] = []
    for ti in range(n_rutor):
        antal = antal_lista[ti]
        delar = delar_lista[ti]
        if antal == 0 or not godkanda_rotter:
            resultat.append(tomma[ti])
            rec_lista.append(np.zeros(delar.shape, dtype=bool))
            continue
        off_ti = offset_lista[ti]
        lut_mask = np.zeros(antal + 1, dtype=bool)
        lut_rec = np.zeros(antal + 1, dtype=bool)
        lut_niva = np.full(antal + 1, np.nan, dtype=np.float32)
        for c_id in range(1, antal + 1):
            rot = _hitta(off_ti + c_id - 1)
            if rot in godkanda_rotter:
                lut_mask[c_id] = True
                lut_niva[c_id] = godkanda_rotter[rot]
                if rot in recipient_rotter:
                    lut_rec[c_id] = True
        vmask = lut_mask[delar]
        vniva = lut_niva[delar]
        rmask = lut_rec[delar]
        _absorbera_barriar_strand(
            vmask, vniva, rmask, rk_lista[ti].kand_raw, rk_lista[ti].barriar_mask
        )
        resultat.append((vmask, vniva))
        rec_lista.append(rmask)
    if recipient_ut is not None:
        recipient_ut.clear()
        recipient_ut.extend(rec_lista)
    return resultat


def vattenytor_for_rutor_med_diagnos(
    rutor_och_z: Sequence[tuple[Ruta, NDArray[np.float32]]],
    linjer: Sequence[Linje],
    *,
    marginal_m: float,
    max_avstand_m: float,
    max_overhojd_over_omgivning_m: float | None = STANDARD_MAX_OVERHOJD_OVER_OMGIVNING_M,
    barriar_linjer: Sequence[Linje] = (),
    nmd_per_ruta: Sequence[NDArray[np.uint8] | None] | None = None,
    bro_span: Sequence[BroSpan] = (),
    recipient_min_yta_m2: float = STANDARD_RECIPIENT_MIN_YTA_M2,
    huvudvattendrag_linjer: Sequence[Linje] = (),
    huvudvattendrag_avstand_m: float | None = None,
    ytter_bbox_3011: tuple[float, float, float, float] | None = None,
    recipient_ut: list[NDArray[np.bool_]] | None = None,
    kaj_koppling_linjer: Sequence[Linje] = (),
) -> tuple[list[tuple[NDArray[np.bool_], NDArray[np.float32]]], list[VattenKomponentDiagnos]]:
    """Som `vattenytor_for_rutor`, men returnerar även per-komponent-diagnostik."""
    diagnostik: list[VattenKomponentDiagnos] = []
    resultat = vattenytor_for_rutor(
        rutor_och_z,
        linjer,
        marginal_m=marginal_m,
        max_avstand_m=max_avstand_m,
        max_overhojd_over_omgivning_m=max_overhojd_over_omgivning_m,
        diagnostik=diagnostik,
        barriar_linjer=barriar_linjer,
        nmd_per_ruta=nmd_per_ruta,
        bro_span=bro_span,
        recipient_min_yta_m2=recipient_min_yta_m2,
        huvudvattendrag_linjer=huvudvattendrag_linjer,
        huvudvattendrag_avstand_m=huvudvattendrag_avstand_m,
        ytter_bbox_3011=ytter_bbox_3011,
        recipient_ut=recipient_ut,
        kaj_koppling_linjer=kaj_koppling_linjer,
    )
    return resultat, diagnostik


def vattenytor_i_ruta(
    z: NDArray[np.float32],
    ruta: Ruta,
    linjer: Sequence[Linje],
    *,
    marginal_m: float,
    max_avstand_m: float,
) -> tuple[NDArray[np.bool_], NDArray[np.float32]]:
    """(vattenmask, nivå) för en enskild rutas raster: nivån är satt (annars NaN) där masken är sann."""
    return vattenytor_for_rutor(
        [(ruta, z)], linjer, marginal_m=marginal_m, max_avstand_m=max_avstand_m
    )[0]
