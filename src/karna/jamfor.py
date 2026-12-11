"""Jämförelser mellan scenarier (T20): `efter − fore` för ett rasterresultat.

Fungerar likadant för alla domäner så länge resultatet är ett K1-justerat GeoTIFF. Rutvisa
analyser jämförs ruta för ruta och summeras. Undantaget är skuggmasken vid klockslag
(`skuggmask.npy`, en uint8-stapel klockslag × rad × kolumn): den jämförs som antalet valda
klockslag med sol per cell (åtgärdsplan 3.1, L1).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

# Plan importeras bara för typning för att undvika cirkulär import.
from karna.korplan import Jobb, Plan
from karna.resultatcache import ResultatCache
from karna.rutscenario import Ruta
from karna.utredning import Jamforelse


def _agarmask(ruta: Ruta, alla: tuple[Ruta, ...], geo: Any) -> np.ndarray[Any, Any]:
    """Celler som räknas till `ruta` när rutor överlappar (K1 har 25 m överlapp).

    En cell ägs av den ruta där cellens mittpunkt ligger djupast inne (störst minsta
    avstånd till kanten); lika djup avgörs av ruta-id. Ytor räknas då en gång.
    """
    kol = geo.x_min + (np.arange(geo.bredd) + 0.5) * geo.pixelstorlek_x
    rad = geo.y_max - (np.arange(geo.hojd) + 0.5) * geo.pixelstorlek_y
    x, y = np.meshgrid(kol, rad)

    def djup(r: Ruta) -> np.ndarray[Any, Any]:
        return np.asarray(
            np.minimum(np.minimum(x - r.x_min, r.x_max - x), np.minimum(y - r.y_min, r.y_max - y))
        )

    egen = djup(ruta)
    agd = np.ones(egen.shape, dtype=bool)
    for annan in alla:
        if annan.ruta_id == ruta.ruta_id or ruta.avstand_m(annan) > 0.0:
            continue
        d = djup(annan)
        if annan.ruta_id < ruta.ruta_id:
            agd &= egen > d
        else:
            agd &= egen >= d
    return agd


class JamforFel(Exception):
    """Fel vid jämförelse mellan scenarier."""


ICKE_RASTER_UTDATA: dict[str, tuple[str, ...]] = {
    "buller.hybrid": ("fasad_buller", "buller_sammanfattning", "flagga_mask"),
    "buller.nord2000": ("fasad_buller", "buller_sammanfattning"),
    "buller.skiss": ("fasad_buller", "buller_sammanfattning", "flagga_mask"),
    "dagsljus.horisont": ("horisont", "horisont_meta"),
    "dagsljus.skuggmask_vid_klockslag": ("skuggmask_meta",),
    "dagsljus.soltimmar_fasad": ("soltimmar_fasad",),
    "dagsljus.vsc_fasad": ("vsc",),
    "ekologi.konnektivitet": ("ekologi",),
    "luft.halt": ("timserie",),
    "luft.mkn": ("mkn",),
    "vatten.dynamik": ("tidsserie", "tidssteg"),
}
"""Lösare -> utdataroller som inte är raster (csv, json, geojson, npy/npz) och inte kan jämföras.
Övriga roller i `utdataroller` är GeoTIFF, utom `skuggmask` som jämförs särskilt (se ovan)."""


_OSAKER_DATA = ("osaker_data",)
VALFRIA_RASTER_UTDATA: dict[str, tuple[str, ...]] = {
    "dagsljus.horisont": _OSAKER_DATA,
    "dagsljus.skuggmask_vid_klockslag": _OSAKER_DATA,
    "dagsljus.soltimmar_fasad": _OSAKER_DATA,
    "dagsljus.soltimmar_mark": _OSAKER_DATA,
    "dagsljus.soltimmar_sammanhangande": _OSAKER_DATA,
    "dagsljus.svf_mark": _OSAKER_DATA,
    "dagsljus.vsc_fasad": _OSAKER_DATA,
    "vatten.statisk_fyllning": ("slutsanka",),
}
"""Lösare -> GeoTIFF som lösaren skriver ibland men inte alltid (därför inte i `utdataroller`):
`osaker_data.tif` när höjddata saknas (dagsljus), `slutsanka.tif` när slutna områden finns."""


def jamforbara_utdata(losare: str, utdataroller: tuple[str, ...]) -> tuple[str, ...]:
    """De utdata från lösaren som går att jämföra före/efter (raster), i ordning."""
    icke = ICKE_RASTER_UTDATA.get(losare, ())
    valfria = VALFRIA_RASTER_UTDATA.get(losare, ())
    return tuple(r for r in (*utdataroller, *valfria) if r not in icke)


def jamforbar_utdata(losare: str, utdataroller: tuple[str, ...], roll: str) -> str | None:
    """`None` om rollen går att jämföra före/efter, annars en mening om varför inte."""
    jamforbara = jamforbara_utdata(losare, utdataroller)
    if roll in jamforbara:
        return None
    orsak = (
        f"utdatan '{roll}' är inte ett raster"
        if roll in ICKE_RASTER_UTDATA.get(losare, ())
        else f"lösaren har ingen utdata '{roll}'"
    )
    lista = ", ".join(jamforbara) if jamforbara else "inga"
    return f"{orsak}. Jämförbara utdata för '{losare}': {lista}"


def _utdatafil(j: Jobb, cache: ResultatCache, roll: str) -> Path:
    filer = j.utdata.get("filer", {})
    if roll not in filer:
        raise JamforFel(
            f"Jämförelse: {j.etikett} har ingen utdata '{roll}'. Finns: {sorted(filer)}."
        )
    return cache.jobbmapp(j.nyckel) / "utdata" / str(filer[roll]["fil"])


def _las_skuggmask(j: Jobb, cache: ResultatCache) -> tuple[np.ndarray[Any, Any], Any, Any]:
    """Antal valda klockslag med sol per cell (NaN utan höjddata), rutnätet ur metafilen och
    datum och klockslag (före och efter måste gälla samma tider)."""
    from testsvit.k1_io import GeoTransformInfo

    mask = np.load(_utdatafil(j, cache, "skuggmask"), allow_pickle=False)
    meta = json.loads(_utdatafil(j, cache, "skuggmask_meta").read_text(encoding="utf-8"))
    tider = (meta.get("datum"), tuple(meta.get("klockslag", ())))
    if mask.ndim != 3 or mask.shape[0] != len(tider[1]):
        raise JamforFel(
            f"Jämförelse: skuggmasken för {j.etikett} har formen {mask.shape} "
            f"men {len(tider[1])} klockslag."
        )
    nodata = int(meta.get("nodata", 255))
    sol = np.count_nonzero(mask == 1, axis=0).astype(np.float64)
    sol[np.any(mask == nodata, axis=0)] = np.nan
    cell = float(meta["cellstorlek_m"])
    geo = GeoTransformInfo(
        bredd=int(mask.shape[2]),
        hojd=int(mask.shape[1]),
        x_min=float(meta["x_min_m"]),
        y_max=float(meta["y_max_m"]),
        pixelstorlek_x=cell,
        pixelstorlek_y=cell,
        epsg=int(meta.get("epsg", 3011)),
        dtype="float64",
    )
    return sol, geo, tider


def _las_raster(j: Jobb, cache: ResultatCache, roll: str) -> tuple[Any, Any, Any]:
    from testsvit.k1_io import las_geotiff

    fil = _utdatafil(j, cache, roll)
    if roll == "skuggmask" and fil.name.lower().endswith(".npy"):
        return _las_skuggmask(j, cache)
    if not fil.name.lower().endswith((".tif", ".tiff")):
        raise JamforFel(f"Jämförelse stöder bara GeoTIFF, '{roll}' är {fil.name}.")
    arr, geo = las_geotiff(fil)
    return arr, geo, None


def kor_jamforelse(
    jf: Jamforelse, plan: Plan, cache: ResultatCache, utmapp: Path
) -> dict[str, Any]:
    """Skriver differensraster och returnerar mått för sammanställningen."""
    from testsvit.k1_io import skriv_geotiff

    fore = {(j.ruta.ruta_id if j.ruta else "*"): j for j in plan.jobb_for(jf.analys, jf.fore)}
    efter = {(j.ruta.ruta_id if j.ruta else "*"): j for j in plan.jobb_for(jf.analys, jf.efter)}
    if set(fore) != set(efter):
        raise JamforFel(
            f"Jämförelse {jf.analys}: scenarierna '{jf.fore}' och '{jf.efter}' har olika rutor "
            f"({sorted(fore)} mot {sorted(efter)})."
        )
    namn = f"{jf.analys}_{jf.utdata}_{jf.efter}_minus_{jf.fore}"
    mal = utmapp / namn
    mal.mkdir(parents=True, exist_ok=True)

    max_okning = 0.0
    max_minskning = 0.0
    yta_okning_m2 = 0.0
    yta_minskning_m2 = 0.0
    oforandrade_rutor = 0
    per_ruta: dict[str, dict[str, float]] = {}
    for rid in sorted(fore):
        jf_f, jf_e = fore[rid], efter[rid]
        if jf_f.nyckel == jf_e.nyckel:
            oforandrade_rutor += 1
        a_raw, geo_a, tider_a = _las_raster(jf_f, cache, jf.utdata)
        b_raw, geo_b, tider_e = _las_raster(jf_e, cache, jf.utdata)
        if tider_a != tider_e:
            raise JamforFel(
                f"Jämförelse {namn}/{rid}: före och efter gäller olika datum eller klockslag "
                f"({tider_a} mot {tider_e})."
            )
        if (
            geo_a.bredd,
            geo_a.hojd,
            geo_a.x_min,
            geo_a.y_max,
            geo_a.pixelstorlek_x,
            geo_a.pixelstorlek_y,
        ) != (
            geo_b.bredd,
            geo_b.hojd,
            geo_b.x_min,
            geo_b.y_max,
            geo_b.pixelstorlek_x,
            geo_b.pixelstorlek_y,
        ):
            raise JamforFel(f"Jämförelse {namn}/{rid}: rastren har olika georeferens.")
        a = np.asarray(a_raw, dtype=np.float64)
        b = np.asarray(b_raw, dtype=np.float64)
        giltig = np.isfinite(a) & np.isfinite(b)
        diff = np.where(giltig, b - a, np.nan)
        giltig &= np.isfinite(diff)
        cell_m2 = geo_a.pixelstorlek_x * geo_a.pixelstorlek_y
        if jf_e.ruta is not None:
            giltig = giltig & _agarmask(jf_e.ruta, jf_e.scenario.rutor, geo_a)
        upp = giltig & (diff > jf.troskel)
        ned = giltig & (diff < -jf.troskel)
        if np.any(giltig):
            giltiga_diff = diff[giltig]
            r_max = float(np.max(giltiga_diff))
            r_min = float(np.min(giltiga_diff))
        else:
            r_max = 0.0
            r_min = 0.0
        per_ruta[rid] = {
            "max_okning": max(r_max, 0.0),
            "max_minskning": max(-r_min, 0.0),
            "yta_okning_m2": float(np.count_nonzero(upp)) * cell_m2,
            "yta_minskning_m2": float(np.count_nonzero(ned)) * cell_m2,
        }
        max_okning = max(max_okning, r_max)
        max_minskning = max(max_minskning, -r_min)
        yta_okning_m2 += per_ruta[rid]["yta_okning_m2"]
        yta_minskning_m2 += per_ruta[rid]["yta_minskning_m2"]
        filnamn = "diff.tif" if rid == "*" else f"{rid}.tif"
        skriv_geotiff(
            mal / filnamn,
            np.asarray(diff, dtype=np.float32),
            x_min=geo_a.x_min,
            y_max=geo_a.y_max,
            pixelstorlek=geo_a.pixelstorlek_x,
        )

    return {
        "namn": namn,
        "analys": jf.analys,
        "utdata": jf.utdata,
        "fore": jf.fore,
        "efter": jf.efter,
        "troskel": jf.troskel,
        "max_okning": max_okning,
        "max_minskning": max_minskning,
        "yta_okning_m2": yta_okning_m2,
        "yta_minskning_m2": yta_minskning_m2,
        "rutor": len(fore),
        "rutor_med_samma_nyckel": oforandrade_rutor,
        "per_ruta": per_ruta,
        "mapp": str(mal),
    }
