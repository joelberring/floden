"""Serverunderlag (K51) för interaktiv WebGPU-snabbskiss av dagsljus/soltimmar i webbläsaren.

Bygger exakt samma höjdmosaik (DSM/terreng) och solbanepositioner som serverns
`dagsljus.floden_losare` (bit-identiskt i little-endian `float32`), skyddat med
`Semaphore(1)` mot parallella minnestoppar, en begränsad LRU-cache och tidig
avvisning mot `FLODEN_MAX_DAGSLJUS_CELLER` (HTTP 422, CX23).

K51-utlämning styrs av Joels beslut 2026-12-11 (inloggad användare med projektroll
minst `lasare` för både öppna och slutna projekt). MCP:s K38-spärr påverkas aldrig.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import tempfile
import threading
import tomllib
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from numpy.typing import NDArray

from dagsljus.floden_losare import (
    _mosaik_klippradie_m,
    _radie_m,
    _solpositioner_per_datum,
    kontrollera_dagsljus_celler,
    max_dagsljus_celler,
)
from dagsljus.horisont import Hojdfalt
from dagsljus.ruta import (
    Mosaik,
    NanPolicy,
    Omsampling,
    RutaFel,
    _las_tile_geo,
    _lasa_tile,
    bygg_mosaik,
    fonster_koordinater,
    mitt_3011,
    omsampla,
    uppskatta_mosaik_form,
)
from dagsljus.solposition import SolFel, lat_lon_fran_3011, solposition
from gemensamt.manifest import visningsversion
from karna.analyslosare import Analyslosare, LosarFel, hamta_losare
from karna.geometri import GeometriFel
from karna.korplan import _inom_fokus, _overlappar_fokus
from karna.ritat import RitatFel
from karna.rutscenario import (
    Ruta,
    RutScenario,
    ScenarioFel,
    materialisera_scenario,
)
from karna.scenario import ScenarioFel as K9ScenarioFel
from karna.scenario import skriv_scenario
from karna.utredning import Analys, ScenarioSpec
from webb.fel import FlodenWebbFel

if TYPE_CHECKING:
    from webb.api import FlodenApiApp
    from webb.kartverktyg import KartverktygTjanst
    from webb.projektkalla import Mall, Projektkalla

KONTRAKT = "floden-snabbskiss-dagsljus/v1"
BERAKNINGSPLATS = "klient_webgpu_f32"
MARKNING = (
    "Snabbskiss, räknad i din webbläsare (WebGPU, f32). "
    "Rapporter använder serverns beräkning (f64)."
)

MAX_CACHE_POSTER = 2
MAX_TERRANG_CELLER = 5_000_000
_TOL = 1e-6

_STODDA_MARK_LOSARE: frozenset[str] = frozenset(
    {
        "dagsljus.soltimmar_mark",
        "dagsljus.soltimmar_sammanhangande",
        "dagsljus.skuggmask_vid_klockslag",
        "dagsljus.svf_mark",
    }
)

_MOSAIK_SEMAFOR = threading.Semaphore(1)
_CACHE_LAS = threading.Lock()
_LRU_CACHE: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()


@dataclass(frozen=True)
class _FlerrutsPlacering:
    mapp: Path
    dst_r0: int
    dst_r1: int
    dst_c0: int
    dst_c1: int
    src_r0: int
    src_r1: int
    src_c0: int
    src_c1: int
    klippt: bool
    klipp_bbox: tuple[float, float, float, float]


@dataclass(frozen=True)
class _FlerrutsPlan:
    faktor: int
    x0: float
    y1: float
    bredd: int
    hojd: int
    fonster: tuple[int, int, int, int]
    placeringar: tuple[_FlerrutsPlacering, ...]


def rensa_snabbskiss_cache() -> None:
    """Tömmer processens begränsade K51-cache (främst för tester)."""
    with _CACHE_LAS:
        _LRU_CACHE.clear()


def _k37_f32(arr: NDArray[Any]) -> dict[str, Any]:
    a = np.ascontiguousarray(arr, dtype="<f4")
    return {
        "dtyp": "float32",
        "form": [int(d) for d in a.shape],
        "base64": base64.b64encode(a.tobytes()).decode("ascii"),
    }


def _dataklass(kalla: Projektkalla) -> str:
    if kalla.oppen:
        return "oppet"
    if kalla.mapp is not None:
        fil = kalla.mapp / "oppenhet.toml"
        try:
            with fil.open("rb") as fh:
                d = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            d = {}
        dk = str(d.get("dataklass", "")).strip().lower()
        if dk in ("internt", "skyddat"):
            return dk
        lic = str(d.get("licens", "")).strip().lower()
        if "skydd" in lic:
            return "skyddat"
    if kalla.licens and "skydd" in kalla.licens.lower():
        return "skyddat"
    return "internt"


def _valj_analys(mall: Mall, analys_id: str | None) -> tuple[Analys, Analyslosare]:
    sokt = (analys_id or "").strip()
    analyser = list(mall.fraga.analyser)
    vald: Analys | None = None

    if not sokt:
        for a in analyser:
            if a.id == "sol" and a.losare in _STODDA_MARK_LOSARE:
                vald = a
                break
        if vald is None:
            for a in analyser:
                if a.losare == "dagsljus.soltimmar_mark":
                    vald = a
                    break
        if vald is None:
            for a in analyser:
                if a.losare in _STODDA_MARK_LOSARE:
                    vald = a
                    break
    else:
        for a in analyser:
            if a.id == sokt:
                vald = a
                break
        if vald is None:
            kand_losare = sokt if sokt.startswith("dagsljus.") else f"dagsljus.{sokt}"
            for a in analyser:
                if a.losare in (sokt, kand_losare):
                    vald = a
                    break

    if vald is None or vald.losare not in _STODDA_MARK_LOSARE:
        etikett = sokt or "sol"
        raise FlodenWebbFel(
            f"Projektet saknar stödd mark-dagsljusanalys för '{etikett}'.",
            status_kod=404,
        )
    try:
        return vald, hamta_losare(vald.losare)
    except LosarFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=404) from exc


def _materialisera(
    kv: KartverktygTjanst,
    mall: Mall,
    projekt: str,
    scenario_id: str | None,
) -> tuple[str, RutScenario, tuple[Any, ...]]:
    cache = kv.fragor.cache()
    scen_in = (scenario_id or "").strip()

    try:
        if scen_in in ("", "nulage", "fore"):
            spec_id = (
                mall.fore_id
                if mall.fore_id in mall.fraga.scenarier
                else next(iter(mall.fraga.scenarier))
            )
            spec = mall.fraga.scenarier[spec_id]
            scen_obj = materialisera_scenario(spec, cache)
            ut_namn = "nulage" if scen_in in ("", "nulage") else "fore"
            nyckel = ("bas", spec_id, str(spec.bas), len(spec.lappar), len(spec.k9))
            return ut_namn, scen_obj, nyckel

        if scen_in in mall.fraga.scenarier:
            spec = mall.fraga.scenarier[scen_in]
            scen_obj = materialisera_scenario(spec, cache)
            nyckel = ("fraga", scen_in, str(spec.bas), len(spec.lappar), len(spec.k9))
            return scen_in, scen_obj, nyckel

        sparat = kv._las(projekt, scen_in)
        andringar = sparat.get("andringar", [])
        k9_per_bas = kv._k9_per_bas(
            {"dagsljus": mall},
            andringar,
            scen_in,
            beskrivning=str(sparat.get("namn", scen_in)),
        )
        plan_sc, _ = k9_per_bas["dagsljus"]
        k9_json = json.dumps(plan_sc.till_dict(), sort_keys=True, ensure_ascii=False)
        k9_hash = hashlib.sha256(k9_json.encode("utf-8")).hexdigest()
        if not plan_sc.andringar:
            spec_id = (
                mall.fore_id
                if mall.fore_id in mall.fraga.scenarier
                else next(iter(mall.fraga.scenarier))
            )
            scen_obj = materialisera_scenario(mall.fraga.scenarier[spec_id], cache)
        else:
            with tempfile.TemporaryDirectory(prefix="floden_k51_") as tmp:
                k9_fil = Path(tmp) / f"{scen_in}.json"
                skriv_scenario(plan_sc, k9_fil)
                scen_obj = materialisera_scenario(
                    ScenarioSpec(id=scen_in, bas=mall.bas, k9=(k9_fil,)),
                    cache,
                )
        return scen_in, scen_obj, ("sparat", scen_in, k9_hash)
    except (ScenarioFel, K9ScenarioFel, RitatFel, GeometriFel) as exc:
        raise FlodenWebbFel(f"Kunde inte materialisera scenariot: {exc}", status_kod=422) from exc


def _mapp_stampel(mapp: Path) -> tuple[tuple[str, int, int], ...]:
    ut: list[tuple[str, int, int]] = []
    for namn in ("terrang.tif", "byggnader.gpkg", "mark.tif"):
        fil = mapp / namn
        try:
            st = fil.stat()
            ut.append((namn, int(st.st_mtime_ns), int(st.st_size)))
        except OSError:
            continue
    return tuple(ut)


def _planera_flerruts_mosaik(
    fokus_rutor: tuple[Ruta, ...],
    grannar: tuple[Ruta, ...],
    cell_m: float,
    radie_m: float,
) -> _FlerrutsPlan:
    """Planerar unionmosaik över flera fokusrutor + grannar utan pixelinläsning."""
    mappar = (*(g.mapp for g in grannar), *(r.mapp for r in fokus_rutor))
    geos = [_las_tile_geo(p) for p in mappar]
    p0 = geos[0].pixelstorlek_x
    faktor_f = cell_m / p0
    if abs(faktor_f - round(faktor_f)) > _TOL or round(faktor_f) < 1:
        raise RutaFel(
            f"cellstorlek_m={cell_m} måste vara en heltalsmultipel av rutornas pixelstorlek {p0}."
        )
    faktor = round(faktor_f)
    for g in geos:
        if abs(g.pixelstorlek_x - p0) > _TOL:
            raise RutaFel("Rutorna har olika pixelstorlek.")
        if g.hojd % faktor or g.bredd % faktor:
            raise RutaFel(
                f"Rastret {g.hojd}x{g.bredd} kan inte omsamplas med faktor {faktor} (inte delbart)."
            )
    ux0 = min(g.x_min for g in geos)
    uy1 = max(g.y_max for g in geos)
    ux1 = max(g.x_max for g in geos)
    uy0 = min(g.y_min for g in geos)
    u_bredd = round((ux1 - ux0) / cell_m)
    u_hojd = round((uy1 - uy0) / cell_m)
    if abs(u_bredd * cell_m - (ux1 - ux0)) > _TOL or abs(u_hojd * cell_m - (uy1 - uy0)) > _TOL:
        raise RutaFel("Mosaikens utsträckning är inte en heltalsmultipel av cellstorleken.")

    rut_boxar: list[tuple[int, int, int, int]] = []
    for g in geos:
        j0f, i0f = (g.x_min - ux0) / cell_m, (uy1 - g.y_max) / cell_m
        j0, i0 = round(j0f), round(i0f)
        if abs(j0f - j0) > _TOL or abs(i0f - i0) > _TOL:
            raise RutaFel("En ruta ligger inte på mosaikens cellraster (förskjutning ej heltal).")
        rut_boxar.append((i0, i0 + g.hojd // faktor, j0, j0 + g.bredd // faktor))

    fokus_boxar = rut_boxar[len(grannar) :]
    er0 = min(b[0] for b in fokus_boxar)
    er1 = max(b[1] for b in fokus_boxar)
    ec0 = min(b[2] for b in fokus_boxar)
    ec1 = max(b[3] for b in fokus_boxar)

    marginal = math.ceil(radie_m / cell_m)
    mr0, mr1 = er0 - marginal, er1 + marginal
    mc0, mc1 = ec0 - marginal, ec1 + marginal
    aktiva = [b for b in rut_boxar if b[1] > mr0 and b[0] < mr1 and b[3] > mc0 and b[2] < mc1]
    ar0 = min(b[0] for b in aktiva)
    ar1 = max(b[1] for b in aktiva)
    ac0 = min(b[2] for b in aktiva)
    ac1 = max(b[3] for b in aktiva)
    kr0 = max(ar0, mr0)
    kr1 = min(ar1, mr1)
    kc0 = max(ac0, mc0)
    kc1 = min(ac1, mc1)

    x0 = ux0 + kc0 * cell_m
    y1 = uy1 - kr0 * cell_m
    bredd = kc1 - kc0
    hojd = kr1 - kr0
    fonster = (er0 - kr0, er1 - kr0, ec0 - kc0, ec1 - kc0)

    placeringar: list[_FlerrutsPlacering] = []
    for mapp, (ti0, ti1, tj0, tj1) in zip(mappar, rut_boxar, strict=True):
        ir0 = max(ti0, kr0)
        ir1 = min(ti1, kr1)
        ic0 = max(tj0, kc0)
        ic1 = min(tj1, kc1)
        if ir0 >= ir1 or ic0 >= ic1:
            continue
        src_r0, src_r1 = ir0 - ti0, ir1 - ti0
        src_c0, src_c1 = ic0 - tj0, ic1 - tj0
        klippt = src_r0 > 0 or src_r1 < (ti1 - ti0) or src_c0 > 0 or src_c1 < (tj1 - tj0)
        klipp_bbox = (
            ux0 + ic0 * cell_m,
            uy1 - ir1 * cell_m,
            ux0 + ic1 * cell_m,
            uy1 - ir0 * cell_m,
        )
        placeringar.append(
            _FlerrutsPlacering(
                mapp=mapp,
                dst_r0=ir0 - kr0,
                dst_r1=ir1 - kr0,
                dst_c0=ic0 - kc0,
                dst_c1=ic1 - kc0,
                src_r0=src_r0,
                src_r1=src_r1,
                src_c0=src_c0,
                src_c1=src_c1,
                klippt=klippt,
                klipp_bbox=klipp_bbox,
            )
        )
    return _FlerrutsPlan(
        faktor=faktor,
        x0=x0,
        y1=y1,
        bredd=bredd,
        hojd=hojd,
        fonster=fonster,
        placeringar=tuple(placeringar),
    )


def _bygg_flerruts_mosaik(
    plan: _FlerrutsPlan,
    cell_m: float,
    oms: Omsampling,
    *,
    vegetation: bool,
    nan_policy: NanPolicy,
) -> Mosaik:
    """Monterar unionmosaiken över flera fokusrutor med samma omsampling som `bygg_mosaik`."""
    hojd, bredd = plan.hojd, plan.bredd
    faktor = plan.faktor
    z = np.full((hojd, bredd), np.nan, dtype=np.float64)
    terrang = np.full((hojd, bredd), np.nan, dtype=np.float32)

    for pl in plan.placeringar:
        t = _lasa_tile(
            pl.mapp,
            vegetation,
            klipp_bbox=pl.klipp_bbox if pl.klippt else None,
            nan_policy=nan_policy,
        )
        z_del = t.z
        t_del = t.terrang
        if pl.klippt:
            z_del = z_del[
                pl.src_r0 * faktor : pl.src_r1 * faktor,
                pl.src_c0 * faktor : pl.src_c1 * faktor,
            ]
            t_del = t_del[
                pl.src_r0 * faktor : pl.src_r1 * faktor,
                pl.src_c0 * faktor : pl.src_c1 * faktor,
            ]
        zc = omsampla(z_del, faktor, oms)
        tc = (
            omsampla(t_del.astype(np.float64), faktor, oms).astype(np.float32)
            if faktor > 1
            else t_del
        )
        z[pl.dst_r0 : pl.dst_r1, pl.dst_c0 : pl.dst_c1] = zc
        terrang[pl.dst_r0 : pl.dst_r1, pl.dst_c0 : pl.dst_c1] = tc
        del z_del, t_del, zc, tc, t

    r0_e, r1_e, c0_e, c1_e = plan.fonster
    egen_nan_mask = np.ascontiguousarray(~np.isfinite(z[r0_e:r1_e, c0_e:c1_e]), dtype=np.bool_)
    if egen_nan_mask.size == 0 or bool(egen_nan_mask.all()):
        raise RutaFel(
            "Fokusområdet saknar giltig höjddata (100 % NaN/nodata). Dagsljus gissar inte höjd."
        )

    alla_saknas = ~np.isfinite(z)
    spann = float(np.nanmax(z) - np.nanmin(z))
    under = float(np.nanmin(z)) - 1000.0
    if bool(alla_saknas.any()):
        z[alla_saknas] = under
    terr_saknas = ~np.isfinite(terrang)
    if bool(terr_saknas.any()):
        terrang[terr_saknas] = np.float32(under)
    del alla_saknas, terr_saknas

    return Mosaik(
        falt=Hojdfalt(z, cell_m, plan.x0, plan.y1, terrang_z_m=terrang),
        fonster=plan.fonster,
        saknade_celler=0,
        hojdspann_m=spann,
        egen_nan_mask=egen_nan_mask,
    )


def _solbana_for_analys(
    losare_namn: str,
    par: Mapping[str, Any],
    lat: float,
    lon: float,
) -> tuple[list[str], float, NDArray[np.float32], NDArray[np.float32]]:
    if losare_namn == "dagsljus.svf_mark":
        return [], 0.0, np.empty(0, dtype="<f4"), np.empty(0, dtype="<f4")

    if losare_namn == "dagsljus.skuggmask_vid_klockslag":
        datum_str = str(par["datum"])
        klockslag = [float(t) for t in par["klockslag"]]
        utc_off = par.get("utc_offset_h")
        offset_h = lon / 15.0 if utc_off is None else float(utc_off)
        try:
            bas_s = np.datetime64(datum_str, "s").astype(np.int64)
            tider = np.array(
                [
                    np.datetime64(0, "s")
                    + np.timedelta64(int(round(bas_s + (t - offset_h) * 3600.0)), "s")
                    for t in klockslag
                ]
            )
            sol_h_k, sol_az_k = solposition(
                tider,
                lat,
                lon,
                refraktion=bool(par["refraktion"]),
            )
        except (SolFel, ValueError) as exc:
            raise FlodenWebbFel(str(exc), status_kod=422) from exc
        return (
            [datum_str],
            1.0,
            np.asarray(sol_h_k, dtype="<f4"),
            np.asarray(sol_az_k, dtype="<f4"),
        )

    datum = [str(d) for d in par["datum"]]
    steg_min = float(par["steg_min"])
    start_h = float(par.get("start_timme", 0.0))
    slut_h = float(par.get("slut_timme", 24.0))
    per_dag = _solpositioner_per_datum(
        datum,
        lat,
        lon,
        steg_min,
        refraktion=bool(par["refraktion"]),
        start_timme=start_h,
        slut_timme=slut_h,
    )
    sol_h = np.concatenate([h for h, _ in per_dag])
    sol_az = np.concatenate([a for _, a in per_dag])
    steg_h = float(steg_min / 60.0 / len(datum))
    return datum, steg_h, np.asarray(sol_h, dtype="<f4"), np.asarray(sol_az, dtype="<f4")


def bygg_dagsljus_snabbskiss(
    app: FlodenApiApp,
    projekt: str,
    *,
    scenario: str | None = None,
    analys: str | None = None,
) -> dict[str, Any]:
    """Bygger (eller hämtar ur cache) ett K51-underlag för WebGPU-snabbskiss av dagsljus."""
    kv = app.kartverktyg
    kalla = kv.kalla(projekt)
    mall = kalla.mallar.get("dagsljus")
    if mall is None:
        raise FlodenWebbFel(f"Projektet '{projekt}' har ingen dagsljusfråga.", status_kod=404)

    analys_obj, losare = _valj_analys(mall, analys)
    try:
        par = losare.validera_parametrar(analys_obj.parametrar)
    except LosarFel as exc:
        raise FlodenWebbFel(str(exc), status_kod=422) from exc

    scen_namn, scen_obj, scen_nyckel = _materialisera(kv, mall, projekt, scenario)
    cell_m = float(par["cellstorlek_m"])
    oms: Omsampling = par["omsampling"]
    veg = bool(par["vegetation"])
    nan_policy: NanPolicy = "fel" if par.get("nan_policy") == "fel" else "maskera"
    radie_m = _radie_m(par)
    klipp_radie_m = _mosaik_klippradie_m(par)
    pav_radie = losare.paverkansradie_m(par)
    sok_radie_m = float(klipp_radie_m if pav_radie is None else pav_radie)
    rmax_celler = float(radie_m / cell_m)
    n_riktningar = int(par["azimutriktningar"])

    fokus = analys_obj.fokus
    fokus_rutor = tuple(r for r in scen_obj.rutor if _inom_fokus(r, fokus))
    if not fokus_rutor and fokus is not None:
        fokus_rutor = tuple(r for r in scen_obj.rutor if _overlappar_fokus(r, fokus))
    if not fokus_rutor:
        raise FlodenWebbFel(
            f"Projektet '{projekt}' saknar K1-rutor inom dagsljusets fokus.",
            status_kod=404,
        )

    fokus_ids = {r.ruta_id for r in fokus_rutor}
    grann_dict: dict[str, Ruta] = {}
    for fr in fokus_rutor:
        for gr in scen_obj.grannar(fr, sok_radie_m):
            if gr.ruta_id not in fokus_ids:
                grann_dict.setdefault(gr.ruta_id, gr)
    grannar = tuple(grann_dict[k] for k in sorted(grann_dict))

    try:
        max_celler = max_dagsljus_celler()
    except (LosarFel, RutaFel) as exc:
        raise FlodenWebbFel(str(exc), status_kod=422) from exc
    dataklass = _dataklass(kalla)
    kodversion = visningsversion(repo_rot=app.fragor.rot)

    rut_stamplar = tuple(
        (r.ruta_id, r.hash, _mapp_stampel(r.mapp)) for r in (*fokus_rutor, *grannar)
    )
    cache_nyckel = (
        projekt,
        scen_namn,
        scen_nyckel,
        analys_obj.id,
        losare.namn,
        json.dumps(par, sort_keys=True, ensure_ascii=False),
        dataklass,
        kodversion,
        max_celler,
        rut_stamplar,
    )

    with _CACHE_LAS:
        traff = _LRU_CACHE.get(cache_nyckel)
        if traff is not None:
            _LRU_CACHE.move_to_end(cache_nyckel)
            return traff

    antal_rutor = len(fokus_rutor) + len(grannar)
    grann_mappar = tuple(g.mapp for g in grannar)

    try:
        flerrut_plan: _FlerrutsPlan | None = None
        if len(fokus_rutor) == 1:
            hojd, bredd = uppskatta_mosaik_form(
                fokus_rutor[0].mapp,
                grann_mappar,
                cell_m,
                radie_m=klipp_radie_m,
            )
        else:
            flerrut_plan = _planera_flerruts_mosaik(
                fokus_rutor,
                grannar,
                cell_m,
                klipp_radie_m,
            )
            hojd, bredd = flerrut_plan.hojd, flerrut_plan.bredd
        kontrollera_dagsljus_celler(hojd * bredd, antal_rutor, max_celler)
    except (LosarFel, RutaFel) as exc:
        raise FlodenWebbFel(str(exc), status_kod=422) from exc

    with _MOSAIK_SEMAFOR:
        try:
            if len(fokus_rutor) == 1:
                mosaik = bygg_mosaik(
                    fokus_rutor[0].mapp,
                    grann_mappar,
                    cell_m,
                    oms,
                    vegetation=veg,
                    radie_m=klipp_radie_m,
                    nan_policy=nan_policy,
                )
            else:
                assert flerrut_plan is not None
                mosaik = _bygg_flerruts_mosaik(
                    flerrut_plan,
                    cell_m,
                    oms,
                    vegetation=veg,
                    nan_policy=nan_policy,
                )
            kontrollera_dagsljus_celler(int(mosaik.falt.z_m.size), antal_rutor, max_celler)
        except (LosarFel, RutaFel) as exc:
            raise FlodenWebbFel(str(exc), status_kod=422) from exc

    r0, r1, c0, c1 = mosaik.fonster
    x_min, y_max = fonster_koordinater(mosaik)
    e, n = mitt_3011((x_min, y_max), (r1 - r0, c1 - c0), mosaik.falt.cell_m)
    lat, lon = lat_lon_fran_3011(e, n)
    datum, steg_h, sol_h_f32, sol_az_f32 = _solbana_for_analys(losare.namn, par, lat, lon)

    z_f32 = np.ascontiguousarray(mosaik.falt.z_m, dtype="<f4")
    ny, nx = z_f32.shape
    fonster_celler = (r1 - r0) * (c1 - c0)
    terrang_payload: dict[str, Any] | None = None
    if (
        mosaik.falt.terrang_z_m is not None
        and fonster_celler > 0
        and fonster_celler <= MAX_TERRANG_CELLER
    ):
        terr_beskuren = np.ascontiguousarray(
            mosaik.falt.terrang_z_m[r0:r1, c0:c1],
            dtype="<f4",
        )
        terrang_payload = _k37_f32(terr_beskuren)

    svar: dict[str, Any] = {
        "format": KONTRAKT,
        "projekt": projekt,
        "scenario": scen_namn,
        "analys": analys_obj.id,
        "markning": MARKNING,
        "berakningsplats": BERAKNINGSPLATS,
        "verifierad_f64": False,
        "dataklass": dataklass,
        "kodversion": kodversion,
        "cell_m": cell_m,
        "nx": int(nx),
        "ny": int(ny),
        "vast_m": float(mosaik.falt.x_min_m),
        "nord_m": float(mosaik.falt.y_max_m),
        "fonster": [int(r0), int(r1), int(c0), int(c1)],
        "rmax_celler": rmax_celler,
        "n_riktningar": n_riktningar,
        "steg_h": steg_h,
        "datum": datum,
        "z_m": _k37_f32(z_f32),
        "sol_hojd_rad": _k37_f32(sol_h_f32),
        "sol_azimut_rad": _k37_f32(sol_az_f32),
    }
    if terrang_payload is not None:
        svar["terrang_m"] = terrang_payload

    with _CACHE_LAS:
        _LRU_CACHE[cache_nyckel] = svar
        _LRU_CACHE.move_to_end(cache_nyckel)
        while len(_LRU_CACHE) > MAX_CACHE_POSTER:
            _LRU_CACHE.popitem(last=False)

    return svar
