# ruff: noqa: E501
"""CLI-verktyg för T09b / Etapp 4 (A1): lika-mot-lika skyfallskörning och validering mot referensdata.

Stöder två lägen:
1. **End-to-end 2D lika-mot-lika (`--k1-rutor` eller `--geografi-rot` + `--geografi`):**
   Kör `tvad.lokal_troghet.kor_2d_lokal_troghet` (spikfri kantkonsistent hastighet) med vald profil
   (`--profil konservativ|smhi_lik|mike21_matchad`), hård fysikalisk rimlighetskontroll
   (`vatten.rimlighet.kontrollera_skyfall_rimlighet`, tak `15,0 m/s`, `0` spikar), skriver K6-raster
   och utvärderar mot Joels gällande godkännandegränser (2026-12-04, ersätter `A13` från 2026-11-29).
2. **Ren raster-/kontrollpunktsjämförelse (`--floden-raster`, bakåtkompatibelt):**
   Jämför ett befintligt `max_djup.tif` mot externt referensraster (`--ref-raster`) och/eller
   kommunala kontrollpunkter (`--ref-punkter`, t.ex. `data/referens/goteborg_checkpoints.json`).

Tredelad särredovisning i utdata:
- (a) Kretslopp & vatten MIKE 21-kontrollpunkter (`goteborg_checkpoints.json`)
- (b) SMHI 2026 10 m LISFLOOD-FP (`--ref-kalla smhi_2026`)
- (c) Äldre LstO-lågpunktskartering (`--ref-kalla lsto_lagpunkter`, märkt som ej fullvärdigt facit)

Exempel (skarp 2D lika-mot-lika på Göteborgs lokala K1-rutor):
    PYTHONPATH=src:. python tools/jamfor_smhi_skyfall.py \\
        --geografi-rot /sökväg/data/lokal/geo --geografi goteborg-test \\
        --rutor mm_-210000_6413500 mm_-210000_6414000 mm_-210500_6413500 mm_-210500_6414000 \\
        --profil mike21_matchad --omrade haga \\
        --ref-punkter data/referens/goteborg_checkpoints.json \\
        --subgrid-faktor 10 \\
        --ut-json utdata/e4_haga_mike21.json --ut-md utdata/e4_haga_mike21.md
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import rasterio
from numpy.typing import NDArray
from pyproj import CRS, Transformer
from rasterio.transform import Affine
from rasterio.warp import Resampling, reproject

from benchmark.format import maskininfo, skapa_dokument
from gemensamt.hash import sha256_fil
from gemensamt.manifest import hamta_kodversion
from gemensamt.regn import generera_cds_regn
from karna.geometri import las_mark, las_markslag
from mark_forluster.parametrar import (
    BYGGNAD,
    GRAS,
    GRONT_TAK,
    GRUS,
    HARDGJORT,
    MARKSLAG_NAMN,
    SKOG,
    TAK,
    VATTEN,
    effektiv_markparametrar,
    normalisera_jordart,
)
from sankgraf.takvatten import TakPolygon, bygg_takvatten, las_takpolygoner
from testsvit.k1_io import GeoTransformInfo, skriv_geotiff
from tvad.kalltermer import Avtappning, Infiltration2D, Kalltermer
from tvad.lokal_troghet import kor_2d_lokal_troghet
from vatten.rimlighet import (
    MAX_FYSIKALISK_HASTIGHET_M_S,
    RimlighetsRapport,
    kontrollera_skyfall_rimlighet,
)

STANDARD_TROSKLAR_M: tuple[float, ...] = (0.05, 0.10, 0.30, 0.50)
VATTEN_MARKSLAG_KODER: frozenset[int] = frozenset({8, 9})
GENOMSLAPPLIGA_MARKSLAG: frozenset[int] = frozenset({GRONT_TAK, GRAS, SKOG, GRUS})

GILTIGA_PROFILER: tuple[str, ...] = ("konservativ", "smhi_lik", "mike21_matchad")
GILTIGA_REF_KALLOR: tuple[str, ...] = ("auto", "smhi_2026", "lsto_lagpunkter", "annan")
GILTIGA_SMHI_AVDRAG_LAGEN: tuple[str, ...] = ("initial", "avtappning")
GILTIGA_UTVARDERINGSTYPER: tuple[str, ...] = ("punkt", "omrade_max")

DJUPKLASS_ETIKETTER: tuple[str, ...] = ("< 0,1 m", "0,1–0,3 m", "0,3–0,5 m", "> 0,5 m")

# Joels gällande godkännandegränser för skyfall (2026-12-04, docs/BESLUT.md & docs/VALIDERING.md;
# ersätter tidigare A13-gränser från 2026-11-29).
# Får inte ändras av agenter för att få ett test eller en körning att gå igenom.
A13_SKYFALL_GRANSER: dict[str, Any] = {
    "max_volymfel_rel": 0.001,  # < 0,1 %
    "max_fysikalisk_hastighet_m_s": MAX_FYSIKALISK_HASTIGHET_M_S,  # <= 15,0 m/s
    "max_hastighetsspikar": 0,
    "kontrollpunkter_tolerans_m": 0.10,  # ± 0,10 m mot facit
    "kontrollpunkter_min_andel_inom_tolerans": 0.80,  # >= 80 %
    "djupklass_granser_m": (0.10, 0.30, 0.50),  # < 0,1; 0,1–0,3; 0,3–0,5; > 0,5 m
    "djupklass_min_andel_samma": 0.80,  # >= 80 % i samma djupklass
    "djupklass_max_mer_an_en_klass_for_lag": 0,  # 0 punkter > 1 klass för låg
    "riktning_troskel_m": 0.05,  # rätt tecken före/efter där facit ändras > 0,05 m
    "medianfel_min_m": 0.0,  # medianfel >= 0,0 (aldrig negativt)
    # Informativa SMHI-polygonmått (behålls för tredelad särredovisning):
    "smhi_troskel_m": 0.20,
    "smhi_min_iou": 0.55,
    "smhi_min_recall": 0.80,
    # Bakåtkompatibel informativ nyckel (tidigare 2026-11-29):
    "mike21_intervall_marginal_m": 0.05,
}

# Matchade MIKE 21 / P110-parametrar per Göteborgsområde enligt data/referens/goteborg_checkpoints.json.
_MIKE21_OMRADESPARAM: dict[str, dict[str, Any]] = {
    "haga": {
        "aterkomsttid_ar": 100.0,
        "varaktighet_min": 60.0,
        "klimatfaktor": 1.25,
        "avtappning_mm_h": 20.0,
        "jordart": "moran",
        "initial_hardgjort_mm": 1.0,
        "initial_genomslapplig_mm": 2.0,
        "kalla": "Svenskt Vatten P110 (100-årsregn, kf 1,25, 10-årsledning 20 mm/h + Green–Ampt)",
    },
    "lindholmen": {
        "aterkomsttid_ar": 100.0,
        "varaktighet_min": 60.0,
        "klimatfaktor": 1.25,
        "avtappning_mm_h": 20.0,
        "jordart": "lera",
        "initial_hardgjort_mm": 1.0,
        "initial_genomslapplig_mm": 2.0,
        "kalla": (
            "Göteborgs Stad, Kretslopp och vatten (Plejadgatan 2025-02-27): "
            "klimatanpassat 100-årsregn (kf 1,25 enl. P110) med avdrag för 10-årsledning "
            "(schablon 20 mm/h; 10 min intensitet 228 l/(s·ha)) + Green–Ampt (lera)"
        ),
    },
    "guldheden": {
        "aterkomsttid_ar": 100.0,
        "varaktighet_min": 60.0,
        "klimatfaktor": 1.25,
        "avtappning_mm_h": 20.0,
        "jordart": "moran",
        "initial_hardgjort_mm": 1.0,
        "initial_genomslapplig_mm": 2.0,
        "kalla": (
            "Göteborgs Stad, Kretslopp och vatten (Doktor Allards gata 2021/2022 & "
            "Guldhedsgatan 2021-12-15): 100-årsregn (kf 1,25 enl. P110), "
            "10-årsledning (20 mm/h) + Green–Ampt (morän)"
        ),
    },
}


def _rent_tal(varde: float | int | None) -> float | None:
    if varde is None:
        return None
    f = float(varde)
    return f if math.isfinite(f) else None


def _valfritt_tal(ra: Any) -> float | None:
    if ra is None:
        return None
    if isinstance(ra, str):
        s = ra.strip()
        if not s:
            return None
        v = float(s)
    elif isinstance(ra, bool):
        raise ValueError(f"Ogiltigt talvärde: {ra!r}")
    else:
        v = float(ra)
    if not math.isfinite(v):
        raise ValueError(f"Icke-ändligt talvärde: {ra!r}")
    return v


def bygg_profil_konfig(
    profil: str,
    *,
    omrade: str | None = None,
    ref_punkter_fil: Path | None = None,
    varaktighet_min: float | None = None,
    klimatfaktor: float | None = None,
    avtappning_mm_h: float | None = None,
    jordart: str | None = None,
    smhi_avdrag_lage: str = "initial",
    takvatten: bool = True,
) -> dict[str, Any]:
    """Bygger deterministisk parameterkonfiguration för `konservativ`, `smhi_lik` eller `mike21_matchad`."""
    if profil not in GILTIGA_PROFILER:
        raise ValueError(f"Ogiltig profil {profil!r}. Giltiga: {', '.join(GILTIGA_PROFILER)}.")
    if smhi_avdrag_lage not in GILTIGA_SMHI_AVDRAG_LAGEN:
        raise ValueError(
            f"Ogiltigt smhi_avdrag_lage {smhi_avdrag_lage!r}. "
            f"Giltiga: {', '.join(GILTIGA_SMHI_AVDRAG_LAGEN)}."
        )

    cp_meta: dict[str, Any] = {}
    if ref_punkter_fil is not None and ref_punkter_fil.is_file() and ref_punkter_fil.suffix.lower() == ".json":
        ra = json.loads(ref_punkter_fil.read_text(encoding="utf-8"))
        if isinstance(ra, Mapping):
            cp_meta = dict(ra)

    omr_nyckel = (omrade or "").strip().lower()

    if profil == "konservativ":
        return {
            "profil": "konservativ",
            "beskrivning": (
                "Konservativ baslinje (Flodens förval): 0 mm/h ledningsavdrag och "
                "ingen markinfiltration (fullt ledningsnät, vattenmättad mark)."
            ),
            "aterkomsttid_ar": 100.0,
            "varaktighet_min": float(varaktighet_min if varaktighet_min is not None else 60.0),
            "klimatfaktor": float(klimatfaktor if klimatfaktor is not None else 1.25),
            "avtappning_mm_h": float(avtappning_mm_h if avtappning_mm_h is not None else 0.0),
            "avtappning_endast_hardgjort": False,
            "infiltration_aktiv": False,
            "jordart": None,
            "initial_hardgjort_mm": 0.0,
            "initial_genomslapplig_mm": 0.0,
            "smhi_avdrag_lage": None,
            "takvatten": bool(takvatten),
            "kalla": "Floden standard (konservativ baslinje, 0 förluster).",
        }

    if profil == "smhi_lik":
        smhi_meta = cp_meta.get("smhi_skyfallskartering_2026")
        if not isinstance(smhi_meta, Mapping):
            smhi_meta = {}
        regntid_h = float(smhi_meta.get("regntid_h", 6.0))
        schablon_mm = float(smhi_meta.get("schablonavdrag_hardgjort_mm", 18.0))
        schablon_mm_h = float(smhi_meta.get("schablonavdrag_mm_h", 3.0))
        kf_meta = smhi_meta.get("klimatfaktorer")
        std_kf = float(kf_meta.get("rcp45", 1.2)) if isinstance(kf_meta, Mapping) else 1.2
        eff_varakt = float(varaktighet_min if varaktighet_min is not None else regntid_h * 60.0)
        eff_kf = float(klimatfaktor if klimatfaktor is not None else std_kf)
        eff_jord = normalisera_jordart(jordart or "moran")
        if smhi_avdrag_lage == "initial":
            eff_init_hard = schablon_mm
            eff_avt = float(avtappning_mm_h if avtappning_mm_h is not None else 0.0)
            avdrag_beskr = (
                f"{schablon_mm:g} mm initialt schablonavdrag på hårdgjorda ytor"
                + (f" + {eff_avt:g} mm/h avtappning" if eff_avt > 0.0 else "")
            )
        else:
            eff_init_hard = 0.0
            eff_avt = float(avtappning_mm_h if avtappning_mm_h is not None else schablon_mm_h)
            avdrag_beskr = (
                f"{eff_avt:g} mm/h kontinuerligt ledningsavdrag på hårdgjorda ytor "
                f"(motsvarar {eff_avt * (eff_varakt / 60.0):.1f} mm under {eff_varakt / 60.0:g} h)"
            )
        return {
            "profil": "smhi_lik",
            "beskrivning": (
                f"SMHI 2026-lik jämförelseprofil: {avdrag_beskr} samt Green–Ampt-infiltration "
                f"({eff_jord}) på genomsläpplig mark."
            ),
            "aterkomsttid_ar": 100.0,
            "varaktighet_min": eff_varakt,
            "klimatfaktor": eff_kf,
            "avtappning_mm_h": eff_avt,
            "avtappning_endast_hardgjort": True,
            "infiltration_aktiv": True,
            "jordart": eff_jord,
            "initial_hardgjort_mm": eff_init_hard,
            "initial_genomslapplig_mm": 2.0,
            "smhi_avdrag_lage": smhi_avdrag_lage,
            "takvatten": bool(takvatten),
            "kalla": (
                "SMHI Riskkartering för skyfall 2026 (LISFLOOD-FP v8.2.1): "
                f"{schablon_mm:g} mm avdrag hårdgjort ({schablon_mm_h:g} mm/h × {regntid_h:g} h) "
                f"+ Green–Ampt ({eff_jord})."
            ),
        }

    # profil == "mike21_matchad"
    bas = dict(_MIKE21_OMRADESPARAM.get(omr_nyckel, _MIKE21_OMRADESPARAM["haga"]))
    eff_jord = normalisera_jordart(jordart or str(bas["jordart"]))
    eff_avt = float(avtappning_mm_h if avtappning_mm_h is not None else bas["avtappning_mm_h"])
    eff_varakt = float(varaktighet_min if varaktighet_min is not None else bas["varaktighet_min"])
    eff_kf = float(klimatfaktor if klimatfaktor is not None else bas["klimatfaktor"])
    omr_kallor: list[str] = []
    omr_dict = cp_meta.get("omraden")
    if isinstance(omr_dict, Mapping) and omr_nyckel in omr_dict:
        post = omr_dict[omr_nyckel]
        if isinstance(post, Mapping) and isinstance(post.get("kallor"), list):
            for k in post["kallor"]:
                if isinstance(k, Mapping) and k.get("dokument"):
                    omr_kallor.append(str(k["dokument"]))
    return {
        "profil": "mike21_matchad",
        "beskrivning": (
            f"MIKE 21 / P110-matchad profil ({omr_nyckel or 'generisk'}): 100-årsregn CDS "
            f"{eff_varakt:g} min, kf={eff_kf:g}, {eff_avt:g} mm/h avtappning (10-årsledning) "
            f"+ Green–Ampt ({eff_jord}) på genomsläpplig mark."
        ),
        "aterkomsttid_ar": float(bas["aterkomsttid_ar"]),
        "varaktighet_min": eff_varakt,
        "klimatfaktor": eff_kf,
        "avtappning_mm_h": eff_avt,
        "avtappning_endast_hardgjort": False,
        "infiltration_aktiv": True,
        "jordart": eff_jord,
        "initial_hardgjort_mm": float(bas["initial_hardgjort_mm"]),
        "initial_genomslapplig_mm": float(bas["initial_genomslapplig_mm"]),
        "smhi_avdrag_lage": None,
        "takvatten": bool(takvatten),
        "kalla": str(bas["kalla"]),
        "utredningskallor": omr_kallor,
    }


def bygg_profil_kalltermer(
    markslag: NDArray[np.uint8],
    profil_konfig: Mapping[str, Any],
) -> Kalltermer | None:
    """Konstruerar cellvisa `tvad.kalltermer.Kalltermer` (`Infiltration2D` + `Avtappning`) för profilen."""
    ms = np.asarray(markslag, dtype=np.uint8)
    avt_mm_h = float(profil_konfig.get("avtappning_mm_h", 0.0))
    inf_aktiv = bool(profil_konfig.get("infiltration_aktiv", False))

    avtappning: Avtappning | None = None
    if avt_mm_h > 0.0:
        kap = np.zeros(ms.shape, dtype=np.float64)
        if bool(profil_konfig.get("avtappning_endast_hardgjort", False)):
            mask = (ms == HARDGJORT) | (ms == TAK)
        else:
            mask = (ms != VATTEN) & (ms != BYGGNAD)
        kap[mask] = avt_mm_h
        if bool(np.any(kap > 0.0)):
            avtappning = Avtappning(
                kap,
                brunnar_igensatta_andel=0.0,
                kalla=str(profil_konfig.get("kalla", profil_konfig["profil"])),
            )

    infiltration: Infiltration2D | None = None
    if inf_aktiv:
        jordart = str(profil_konfig["jordart"])
        init_hard = float(profil_konfig.get("initial_hardgjort_mm", 0.0))
        init_genom = float(profil_konfig.get("initial_genomslapplig_mm", 2.0))
        ksat = np.zeros(ms.shape, dtype=np.float64)
        psi = np.zeros(ms.shape, dtype=np.float64)
        dth = np.zeros(ms.shape, dtype=np.float64)
        init = np.zeros(ms.shape, dtype=np.float64)
        for kod in np.unique(ms):
            kod_i = int(kod)
            p = effektiv_markparametrar(kod_i, jordart)
            m = ms == kod
            ksat[m] = p.ksat_mm_h
            psi[m] = p.psi_m
            dth[m] = p.delta_theta
            if kod_i in (HARDGJORT, TAK):
                init[m] = init_hard
            elif kod_i in (VATTEN, BYGGNAD):
                init[m] = 0.0
            else:
                init[m] = init_genom * p.initial_faktor
        infiltration = Infiltration2D(
            ksat_mm_h=ksat,
            psi_m=psi,
            delta_theta=dth,
            initial_mm=init,
            kalla=f"{profil_konfig['profil']}:{jordart}",
        )

    if avtappning is None and infiltration is None:
        return None
    return Kalltermer(avtappning=avtappning, infiltration=infiltration)


def sammanfatta_markslag(markslag: NDArray[np.uint8]) -> dict[str, Any]:
    """Deterministisk markslagsfördelning och flagga för om genomsläpplig mark finns klassad."""
    ms = np.asarray(markslag, dtype=np.uint8)
    tot = int(ms.size)
    vals, cnts = np.unique(ms, return_counts=True)
    fordelning: dict[str, dict[str, Any]] = {}
    n_genom = 0
    for v, c in zip(vals, cnts, strict=True):
        kod = int(v)
        antal = int(c)
        namn = MARKSLAG_NAMN.get(kod, f"okand_{kod}")
        fordelning[f"{kod}:{namn}"] = {
            "kod": kod,
            "namn": namn,
            "celler": antal,
            "andel_pct": round(100.0 * antal / tot, 2) if tot > 0 else 0.0,
        }
        if kod in GENOMSLAPPLIGA_MARKSLAG:
            n_genom += antal
    return {
        "totalt_celler": tot,
        "genomslappliga_celler": n_genom,
        "har_genomslapplig_mark": n_genom > 0,
        "klasser": fordelning,
    }


def _losa_geografi_rutor(
    geografi_rot: Path,
    geografi_id: str,
    *,
    version: str | None = None,
    rutnamn: Sequence[str] | None = None,
) -> tuple[list[Path], str]:
    """Läser K1-rutsökvägar skrivskyddat ur en lokal geografimapp (`manifest.json` + `_lager/`)."""
    geo_mapp = geografi_rot / geografi_id
    if not geo_mapp.is_dir():
        raise FileNotFoundError(f"Geografimappen saknas: {geo_mapp}")
    if version is None:
        versioner = sorted(
            (p.name for p in geo_mapp.iterdir() if p.is_dir() and p.name.startswith("v")),
            key=lambda s: int(s[1:]) if s[1:].isdigit() else -1,
        )
        if not versioner:
            raise FileNotFoundError(f"Inga versioner hittades i {geo_mapp}")
        vald_ver = versioner[-1]
    else:
        vald_ver = version
    manifest_fil = geo_mapp / vald_ver / "manifest.json"
    if not manifest_fil.is_file():
        raise FileNotFoundError(f"Geografimanifest saknas: {manifest_fil}")
    manifest = json.loads(manifest_fil.read_text(encoding="utf-8"))
    k1_sha = str(manifest["lager"]["k1_rutnat"]["sha256"])
    k1_rot = geografi_rot / "_lager" / k1_sha
    if not k1_rot.is_dir():
        raise FileNotFoundError(f"K1-lagerkatalog saknas: {k1_rot}")
    if rutnamn:
        valda = [k1_rot / r for r in rutnamn]
    else:
        valda = [k1_rot / r for r in manifest["lager"]["k1_rutnat"]["rutor"]]
    for p in valda:
        if not p.is_dir():
            raise FileNotFoundError(f"K1-ruta saknas: {p}")
    return valda, f"{geografi_id}@{vald_ver}"


def sammanfoga_k1_rutor(
    rutor: Sequence[Path],
) -> tuple[NDArray[np.float32], NDArray[np.uint8], GeoTransformInfo, tuple[TakPolygon, ...]]:
    """Sammanfogar en eller flera K1-rutor (samma upplösning, EPSG:3011) till ett 2D-rutnät."""
    if not rutor:
        raise ValueError("Minst en K1-ruta krävs.")
    inlasta: list[tuple[NDArray[np.float32], NDArray[np.uint8], GeoTransformInfo, Path]] = []
    tak_karta: dict[str, TakPolygon] = {}
    for mapp in rutor:
        z, geo = las_mark(mapp)
        ms, _ = las_markslag(mapp)
        inlasta.append((z, ms, geo, mapp))
        bygg_fil = mapp / "byggnader.gpkg"
        if bygg_fil.is_file():
            for tp in las_takpolygoner(bygg_fil):
                tak_karta.setdefault(tp.byggnad_id, tp)

    px = float(inlasta[0][2].pixelstorlek_x)
    epsg = int(inlasta[0][2].epsg)
    for _, _, g, mapp in inlasta:
        if abs(float(g.pixelstorlek_x) - px) > 1e-6 or abs(float(g.pixelstorlek_y) - px) > 1e-6:
            raise ValueError(f"Rutan {mapp} har avvikande cellstorlek mot {px} m.")

    x_min = min(float(g.x_min) for _, _, g, _ in inlasta)
    x_max = max(float(g.x_max) for _, _, g, _ in inlasta)
    y_min = min(float(g.y_min) for _, _, g, _ in inlasta)
    y_max = max(float(g.y_max) for _, _, g, _ in inlasta)

    bredd = int(round((x_max - x_min) / px))
    hojd = int(round((y_max - y_min) / px))
    z_mosaik = np.full((hojd, bredd), np.nan, dtype=np.float32)
    ms_mosaik = np.zeros((hojd, bredd), dtype=np.uint8)

    for z, ms, g, _ in inlasta:
        c0 = int(round((float(g.x_min) - x_min) / px))
        r0 = int(round((y_max - float(g.y_max)) / px))
        h_r, b_r = z.shape
        z_mosaik[r0 : r0 + h_r, c0 : c0 + b_r] = z
        ms_mosaik[r0 : r0 + h_r, c0 : c0 + b_r] = ms

    mosaik_geo = GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=x_min,
        y_max=y_max,
        pixelstorlek_x=px,
        pixelstorlek_y=px,
        epsg=epsg,
        dtype="float32",
    )
    takpolygoner = tuple(tak_karta[bid] for bid in sorted(tak_karta))
    return z_mosaik, ms_mosaik, mosaik_geo, takpolygoner


def _hitta_yttre_rutor_for_jamforelse(
    rutor: Sequence[Path],
    mal_geo: GeoTransformInfo,
    *,
    buffert_rutor: int = 1,
) -> list[Path]:
    """Hittar angränsande yttre K1-rutor i samma lagermapp för `uppstroms_inflode`."""
    valda_abs = {p.resolve() for p in rutor}
    valda_namn = {p.name for p in rutor}
    rotter: list[Path] = []
    for p in rutor:
        par = p.parent
        if par.is_dir() and par not in rotter:
            rotter.append(par)
    if not rotter:
        return []
    rut_b = float(mal_geo.x_max - mal_geo.x_min)
    rut_h = float(mal_geo.y_max - mal_geo.y_min)
    with rasterio.open(rutor[0] / "mark.tif") as ds0:
        b0 = ds0.bounds
        steg_x = max(1.0, float(b0.right - b0.left))
        steg_y = max(1.0, float(b0.top - b0.bottom))
    max_gap_x = (max(1, int(buffert_rutor)) - 0.5) * steg_x + 1e-3
    max_gap_y = (max(1, int(buffert_rutor)) - 0.5) * steg_y + 1e-3
    del rut_b, rut_h

    funna: list[Path] = []
    sedda: set[Path] = set()
    for rot in rotter:
        for cand in sorted(rot.iterdir()):
            if not (cand.is_dir() and (cand / "mark.tif").is_file()):
                continue
            c_abs = cand.resolve()
            if c_abs in valda_abs or c_abs in sedda or cand.name in valda_namn:
                continue
            try:
                with rasterio.open(cand / "mark.tif") as ds:
                    px = abs(float(ds.transform.a))
                    py = abs(float(ds.transform.e))
                    if (
                        abs(px - float(mal_geo.pixelstorlek_x)) > 1e-6
                        or abs(py - float(mal_geo.pixelstorlek_y)) > 1e-6
                    ):
                        continue
                    b = ds.bounds
                    gap_x = max(0.0, max(float(b.left) - float(mal_geo.x_max), float(mal_geo.x_min) - float(b.right)))
                    gap_y = max(0.0, max(float(b.bottom) - float(mal_geo.y_max), float(mal_geo.y_min) - float(b.top)))
            except (OSError, rasterio.errors.RasterioError):
                continue
            if gap_x <= max_gap_x and gap_y <= max_gap_y:
                sedda.add(c_abs)
                funna.append(cand)
    return funna


def kor_2d_skyfall_for_jamforelse(
    rutor: Sequence[Path],
    *,
    profil: str,
    ut_katalog: Path,
    omrade: str | None = None,
    ref_punkter: Path | None = None,
    varaktighet_min: float | None = None,
    klimatfaktor: float | None = None,
    avtappning_mm_h: float | None = None,
    jordart: str | None = None,
    smhi_avdrag_lage: str = "initial",
    subgrid_faktor: int = 10,
    efterrinning_s: float = 0.0,
    takvatten: bool = True,
    max_fysikalisk_hastighet_m_s: float = MAX_FYSIKALISK_HASTIGHET_M_S,
    uppstroms_inflode: bool = False,
    uppstroms_metod: Literal["tid_area_manning", "grov_2d"] = "tid_area_manning",
    uppstroms_buffert_rutor: int = 1,
    yttre_rutor: Sequence[Path] | None = None,
) -> dict[str, Any]:
    """Kör spikfri `vatten.2d` (`kor_2d_lokal_troghet`) med vald profil + hård rimlighetskontroll."""
    from tvad.uppstroms_inflode import (
        UPPSTROMS_RAND_OPPEN_VARNING,
        RandInflode,
        extrahera_uppstroms_inflode,
    )

    ut_katalog.mkdir(parents=True, exist_ok=True)
    profil_konfig = bygg_profil_konfig(
        profil,
        omrade=omrade,
        ref_punkter_fil=ref_punkter,
        varaktighet_min=varaktighet_min,
        klimatfaktor=klimatfaktor,
        avtappning_mm_h=avtappning_mm_h,
        jordart=jordart,
        smhi_avdrag_lage=smhi_avdrag_lage,
        takvatten=takvatten,
    )

    mark_z, markslag, geo, takpolygoner = sammanfoga_k1_rutor(rutor)
    ms_info = sammanfatta_markslag(markslag)

    regn = generera_cds_regn(
        float(profil_konfig["aterkomsttid_ar"]),
        klimatfaktor=float(profil_konfig["klimatfaktor"]),
        varaktighet_min=float(profil_konfig["varaktighet_min"]),
    )
    slut_tid_s = float(regn.tid_s[-1]) + max(0.0, float(efterrinning_s))

    tak_ford = None
    if bool(profil_konfig["takvatten"]):
        tak_ford = bygg_takvatten(
            mark_z,
            markslag,
            geo,
            byggnader=takpolygoner,
            andel_ledning=0.0,
        )

    kalltermer = bygg_profil_kalltermer(markslag, profil_konfig)

    rand_inflode_obj: RandInflode | None = None
    yttre_rutor_namn: list[str] = []
    if uppstroms_inflode:
        valda_yttre = (
            list(yttre_rutor)
            if yttre_rutor is not None
            else _hitta_yttre_rutor_for_jamforelse(
                rutor, geo, buffert_rutor=int(uppstroms_buffert_rutor)
            )
        )
        yttre_rutor_namn = [p.name for p in valda_yttre]
        if valda_yttre:
            y_z, y_ms, y_geo, y_takpoly = sammanfoga_k1_rutor([*valda_yttre, *rutor])
            y_tak_extra = None
            if bool(profil_konfig["takvatten"]):
                y_tak = bygg_takvatten(
                    y_z, y_ms, y_geo, byggnader=y_takpoly, andel_ledning=0.0
                )
                y_tak_extra = y_tak.extra_area_m2
            y_init_map: dict[int, float] | None = None
            if bool(profil_konfig["infiltration_aktiv"]):
                init_hard = float(profil_konfig.get("initial_hardgjort_mm", 0.0))
                init_genom = float(profil_konfig.get("initial_genomslapplig_mm", 2.0))
                jord_str = str(profil_konfig["jordart"])
                y_init_map = {}
                for kod in np.unique(y_ms):
                    ki = int(kod)
                    if ki in (HARDGJORT, TAK):
                        y_init_map[ki] = init_hard
                    elif ki in (VATTEN, BYGGNAD):
                        y_init_map[ki] = 0.0
                    else:
                        mp = effektiv_markparametrar(ki, jord_str)
                        y_init_map[ki] = init_genom * mp.initial_faktor
            rand_inflode_obj = extrahera_uppstroms_inflode(
                y_z,
                y_ms,
                y_geo,
                geo,
                regn.tid_s,
                regn.intensitet_mm_h,
                slut_tid_s=slut_tid_s,
                metod=uppstroms_metod,
                avtappning_mm_h=float(profil_konfig.get("avtappning_mm_h", 0.0)),
                initialforlust_mm=y_init_map,
                takvatten_extra_area_m2=y_tak_extra,
            )
        else:
            rand_inflode_obj = RandInflode(
                punkter=(),
                nar_yttre_kant=True,
                metod=uppstroms_metod,
                varningar=(UPPSTROMS_RAND_OPPEN_VARNING,),
            )

    res = kor_2d_lokal_troghet(
        mark_z,
        markslag,
        geo,
        regn.tid_s,
        regn.intensitet_mm_h,
        slut_tid_s=slut_tid_s,
        subgrid_faktor=int(subgrid_faktor),
        oppna_rander=True,
        kalltermer=kalltermer,
        takvatten=tak_ford,
        rand_inflode=rand_inflode_obj,
    )

    # Hård deterministisk rimlighetskontroll (max_hastighet <= 15 m/s, 0 spikar!).
    rimlighet: RimlighetsRapport = kontrollera_skyfall_rimlighet(
        res.max_djup_m,
        mark_z,
        markslag,
        geo,
        max_hastighet_m_s=res.max_hastighet_m_s,
        max_fysikalisk_hastighet_m_s=float(max_fysikalisk_hastighet_m_s),
        kasta_vid_fel=True,
    )
    aktiv_mask = (markslag != BYGGNAD) & np.isfinite(mark_z)
    hast_arr = np.asarray(res.max_hastighet_m_s, dtype=np.float64)
    antal_spikar = int(
        np.count_nonzero(
            aktiv_mask & np.isfinite(hast_arr) & (hast_arr > float(max_fysikalisk_hastighet_m_s))
        )
    )

    djup_fil = ut_katalog / "max_djup.tif"
    hast_fil = ut_katalog / "max_hastighet.tif"
    fara_fil = ut_katalog / "fara.tif"
    ms_fil = ut_katalog / "markslag.tif"

    skriv_geotiff(
        djup_fil,
        np.asarray(res.max_djup_m, dtype=np.float32),
        x_min=geo.x_min,
        y_max=geo.y_max,
        pixelstorlek=geo.pixelstorlek_x,
        epsg=geo.epsg,
    )
    skriv_geotiff(
        hast_fil,
        np.asarray(res.max_hastighet_m_s, dtype=np.float32),
        x_min=geo.x_min,
        y_max=geo.y_max,
        pixelstorlek=geo.pixelstorlek_x,
        epsg=geo.epsg,
    )
    skriv_geotiff(
        fara_fil,
        np.asarray(res.fara_m2_s, dtype=np.float32),
        x_min=geo.x_min,
        y_max=geo.y_max,
        pixelstorlek=geo.pixelstorlek_x,
        epsg=geo.epsg,
    )
    skriv_geotiff(
        ms_fil,
        np.asarray(markslag, dtype=np.uint8),
        x_min=geo.x_min,
        y_max=geo.y_max,
        pixelstorlek=geo.pixelstorlek_x,
        epsg=geo.epsg,
    )

    varningar: list[str] = list(res.varningar) + list(rimlighet.varningar)
    if bool(profil_konfig["infiltration_aktiv"]) and not ms_info["har_genomslapplig_mark"]:
        varningar.append(
            "K1-rutornas markslag.tif saknar klassade genomsläppliga ytor (gräs/skog/grus, kod 4/5/7): "
            "Green–Ampt-infiltrationen ger därför 0 m³ trots att profilen aktiverat den; endast "
            "initialförlust och/eller ledningsavdrag verkar på hårdgjorda celler."
        )

    return {
        "profil_konfig": profil_konfig,
        "regn": {
            "regn_id": regn.regn_id,
            "namn": regn.namn,
            "aterkomsttid_ar": regn.aterkomsttid_ar,
            "klimatfaktor": regn.klimatfaktor,
            "varaktighet_min": regn.varaktighet_min,
            "total_djup_mm": round(float(regn.total_djup_mm), 4),
            "max_intensitet_mm_h": round(float(regn.max_intensitet_mm_h), 4),
            "slut_tid_s": round(slut_tid_s, 1),
        },
        "doman": {
            "rutor": [p.name for p in rutor],
            "yttre_rutor": yttre_rutor_namn,
            "hojd_celler": int(geo.hojd),
            "bredd_celler": int(geo.bredd),
            "cellstorlek_fin_m": float(geo.pixelstorlek_x),
            "subgrid_faktor": int(subgrid_faktor),
            "cellstorlek_grov_m": float(geo.pixelstorlek_x) * int(subgrid_faktor),
            "bbox_3011": [geo.x_min, geo.y_min, geo.x_max, geo.y_max],
            "markslag": ms_info,
        },
        "fysik": {
            "losare": "vatten.2d",
            "max_djup_m": _rent_tal(float(np.nanmax(res.max_djup_m))),
            "max_hastighet_m_s": _rent_tal(rimlighet.max_hastighet_m_s),
            "max_hastighet_e_m": _rent_tal(rimlighet.max_hastighet_e_m),
            "max_hastighet_n_m": _rent_tal(rimlighet.max_hastighet_n_m),
            "max_fara_m2_s": _rent_tal(float(np.nanmax(res.fara_m2_s))),
            "antal_tidssteg": int(res.antal_tidssteg),
            "kortid_s": round(float(res.kortid_s), 4),
            "anvande_rust": bool(res.anvande_rust),
            "berakningsplats": str(res.berakningsplats),
            "in_m3": round(float(res.in_m3), 4),
            "rand_in_m3": round(float(res.rand_in_m3), 4),
            "ut_m3": round(float(res.ut_m3), 4),
            "lagrat_m3": round(float(res.lagrat_m3), 4),
            "avtappat_m3": round(float(res.avtappat_m3), 4),
            "infiltrerat_m3": round(float(res.infiltrerat_m3), 4),
            "initial_forlust_m3": round(float(res.initial_forlust_m3), 4),
            "volymfel_rel": float(res.volymfel_rel),
            "sanktermer": kalltermer.beskrivning() if kalltermer is not None else None,
            "uppstroms_inflode": (
                rand_inflode_obj.sammanfattning(float(regn.tid_s[0]), slut_tid_s)
                if rand_inflode_obj is not None
                else None
            ),
        },
        "rimlighet": {
            "rimlighet_ok": bool(rimlighet.rimlighet_ok),
            "max_hastighet_grans_m_s": float(rimlighet.max_hastighet_grans_m_s),
            "antal_hastighetsspikar": antal_spikar,
            "icke_andliga_celler": int(rimlighet.icke_andliga_celler),
            "artefakt_flaggor": [f.till_dict() for f in rimlighet.artefakt_flaggor],
        },
        "varningar": list(dict.fromkeys(varningar)),
        "filer": {
            "max_djup": djup_fil,
            "max_hastighet": hast_fil,
            "fara": fara_fil,
            "markslag": ms_fil,
        },
    }


def _detektera_ref_kalla(ref_raster: Path | None, begard: str) -> str | None:
    if ref_raster is None:
        return None
    if begard != "auto":
        return begard
    namn = ref_raster.name.lower()
    if "lsto" in namn or "lagpunkt" in namn:
        return "lsto_lagpunkter"
    if "smhi" in namn or "lisflood" in namn:
        return "smhi_2026"
    return "annan"


def bygg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="jamfor_smhi_skyfall",
        description=(
            "Kör lika-mot-lika 2D-skyfall (`--profil konservativ|smhi_lik|mike21_matchad`) och/eller "
            "jämför Flodens skyfallsraster deterministiskt mot MIKE 21-kontrollpunkter, SMHI 2026 "
            "10 m LISFLOOD-FP och äldre LstO-lågpunkter (K37 JSON + Markdown)."
        ),
    )
    ap.add_argument(
        "--floden-raster",
        type=Path,
        default=None,
        help="Sökväg till befintligt Floden maxdjupsraster (GeoTIFF, meter, EPSG:3011). "
        "Utelämnas när --k1-rutor eller --geografi anges.",
    )
    ap.add_argument(
        "--k1-rutor",
        type=Path,
        nargs="+",
        default=None,
        help="En eller flera lokala K1-rutkataloger för direkt 2D-körning (`vatten.2d`).",
    )
    ap.add_argument(
        "--geografi-rot",
        type=Path,
        default=None,
        help="Skrivskyddad rotkatalog för lokala geografier (t.ex. data/lokal/geo).",
    )
    ap.add_argument(
        "--geografi",
        type=str,
        default=None,
        help="Geografi-id under --geografi-rot (t.ex. goteborg-test, goteborg-lindholmen).",
    )
    ap.add_argument(
        "--geografi-version",
        type=str,
        default=None,
        help="Valfri geografiversion (t.ex. v1, v2; förval: senaste).",
    )
    ap.add_argument(
        "--rutor",
        type=str,
        nargs="+",
        default=None,
        help="Valfri lista med K1-rutnamn ur geografimanifestet (t.ex. 2×2-kärna).",
    )
    ap.add_argument(
        "--profil",
        choices=GILTIGA_PROFILER,
        default=None,
        help="Skyfallsprofil för 2D lika-mot-lika: konservativ (förval vid 2D), smhi_lik eller mike21_matchad.",
    )
    ap.add_argument(
        "--smhi-avdrag-lage",
        choices=GILTIGA_SMHI_AVDRAG_LAGEN,
        default="initial",
        help="För --profil smhi_lik: 'initial' (18 mm initialförlust på hårdgjort) eller "
        "'avtappning' (3 mm/h kontinuerlig avtappning på hårdgjort).",
    )
    ap.add_argument(
        "--varaktighet-min",
        type=float,
        default=None,
        help="Överstyr regnvaraktighet i minuter (t.ex. 60 eller 360).",
    )
    ap.add_argument(
        "--klimatfaktor",
        type=float,
        default=None,
        help="Överstyr klimatfaktor (t.ex. 1.2, 1.25 eller 1.4).",
    )
    ap.add_argument(
        "--avtappning-mm-h",
        type=float,
        default=None,
        help="Överstyr avtappningskapacitet i mm/h.",
    )
    ap.add_argument(
        "--jordart",
        type=str,
        default=None,
        help="Överstyr SGU-jordart för Green–Ampt (t.ex. moran, lera, sand).",
    )
    ap.add_argument(
        "--subgrid-faktor",
        type=int,
        default=10,
        help="Subgrid-faktor för 2D-körning (förval: 10, ger 10 m grovrutnät -> 1 m fint).",
    )
    ap.add_argument(
        "--efterrinning-s",
        type=float,
        default=0.0,
        help="Extra avrinningstid efter regnets slut i sekunder (förval: 0).",
    )
    ap.add_argument(
        "--utan-takvatten",
        action="store_true",
        help="Stäng av takavrinning i 2D-körningen (förval: på).",
    )
    ap.add_argument(
        "--uppstroms-inflode",
        action="store_true",
        help="Extrahera uppströms randinflöde Q(t) från yttre angränsande K1-rutor.",
    )
    ap.add_argument(
        "--uppstroms-metod",
        choices=("tid_area_manning", "grov_2d"),
        default="tid_area_manning",
        help="Metod för uppströms randinflöde (förval: tid_area_manning).",
    )
    ap.add_argument(
        "--uppstroms-buffert-rutor",
        type=int,
        default=1,
        help="Antal yttre rutringar att söka uppströms tillrinning inom (förval: 1).",
    )
    ap.add_argument(
        "--ut-katalog",
        type=Path,
        default=None,
        help="Katalog för utskrivna 2D-raster (annars temporär katalog).",
    )
    ap.add_argument(
        "--ref-raster",
        type=Path,
        default=None,
        help="Valfri sökväg till SMHI- eller LstO-referensraster (GeoTIFF, omprojiceras automatiskt).",
    )
    ap.add_argument(
        "--ref-kalla",
        choices=GILTIGA_REF_KALLOR,
        default="auto",
        help="Klassificering av --ref-raster: auto, smhi_2026 (LISFLOOD-FP 10 m), "
        "lsto_lagpunkter (äldre lågpunktskartering, ej facit) eller annan.",
    )
    ap.add_argument(
        "--skala-m",
        type=float,
        default=None,
        help=(
            "Valfri gemensam cellstorlek i meter för rasterjämförelse (t.ex. 10.0 för SMHI-skala). "
            "Utelämnad = aligna referensrastret till Flodens rutnät."
        ),
    )
    ap.add_argument(
        "--ref-punkter",
        type=Path,
        default=None,
        help="Valfri sökväg till kontrollpunkter (JSON eller CSV; EPSG:3007/3006/4326/3011).",
    )
    ap.add_argument(
        "--mask-vatten",
        type=Path,
        default=None,
        help="Valfri sökväg till markslag.tif; exkluderar celler med markslag i {8, 9}.",
    )
    ap.add_argument(
        "--troskel-m",
        type=float,
        default=0.10,
        help="Primär vattendjupströskel i meter för våtmarks-IoU (förval: 0.10 m).",
    )
    ap.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Valfri sökväg till Flodens run.json för spårbarhetsmetadata.",
    )
    ap.add_argument(
        "--omrade",
        type=str,
        default=None,
        help="Valfritt områdes-id (t.ex. haga, lindholmen, guldheden) för filtrering av kontrollpunkter.",
    )
    ap.add_argument(
        "--ut-json",
        type=Path,
        default=None,
        help="Skriv K37-kompatibel JSON-rapport (allow_nan=False) till denna fil.",
    )
    ap.add_argument(
        "--ut-md",
        type=Path,
        default=None,
        help="Skriv Markdown-rapport till denna fil.",
    )
    ap.add_argument(
        "--krav-godkand",
        action="store_true",
        help="Returnera exitkod 1 om djupkontrollpunkter/raster faller utanför krav.",
    )
    return ap


def _las_raster_float(sokvag: Path) -> tuple[NDArray[np.float64], Affine, CRS, float]:
    with rasterio.open(sokvag) as src:
        if src.crs is None:
            raise ValueError(f"Rastret saknar CRS: {sokvag}")
        data = src.read(1).astype(np.float64)
        if src.nodata is not None:
            if math.isnan(float(src.nodata)):
                pass
            else:
                data[data == float(src.nodata)] = np.nan
        cell_m = float(abs(src.transform.a))
        return data, src.transform, CRS.from_user_input(src.crs), cell_m


def _omprojicera_till_rutnat(
    kalla: NDArray[np.float64],
    src_transform: Affine,
    src_crs: CRS,
    *,
    dst_shape: tuple[int, int],
    dst_transform: Affine,
    dst_crs: CRS,
    resampling: Resampling,
    src_nodata: float | None = np.nan,
    dst_nodata: float = np.nan,
) -> NDArray[np.float64]:
    ut = np.full(dst_shape, dst_nodata, dtype=np.float64)
    reproject(
        source=kalla,
        destination=ut,
        src_transform=src_transform,
        src_crs=src_crs,
        src_nodata=src_nodata,
        dst_transform=dst_transform,
        dst_crs=dst_crs,
        dst_nodata=dst_nodata,
        resampling=resampling,
    )
    return ut


def _bygg_skalat_rutnat(
    src_shape: tuple[int, int],
    src_transform: Affine,
    skala_m: float,
) -> tuple[tuple[int, int], Affine]:
    h, w = src_shape
    x0 = float(src_transform.c)
    y1 = float(src_transform.f)
    x1 = x0 + w * float(src_transform.a)
    y0 = y1 + h * float(src_transform.e)
    bredd_m = abs(x1 - x0)
    hojd_m = abs(y1 - y0)
    ny_w = max(1, int(math.ceil(bredd_m / skala_m - 1e-9)))
    ny_h = max(1, int(math.ceil(hojd_m / skala_m - 1e-9)))
    ny_transform = Affine(skala_m, 0.0, min(x0, x1), 0.0, -skala_m, max(y0, y1))
    return (ny_h, ny_w), ny_transform


def _las_markslag_pa_rutnat(
    mask_fil: Path,
    *,
    dst_shape: tuple[int, int],
    dst_transform: Affine,
    dst_crs: CRS,
) -> NDArray[np.int32]:
    with rasterio.open(mask_fil) as src:
        if src.crs is None:
            raise ValueError(f"Vattenmasken saknar CRS: {mask_fil}")
        ra = src.read(1).astype(np.int32)
        src_crs = CRS.from_user_input(src.crs)
        if (
            ra.shape == dst_shape
            and src.transform == dst_transform
            and src_crs == dst_crs
        ):
            return np.asarray(ra, dtype=np.int32)
        alignad = np.zeros(dst_shape, dtype=np.int32)
        reproject(
            source=ra,
            destination=alignad,
            src_transform=src.transform,
            src_crs=src_crs,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            resampling=Resampling.nearest,
        )
        return alignad


def _las_vattenmask_pa_rutnat(
    mask_fil: Path,
    *,
    dst_shape: tuple[int, int],
    dst_transform: Affine,
    dst_crs: CRS,
) -> NDArray[np.bool_]:
    alignad = _las_markslag_pa_rutnat(
        mask_fil, dst_shape=dst_shape, dst_transform=dst_transform, dst_crs=dst_crs
    )
    return np.isin(alignad, list(VATTEN_MARKSLAG_KODER))


def _berakna_troskel_matt(
    floden: NDArray[np.float64],
    ref: NDArray[np.float64],
    troskel_m: float,
    cell_yta_m2: float,
) -> dict[str, Any]:
    vat_f = floden >= troskel_m
    vat_r = ref >= troskel_m
    tp = int(np.count_nonzero(vat_f & vat_r))
    fp = int(np.count_nonzero(vat_f & ~vat_r))
    fn = int(np.count_nonzero(~vat_f & vat_r))
    union = tp + fp + fn
    iou = (tp / union) if union > 0 else None
    precision = (tp / (tp + fp)) if (tp + fp) > 0 else None
    recall = (tp / (tp + fn)) if (tp + fn) > 0 else None
    return {
        "troskel_m": round(float(troskel_m), 4),
        "tp_celler": tp,
        "fp_celler": fp,
        "fn_celler": fn,
        "iou_vat": _rent_tal(iou),
        "precision_vat": _rent_tal(precision),
        "recall_vat": _rent_tal(recall),
        "vat_yta_floden_m2": float(np.count_nonzero(vat_f)) * cell_yta_m2,
        "vat_yta_ref_m2": float(np.count_nonzero(vat_r)) * cell_yta_m2,
    }


def jamfor_rastrer(
    floden_fil: Path,
    ref_fil: Path,
    *,
    mask_vatten_fil: Path | None = None,
    troskel_m: float = 0.10,
    skala_m: float | None = None,
) -> dict[str, Any]:
    """Deterministisk cell-för-cell-jämförelse mellan Floden-raster och referensraster."""
    if not math.isfinite(troskel_m) or troskel_m < 0.0:
        raise ValueError(f"troskel_m måste vara >= 0, fick {troskel_m!r}.")
    if skala_m is not None and (not math.isfinite(skala_m) or skala_m <= 0.0):
        raise ValueError(f"skala_m måste vara > 0, fick {skala_m!r}.")

    f_ra, f_tr, f_crs, f_res = _las_raster_float(floden_fil)
    r_ra, r_tr, r_crs, r_res = _las_raster_float(ref_fil)

    if skala_m is not None:
        dst_shape, dst_tr = _bygg_skalat_rutnat(f_ra.shape, f_tr, skala_m)
        dst_crs = f_crs
        f_resamp = Resampling.average if skala_m > f_res * 1.01 else Resampling.bilinear
        r_resamp = Resampling.average if skala_m > r_res * 1.01 else Resampling.bilinear
        f_arr = _omprojicera_till_rutnat(
            f_ra, f_tr, f_crs, dst_shape=dst_shape, dst_transform=dst_tr, dst_crs=dst_crs, resampling=f_resamp
        )
        r_arr = _omprojicera_till_rutnat(
            r_ra, r_tr, r_crs, dst_shape=dst_shape, dst_transform=dst_tr, dst_crs=dst_crs, resampling=r_resamp
        )
        cell_m = skala_m
    else:
        dst_shape, dst_tr, dst_crs = f_ra.shape, f_tr, f_crs
        f_arr = f_ra
        if r_ra.shape == dst_shape and r_tr == dst_tr and r_crs == dst_crs:
            r_arr = r_ra
        else:
            r_resamp = Resampling.average if f_res > r_res * 1.01 else Resampling.bilinear
            r_arr = _omprojicera_till_rutnat(
                r_ra, r_tr, r_crs, dst_shape=dst_shape, dst_transform=dst_tr, dst_crs=dst_crs, resampling=r_resamp
            )
        cell_m = f_res

    giltig = np.isfinite(f_arr) & np.isfinite(r_arr)
    maskerade_vattenceller = 0
    if mask_vatten_fil is not None:
        vmask = _las_vattenmask_pa_rutnat(
            mask_vatten_fil, dst_shape=dst_shape, dst_transform=dst_tr, dst_crs=dst_crs
        )
        maskerade_vattenceller = int(np.count_nonzero(giltig & vmask))
        giltig = giltig & ~vmask

    n_jamforda = int(np.count_nonzero(giltig))
    cell_yta_m2 = float(cell_m * cell_m)

    if n_jamforda == 0:
        return {
            "antal_celler_jamforda": 0,
            "maskerade_vattenceller": maskerade_vattenceller,
            "cellstorlek_m": cell_m,
            "floden_in_cellstorlek_m": f_res,
            "ref_in_cellstorlek_m": r_res,
            "primar_troskel_m": troskel_m,
            "mae_m": None,
            "rmse_m": None,
            "bias_m": None,
            "p95_abs_fel_m": None,
            "max_abs_fel_m": None,
            "iou_vat": None,
            "precision_vat": None,
            "recall_vat": None,
            "vat_yta_floden_m2": 0.0,
            "vat_yta_ref_m2": 0.0,
            "vid_0_20_m": None,
            "trosklar": [],
        }

    fv = f_arr[giltig]
    rv = r_arr[giltig]
    diff = fv - rv
    abs_diff = np.abs(diff)

    alla_trosklar = sorted({round(float(t), 4) for t in (*STANDARD_TROSKLAR_M, troskel_m)})
    troskel_lista = [_berakna_troskel_matt(fv, rv, t, cell_yta_m2) for t in alla_trosklar]
    primar = _berakna_troskel_matt(fv, rv, troskel_m, cell_yta_m2)
    vid_0_20 = _berakna_troskel_matt(fv, rv, float(A13_SKYFALL_GRANSER["smhi_troskel_m"]), cell_yta_m2)

    return {
        "antal_celler_jamforda": n_jamforda,
        "maskerade_vattenceller": maskerade_vattenceller,
        "cellstorlek_m": cell_m,
        "floden_in_cellstorlek_m": f_res,
        "ref_in_cellstorlek_m": r_res,
        "primar_troskel_m": troskel_m,
        "mae_m": float(np.mean(abs_diff)),
        "rmse_m": float(np.sqrt(np.mean(diff * diff))),
        "bias_m": float(np.mean(diff)),
        "p95_abs_fel_m": float(np.percentile(abs_diff, 95.0)),
        "max_abs_fel_m": float(np.max(abs_diff)),
        "iou_vat": primar["iou_vat"],
        "precision_vat": primar["precision_vat"],
        "recall_vat": primar["recall_vat"],
        "vat_yta_floden_m2": primar["vat_yta_floden_m2"],
        "vat_yta_ref_m2": primar["vat_yta_ref_m2"],
        "vid_0_20_m": vid_0_20,
        "trosklar": troskel_lista,
    }


def las_kontrollpunkter(sokvag: Path, *, omrade: str | None = None) -> list[dict[str, Any]]:
    """Läser kontrollpunkter ur JSON (`punkter`-lista) eller CSV."""
    suffix = sokvag.suffix.lower()
    if suffix == ".json":
        ra = json.loads(sokvag.read_text(encoding="utf-8"))
        if isinstance(ra, Mapping) and isinstance(ra.get("punkter"), list):
            punkter = list(ra["punkter"])
        elif isinstance(ra, list):
            punkter = list(ra)
        else:
            raise ValueError(f"Ogiltigt kontrollpunkts-JSON i {sokvag}: förväntade lista eller 'punkter'.")
    elif suffix == ".csv":
        punkter = []
        with sokvag.open("r", encoding="utf-8", newline="") as fh:
            for rad in csv.DictReader(fh):
                punkter.append(
                    {
                        "id": str(rad["id"]).strip(),
                        "omrade": str(rad.get("omrade", "")).strip(),
                        "namn": str(rad.get("namn", rad["id"])).strip(),
                        "typ": str(rad.get("typ", "skyfallsdjup")).strip() or "skyfallsdjup",
                        "epsg": int(rad.get("epsg") or 3007),
                        "e_m": float(rad["e_m"]),
                        "n_m": float(rad["n_m"]),
                        "ref_djup_m": _valfritt_tal(rad.get("ref_djup_m")),
                        "ref_djup_min_m": _valfritt_tal(rad.get("ref_djup_min_m")),
                        "ref_djup_max_m": _valfritt_tal(rad.get("ref_djup_max_m")),
                    }
                )
    else:
        raise ValueError(f"Okänt filformat för --ref-punkter: {sokvag} (stöd: .json, .csv).")

    ut: list[dict[str, Any]] = []
    for p in punkter:
        if omrade is not None and str(p.get("omrade", "")).lower() != omrade.lower():
            continue
        if "e_m" not in p or "n_m" not in p or "id" not in p:
            raise ValueError(f"Kontrollpunkt saknar id/e_m/n_m: {p!r}")
        ut.append(dict(p))
    return ut


def djupklass(djup_m: float) -> int:
    """Klassificerar vattendjup i 2026-12-04:s fyra klasser: <0,1; 0,1–0,3; 0,3–0,5; >0,5 m."""
    g0, g1, g2 = (float(x) for x in A13_SKYFALL_GRANSER["djupklass_granser_m"])
    if djup_m < g0:
        return 0
    if djup_m < g1:
        return 1
    if djup_m < g2:
        return 2
    return 3


def _ref_djupklass_intervall(
    *,
    ref_m: float | None,
    ref_min_m: float | None,
    ref_max_m: float | None,
) -> tuple[int, int] | None:
    """Returnerar tillåtet djupklassintervall `[kl_min, kl_max]` för punkt- eller intervallfacit."""
    lo = ref_min_m if ref_min_m is not None else ref_m
    hi = ref_max_m if ref_max_m is not None else ref_m
    if lo is None and hi is None:
        return None
    kl_min = djupklass(lo) if lo is not None else 0
    if hi is None:
        kl_max = 3
    elif lo is not None and hi > lo and hi in (0.10, 0.30, 0.50):
        kl_max = djupklass(hi - 1e-9)
    else:
        kl_max = djupklass(hi)
    return kl_min, max(kl_min, kl_max)


def utvardera_riktning_fore_efter(
    floden_fore: Sequence[float] | NDArray[np.floating[Any]],
    floden_efter: Sequence[float] | NDArray[np.floating[Any]],
    ref_fore: Sequence[float] | NDArray[np.floating[Any]],
    ref_efter: Sequence[float] | NDArray[np.floating[Any]],
    *,
    troskel_m: float = float(A13_SKYFALL_GRANSER["riktning_troskel_m"]),
) -> dict[str, Any]:
    """Kontrollerar rätt tecken på före/efter-ändring där facit ändras > 0,05 m (2026-12-04)."""
    ff = np.asarray(floden_fore, dtype=np.float64)
    fe = np.asarray(floden_efter, dtype=np.float64)
    rf = np.asarray(ref_fore, dtype=np.float64)
    re = np.asarray(ref_efter, dtype=np.float64)
    if not (ff.shape == fe.shape == rf.shape == re.shape) or ff.ndim != 1:
        raise ValueError("Alla fyra vektorer i utvardera_riktning_fore_efter måste vara 1D med samma längd.")
    giltig = np.isfinite(ff) & np.isfinite(fe) & np.isfinite(rf) & np.isfinite(re)
    n_andrade = 0
    n_ratt = 0
    for f0, f1, r0, r1 in zip(ff[giltig], fe[giltig], rf[giltig], re[giltig], strict=True):
        dr = float(r1 - r0)
        if abs(dr) <= troskel_m:
            continue
        n_andrade += 1
        df = float(f1 - f0)
        if (df > 0.0 and dr > 0.0) or (df < 0.0 and dr < 0.0):
            n_ratt += 1
    andel = (n_ratt / n_andrade) if n_andrade > 0 else None
    return {
        "troskel_m": float(troskel_m),
        "antal_utvarderade": int(np.count_nonzero(giltig)),
        "antal_andrade_over_troskel": n_andrade,
        "antal_ratt_tecken": n_ratt,
        "andel_ratt_tecken": _rent_tal(andel),
        "alla_ratt_tecken": (n_ratt == n_andrade) if n_andrade > 0 else None,
    }


def _bedom_mot_intervall(
    varde: float | None,
    *,
    ref_m: float | None,
    ref_min_m: float | None,
    ref_max_m: float | None,
    marginal_m: float = 0.0,
) -> tuple[bool | None, float | None]:
    """Returnerar (inom_intervall, avvikelse_m). Avvikelse är 0.0 inom intervall (vid marginal=0)."""
    if varde is None:
        return None, None
    lo = ref_min_m if ref_min_m is not None else ref_m
    hi = ref_max_m if ref_max_m is not None else ref_m
    if lo is None and hi is None:
        return None, None
    lo_eff = (lo - marginal_m) if lo is not None else None
    hi_eff = (hi + marginal_m) if hi is not None else None
    if lo_eff is not None and varde < lo_eff:
        return False, float(varde - lo) if lo is not None else float(varde - lo_eff)
    if hi_eff is not None and varde > hi_eff:
        return False, float(varde - hi) if hi is not None else float(varde - hi_eff)
    if ref_m is not None and ref_min_m is None and ref_max_m is None:
        return True, float(varde - ref_m)
    return True, 0.0


def _fonster_max(arr: NDArray[np.float64], rad: int, kol: int, halvbredd: int) -> float | None:
    h, w = arr.shape
    r0 = max(0, rad - halvbredd)
    r1 = min(h, rad + halvbredd + 1)
    c0 = max(0, kol - halvbredd)
    c1 = min(w, kol + halvbredd + 1)
    sub = arr[r0:r1, c0:c1]
    giltiga = sub[np.isfinite(sub)]
    if giltiga.size == 0:
        return None
    return float(np.max(giltiga))


def _cirkel_max(
    arr: NDArray[np.float64],
    rad: int,
    kol: int,
    radie_celler: float,
    *,
    exkl_mask: NDArray[np.bool_] | None = None,
) -> float | None:
    """Maxvärde inom euklidisk cirkelradie (i celler), valfritt exkluderande vatten/byggnad."""
    h, w = arr.shape
    hb = max(0, int(math.ceil(radie_celler)))
    r0 = max(0, rad - hb)
    r1 = min(h, rad + hb + 1)
    c0 = max(0, kol - hb)
    c1 = min(w, kol + hb + 1)
    sub = arr[r0:r1, c0:c1]
    yy, xx = np.ogrid[r0:r1, c0:c1]
    inom = ((yy - rad) ** 2 + (xx - kol) ** 2) <= (radie_celler * radie_celler + 1e-9)
    mask = inom & np.isfinite(sub)
    if exkl_mask is not None:
        mask &= ~exkl_mask[r0:r1, c0:c1]
    giltiga = sub[mask]
    if giltiga.size == 0:
        return None
    return float(np.max(giltiga))


def jamfor_kontrollpunkter(
    floden_fil: Path,
    punkter_fil: Path,
    *,
    omrade: str | None = None,
    mask_vatten_fil: Path | None = None,
) -> dict[str, Any]:
    """Utvärderar kontrollpunkter både i exakt cell och geometrimatchat (`punkt` / `omrade_max`)."""
    f_arr, f_tr, f_crs, cell_m = _las_raster_float(floden_fil)
    ms_arr: NDArray[np.int32] | None = None
    vmask: NDArray[np.bool_] | None = None
    if mask_vatten_fil is not None:
        ms_arr = _las_markslag_pa_rutnat(
            mask_vatten_fil, dst_shape=f_arr.shape, dst_transform=f_tr, dst_crs=f_crs
        )
        vmask = np.isin(ms_arr, list(VATTEN_MARKSLAG_KODER))

    punkter = las_kontrollpunkter(punkter_fil, omrade=omrade)
    transformers: dict[int, Transformer] = {}
    h, w = f_arr.shape
    marginal_5cm = float(A13_SKYFALL_GRANSER["mike21_intervall_marginal_m"])
    tolerans_10cm = float(A13_SKYFALL_GRANSER["kontrollpunkter_tolerans_m"])
    halv_15m = max(1, int(round(15.0 / max(cell_m, 1e-6))))
    halv_30m = max(1, int(round(30.0 / max(cell_m, 1e-6))))

    ut_punkter: list[dict[str, Any]] = []
    n_djup_utvarderade = 0
    n_omrade_max = 0
    n_inom_cell = 0
    n_inom_3x3 = 0
    n_inom_5x5 = 0
    n_inom_5cm_cell = 0
    n_inom_5cm_3x3 = 0
    n_inom_5cm_5x5 = 0
    n_inom_5cm_15m = 0
    n_inom_10cm_cell = 0
    n_inom_10cm_utv = 0
    n_samma_klass_cell = 0
    n_samma_klass_utv = 0
    n_for_lag_klass_cell = 0
    n_for_lag_klass_utv = 0
    n_inom_utv = 0
    n_inom_5cm_utv = 0
    abs_avvikelser: list[float] = []
    abs_avv_utv: list[float] = []
    signerade_avvikelser: list[float] = []
    signerade_avv_utv: list[float] = []
    abs_avv_exkl_mask: list[float] = []
    n_exkl_mask = 0
    n_inom_5cm_exkl_mask = 0

    for p in punkter:
        src_epsg = int(p.get("epsg", 3007))
        if src_epsg not in transformers:
            transformers[src_epsg] = Transformer.from_crs(
                CRS.from_epsg(src_epsg), f_crs, always_xy=True
            )
        e_in, n_in = float(p["e_m"]), float(p["n_m"])
        x_dst, y_dst = transformers[src_epsg].transform(e_in, n_in)
        row_i, col_i = rasterio.transform.rowcol(f_tr, float(x_dst), float(y_dst))
        row, col = int(row_i), int(col_i)
        utanfor = not (0 <= row < h and 0 <= col < w)

        utv_typ = str(p.get("utvarderingstyp", "punkt")).strip() or "punkt"
        if utv_typ not in GILTIGA_UTVARDERINGSTYPER:
            raise ValueError(
                f"Ogiltig utvarderingstyp {utv_typ!r} för punkt {p['id']!r}. "
                f"Giltiga: {', '.join(GILTIGA_UTVARDERINGSTYPER)}."
            )
        ra_radie = _valfritt_tal(p.get("utvarderingsradie_m"))
        if utv_typ == "omrade_max":
            utv_radie_m = float(ra_radie) if ra_radie is not None else 15.0
            if utv_radie_m <= 0.0:
                raise ValueError(
                    f"utvarderingsradie_m måste vara > 0 för omrade_max ({p['id']!r}), fick {utv_radie_m!r}."
                )
        else:
            utv_radie_m = 0.0
        utv_motiv = str(p.get("utvarderingsmotivering", "")).strip() or None

        cell_v: float | None = None
        max_3x3: float | None = None
        max_5x5: float | None = None
        max_15m: float | None = None
        max_30m: float | None = None
        utv_v: float | None = None
        i_vatten: bool | None = None
        markslag_kod: int | None = None
        if not utanfor:
            cell_v = _rent_tal(float(f_arr[row, col]))
            max_3x3 = _fonster_max(f_arr, row, col, 1)
            max_5x5 = _fonster_max(f_arr, row, col, 2)
            max_15m = _fonster_max(f_arr, row, col, halv_15m)
            max_30m = _fonster_max(f_arr, row, col, halv_30m)
            if vmask is not None and ms_arr is not None:
                i_vatten = bool(vmask[row, col])
                markslag_kod = int(ms_arr[row, col])
            if utv_typ == "omrade_max":
                utv_v = _cirkel_max(
                    f_arr,
                    row,
                    col,
                    utv_radie_m / max(cell_m, 1e-6),
                    exkl_mask=vmask,
                )
            else:
                utv_v = cell_v

        typ = str(p.get("typ", "skyfallsdjup"))
        ref_m = _valfritt_tal(p.get("ref_djup_m"))
        ref_min_m = _valfritt_tal(p.get("ref_djup_min_m"))
        ref_max_m = _valfritt_tal(p.get("ref_djup_max_m"))

        inom_cell: bool | None = None
        inom_3x3: bool | None = None
        inom_5x5: bool | None = None
        inom_5cm_cell: bool | None = None
        inom_5cm_3x3: bool | None = None
        inom_5cm_5x5: bool | None = None
        inom_5cm_15m: bool | None = None
        inom_10cm_cell: bool | None = None
        inom_10cm_utv: bool | None = None
        inom_utv: bool | None = None
        inom_5cm_utv: bool | None = None
        avv_cell: float | None = None
        avv_3x3: float | None = None
        avv_utv: float | None = None
        klass_cell: int | None = None
        klass_utv: int | None = None
        samma_klass_cell: bool | None = None
        samma_klass_utv: bool | None = None
        mer_an_en_klass_for_lag_cell: bool | None = None
        mer_an_en_klass_for_lag_utv: bool | None = None

        if typ == "skyfallsdjup" and not utanfor:
            inom_cell, avv_cell = _bedom_mot_intervall(
                cell_v, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m
            )
            inom_3x3, avv_3x3 = _bedom_mot_intervall(
                max_3x3, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m
            )
            inom_5x5, _ = _bedom_mot_intervall(
                max_5x5, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m
            )
            inom_5cm_cell, _ = _bedom_mot_intervall(
                cell_v, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m, marginal_m=marginal_5cm
            )
            inom_5cm_3x3, _ = _bedom_mot_intervall(
                max_3x3, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m, marginal_m=marginal_5cm
            )
            inom_5cm_5x5, _ = _bedom_mot_intervall(
                max_5x5, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m, marginal_m=marginal_5cm
            )
            inom_5cm_15m, _ = _bedom_mot_intervall(
                max_15m, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m, marginal_m=marginal_5cm
            )
            inom_10cm_cell, _ = _bedom_mot_intervall(
                cell_v, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m, marginal_m=tolerans_10cm
            )
            inom_utv, avv_utv = _bedom_mot_intervall(
                utv_v, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m
            )
            inom_5cm_utv, _ = _bedom_mot_intervall(
                utv_v, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m, marginal_m=marginal_5cm
            )
            inom_10cm_utv, _ = _bedom_mot_intervall(
                utv_v, ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m, marginal_m=tolerans_10cm
            )
            ref_kl_iv = _ref_djupklass_intervall(
                ref_m=ref_m, ref_min_m=ref_min_m, ref_max_m=ref_max_m
            )
            if ref_kl_iv is not None:
                kl_lo, kl_hi = ref_kl_iv
                if cell_v is not None:
                    klass_cell = djupklass(cell_v)
                    samma_klass_cell = kl_lo <= klass_cell <= kl_hi
                    mer_an_en_klass_for_lag_cell = (kl_lo - klass_cell) > 1
                if utv_v is not None:
                    klass_utv = djupklass(utv_v)
                    samma_klass_utv = kl_lo <= klass_utv <= kl_hi
                    mer_an_en_klass_for_lag_utv = (kl_lo - klass_utv) > 1
            if inom_cell is not None:
                n_djup_utvarderade += 1
                if utv_typ == "omrade_max":
                    n_omrade_max += 1
                if inom_cell:
                    n_inom_cell += 1
                if inom_3x3:
                    n_inom_3x3 += 1
                if inom_5x5:
                    n_inom_5x5 += 1
                if inom_5cm_cell:
                    n_inom_5cm_cell += 1
                if inom_5cm_3x3:
                    n_inom_5cm_3x3 += 1
                if inom_5cm_5x5:
                    n_inom_5cm_5x5 += 1
                if inom_5cm_15m:
                    n_inom_5cm_15m += 1
                if inom_10cm_cell:
                    n_inom_10cm_cell += 1
                if inom_10cm_utv:
                    n_inom_10cm_utv += 1
                if samma_klass_cell:
                    n_samma_klass_cell += 1
                if samma_klass_utv:
                    n_samma_klass_utv += 1
                if mer_an_en_klass_for_lag_cell:
                    n_for_lag_klass_cell += 1
                if mer_an_en_klass_for_lag_utv:
                    n_for_lag_klass_utv += 1
                if inom_utv:
                    n_inom_utv += 1
                if inom_5cm_utv:
                    n_inom_5cm_utv += 1
                if avv_cell is not None:
                    abs_avvikelser.append(abs(avv_cell))
                    signerade_avvikelser.append(avv_cell)
                if avv_utv is not None:
                    abs_avv_utv.append(abs(avv_utv))
                    signerade_avv_utv.append(avv_utv)
                if not i_vatten:
                    n_exkl_mask += 1
                    if inom_5cm_cell:
                        n_inom_5cm_exkl_mask += 1
                    if avv_cell is not None:
                        abs_avv_exkl_mask.append(abs(avv_cell))

        ut_punkter.append(
            {
                "id": str(p["id"]),
                "omrade": str(p.get("omrade", "")),
                "namn": str(p.get("namn", p["id"])),
                "typ": typ,
                "utvarderingstyp": utv_typ,
                "utvarderingsradie_m": utv_radie_m,
                "utvarderingsmotivering": utv_motiv,
                "kalla_epsg": src_epsg,
                "kalla_e_m": e_in,
                "kalla_n_m": n_in,
                "intern_e_m": round(float(x_dst), 3),
                "intern_n_m": round(float(y_dst), 3),
                "rad": row if not utanfor else None,
                "kol": col if not utanfor else None,
                "utanfor_raster": utanfor,
                "i_vattenmask": i_vatten,
                "markslag_kod": markslag_kod,
                "ref_djup_m": ref_m,
                "ref_djup_min_m": ref_min_m,
                "ref_djup_max_m": ref_max_m,
                "floden_cell_m": cell_v,
                "floden_utvarderat_m": utv_v,
                "floden_max_3x3_m": max_3x3,
                "floden_max_5x5_m": max_5x5,
                "floden_max_15m_m": max_15m,
                "floden_max_30m_m": max_30m,
                "avvikelse_cell_m": _rent_tal(avv_cell),
                "avvikelse_utvarderad_m": _rent_tal(avv_utv),
                "avvikelse_3x3_m": _rent_tal(avv_3x3),
                "inom_intervall": inom_cell,
                "inom_intervall_utvarderad": inom_utv,
                "inom_intervall_3x3": inom_3x3,
                "inom_intervall_5x5": inom_5x5,
                "inom_intervall_plus_minus_5cm": inom_5cm_cell,
                "inom_intervall_plus_minus_5cm_utvarderad": inom_5cm_utv,
                "inom_intervall_plus_minus_5cm_3x3": inom_5cm_3x3,
                "inom_intervall_plus_minus_5cm_5x5": inom_5cm_5x5,
                "inom_intervall_plus_minus_5cm_15m": inom_5cm_15m,
                "inom_10cm_cell": inom_10cm_cell,
                "inom_10cm_utvarderad": inom_10cm_utv,
                "djupklass_cell": klass_cell,
                "djupklass_utvarderad": klass_utv,
                "samma_djupklass_cell": samma_klass_cell,
                "samma_djupklass_utvarderad": samma_klass_utv,
                "mer_an_en_klass_for_lag_cell": mer_an_en_klass_for_lag_cell,
                "mer_an_en_klass_for_lag_utvarderad": mer_an_en_klass_for_lag_utv,
            }
        )

    andel_5cm = (n_inom_5cm_cell / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    andel_5cm_utv = (n_inom_5cm_utv / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    andel_5cm_3x3 = (n_inom_5cm_3x3 / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    andel_5cm_5x5 = (n_inom_5cm_5x5 / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    andel_5cm_15m = (n_inom_5cm_15m / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    andel_5cm_exkl = (n_inom_5cm_exkl_mask / n_exkl_mask) if n_exkl_mask > 0 else None
    andel_10cm = (n_inom_10cm_cell / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    andel_10cm_utv = (n_inom_10cm_utv / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    andel_samma_klass = (
        (n_samma_klass_cell / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    )
    andel_samma_klass_utv = (
        (n_samma_klass_utv / n_djup_utvarderade) if n_djup_utvarderade > 0 else None
    )

    return {
        "antal_punkter_totalt": len(ut_punkter),
        "antal_djup_utvarderade": n_djup_utvarderade,
        "antal_omrade_max_punkter": n_omrade_max,
        "antal_inom_intervall_cell": n_inom_cell,
        "antal_inom_intervall_utvarderad": n_inom_utv,
        "antal_inom_intervall_3x3": n_inom_3x3,
        "antal_inom_intervall_5x5": n_inom_5x5,
        "antal_inom_intervall_plus_minus_5cm_cell": n_inom_5cm_cell,
        "andel_inom_intervall_plus_minus_5cm_cell": _rent_tal(andel_5cm),
        "antal_inom_intervall_plus_minus_5cm_utvarderad": n_inom_5cm_utv,
        "andel_inom_intervall_plus_minus_5cm_utvarderad": _rent_tal(andel_5cm_utv),
        "antal_inom_intervall_plus_minus_5cm_3x3": n_inom_5cm_3x3,
        "andel_inom_intervall_plus_minus_5cm_3x3": _rent_tal(andel_5cm_3x3),
        "antal_inom_intervall_plus_minus_5cm_5x5": n_inom_5cm_5x5,
        "andel_inom_intervall_plus_minus_5cm_5x5": _rent_tal(andel_5cm_5x5),
        "antal_inom_intervall_plus_minus_5cm_15m": n_inom_5cm_15m,
        "andel_inom_intervall_plus_minus_5cm_15m": _rent_tal(andel_5cm_15m),
        "antal_inom_10cm_cell": n_inom_10cm_cell,
        "andel_inom_10cm_cell": _rent_tal(andel_10cm),
        "antal_inom_10cm_utvarderad": n_inom_10cm_utv,
        "andel_inom_10cm_utvarderad": _rent_tal(andel_10cm_utv),
        "antal_samma_djupklass_cell": n_samma_klass_cell,
        "andel_samma_djupklass_cell": _rent_tal(andel_samma_klass),
        "antal_samma_djupklass_utvarderad": n_samma_klass_utv,
        "andel_samma_djupklass_utvarderad": _rent_tal(andel_samma_klass_utv),
        "antal_mer_an_en_klass_for_lag_cell": n_for_lag_klass_cell,
        "antal_mer_an_en_klass_for_lag_utvarderad": n_for_lag_klass_utv,
        "medianfel_cell_m": (
            float(np.median(signerade_avvikelser)) if signerade_avvikelser else None
        ),
        "medianfel_utvarderad_m": (
            float(np.median(signerade_avv_utv)) if signerade_avv_utv else None
        ),
        "medel_abs_avvikelse_cell_m": (
            float(np.mean(abs_avvikelser)) if abs_avvikelser else None
        ),
        "median_abs_avvikelse_cell_m": (
            float(np.median(abs_avvikelser)) if abs_avvikelser else None
        ),
        "medel_abs_avvikelse_utvarderad_m": (
            float(np.mean(abs_avv_utv)) if abs_avv_utv else None
        ),
        "median_abs_avvikelse_utvarderad_m": (
            float(np.median(abs_avv_utv)) if abs_avv_utv else None
        ),
        "antal_djup_exkl_vatten_byggnad": n_exkl_mask,
        "median_abs_avvikelse_exkl_vatten_byggnad_m": (
            float(np.median(abs_avv_exkl_mask)) if abs_avv_exkl_mask else None
        ),
        "andel_inom_intervall_plus_minus_5cm_exkl_vatten_byggnad": _rent_tal(andel_5cm_exkl),
        "punkter": ut_punkter,
    }


def utvardera_skyfall_a13(
    *,
    simulering: Mapping[str, Any] | None,
    punkt_res: Mapping[str, Any] | None,
    raster_res: Mapping[str, Any] | None,
    ref_kalla: str | None,
    riktning_res: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Utvärderar mätvärden mot Joels gällande gränser (2026-12-04) och tredelar referenserna."""
    krav: dict[str, dict[str, Any]] = {}

    # 1. Massbalans och fysikalisk hastighet (från 2D-körning om tillgänglig)
    if simulering is not None:
        vol_fel = float(simulering["fysik"]["volymfel_rel"])
        max_v = _rent_tal(simulering["fysik"]["max_hastighet_m_s"])
        spikar = int(simulering["rimlighet"]["antal_hastighetsspikar"])
        rim_ok = bool(simulering["rimlighet"]["rimlighet_ok"])
        krav["volymfel_rel"] = {
            "grans": f"< {A13_SKYFALL_GRANSER['max_volymfel_rel'] * 100:.1f} %",
            "uppmatt": vol_fel,
            "uppfylld": vol_fel < float(A13_SKYFALL_GRANSER["max_volymfel_rel"]),
        }
        krav["hastighetsspikar"] = {
            "grans": f"0 spikar (<= {A13_SKYFALL_GRANSER['max_fysikalisk_hastighet_m_s']:.1f} m/s)",
            "uppmatt_spikar": spikar,
            "uppmatt_max_hastighet_m_s": max_v,
            "uppfylld": rim_ok and spikar == 0 and (max_v is None or max_v <= float(A13_SKYFALL_GRANSER["max_fysikalisk_hastighet_m_s"])),
        }
    else:
        krav["volymfel_rel"] = {
            "grans": f"< {A13_SKYFALL_GRANSER['max_volymfel_rel'] * 100:.1f} %",
            "uppmatt": None,
            "uppfylld": None,
            "kommentar": "Körd i ren rasterjämförelse utan 2D-volymbalans.",
        }
        krav["hastighetsspikar"] = {
            "grans": f"0 spikar (<= {A13_SKYFALL_GRANSER['max_fysikalisk_hastighet_m_s']:.1f} m/s)",
            "uppmatt_spikar": None,
            "uppmatt_max_hastighet_m_s": None,
            "uppfylld": None,
            "kommentar": "Körd i ren rasterjämförelse utan 2D-hastighetsraster.",
        }

    # 2. (a) MIKE 21-kontrollpunkter (Kretslopp & vatten) — 2026-12-04-gränser
    tol_10cm = float(A13_SKYFALL_GRANSER["kontrollpunkter_tolerans_m"])
    min_andel_10cm = float(A13_SKYFALL_GRANSER["kontrollpunkter_min_andel_inom_tolerans"])
    min_andel_klass = float(A13_SKYFALL_GRANSER["djupklass_min_andel_samma"])
    max_for_lag = int(A13_SKYFALL_GRANSER["djupklass_max_mer_an_en_klass_for_lag"])
    min_medianfel = float(A13_SKYFALL_GRANSER["medianfel_min_m"])

    if punkt_res is not None and int(punkt_res["antal_djup_utvarderade"]) > 0:
        andel_10cm = _rent_tal(punkt_res.get("andel_inom_10cm_cell"))
        andel_klass = _rent_tal(punkt_res.get("andel_samma_djupklass_cell"))
        n_for_lag_ra = punkt_res.get("antal_mer_an_en_klass_for_lag_cell")
        n_for_lag = int(n_for_lag_ra) if n_for_lag_ra is not None else None
        medianfel = _rent_tal(punkt_res.get("medianfel_cell_m"))

        krav["kontrollpunkter_inom_10cm"] = {
            "grans": f">= {min_andel_10cm * 100:.0f} % inom ± {tol_10cm:.2f} m",
            "uppmatt": andel_10cm,
            "uppfylld": (andel_10cm is not None and andel_10cm >= min_andel_10cm),
        }
        krav["djupklass_samma_andel"] = {
            "grans": f">= {min_andel_klass * 100:.0f} % i samma djupklass (<0,1; 0,1–0,3; 0,3–0,5; >0,5 m)",
            "uppmatt": andel_klass,
            "uppfylld": (andel_klass is not None and andel_klass >= min_andel_klass),
        }
        krav["djupklass_mer_an_en_klass_for_lag"] = {
            "grans": f"<= {max_for_lag} punkter mer än en klass för låga",
            "uppmatt": n_for_lag,
            "uppfylld": (n_for_lag is not None and n_for_lag <= max_for_lag),
        }
        krav["medianfel_m"] = {
            "grans": f">= {min_medianfel:.2f} m (aldrig negativt)",
            "uppmatt": medianfel,
            "uppfylld": (medianfel is not None and medianfel >= min_medianfel),
        }

        # Informativa äldre (2026-11-29) fält bevaras bakåtkompatibelt utan att styra 2026-12-04-godkännandet
        med_abs = _rent_tal(punkt_res.get("median_abs_avvikelse_cell_m"))
        andel_5cm = _rent_tal(punkt_res.get("andel_inom_intervall_plus_minus_5cm_cell"))
        krav["mike21_median_avvikelse_m"] = {
            "grans": "<= 0.05 m (historisk 2026-11-29-gräns, informativ)",
            "uppmatt": med_abs,
            "uppfylld": (med_abs is not None and med_abs <= 0.05),
            "informativ": True,
        }
        krav["mike21_andel_inom_5cm"] = {
            "grans": ">= 80 % inom intervall ± 0,05 m (historisk 2026-11-29-gräns, informativ)",
            "uppmatt": andel_5cm,
            "uppfylld": (andel_5cm is not None and andel_5cm >= 0.80),
            "informativ": True,
        }

        andel_10cm_utv = _rent_tal(punkt_res.get("andel_inom_10cm_utvarderad"))
        andel_klass_utv = _rent_tal(punkt_res.get("andel_samma_djupklass_utvarderad"))
        n_for_lag_utv_ra = punkt_res.get("antal_mer_an_en_klass_for_lag_utvarderad")
        n_for_lag_utv = int(n_for_lag_utv_ra) if n_for_lag_utv_ra is not None else None
        medianfel_utv = _rent_tal(punkt_res.get("medianfel_utvarderad_m"))
        uppfyller_geometri: bool | None = None
        if (
            andel_10cm_utv is not None
            and andel_klass_utv is not None
            and n_for_lag_utv is not None
            and medianfel_utv is not None
        ):
            uppfyller_geometri = bool(
                andel_10cm_utv >= min_andel_10cm
                and andel_klass_utv >= min_andel_klass
                and n_for_lag_utv <= max_for_lag
                and medianfel_utv >= min_medianfel
            )

        utv_krav_primara = [
            krav["kontrollpunkter_inom_10cm"]["uppfylld"],
            krav["djupklass_samma_andel"]["uppfylld"],
            krav["djupklass_mer_an_en_klass_for_lag"]["uppfylld"],
            krav["medianfel_m"]["uppfylld"],
        ]
        mike21_del: dict[str, Any] = {
            "tillganglig": True,
            "ar_fullvardigt_facit": True,
            "kalla": "Göteborgs Stad, Kretslopp och vatten (offentliga MIKE 21 / P110-utredningar)",
            "antal_djup_utvarderade": int(punkt_res["antal_djup_utvarderade"]),
            "antal_omrade_max_punkter": punkt_res.get("antal_omrade_max_punkter", 0),
            "andel_inom_10cm_cell": andel_10cm,
            "andel_samma_djupklass_cell": andel_klass,
            "antal_mer_an_en_klass_for_lag_cell": n_for_lag,
            "medianfel_cell_m": medianfel,
            "andel_inom_10cm_utvarderad": andel_10cm_utv,
            "andel_samma_djupklass_utvarderad": andel_klass_utv,
            "antal_mer_an_en_klass_for_lag_utvarderad": n_for_lag_utv,
            "medianfel_utvarderad_m": medianfel_utv,
            "median_abs_avvikelse_cell_m": med_abs,
            "andel_inom_intervall_plus_minus_5cm_cell": andel_5cm,
            "median_abs_avvikelse_utvarderad_m": _rent_tal(
                punkt_res.get("median_abs_avvikelse_utvarderad_m")
            ),
            "andel_inom_intervall_plus_minus_5cm_utvarderad": _rent_tal(
                punkt_res.get("andel_inom_intervall_plus_minus_5cm_utvarderad")
            ),
            "andel_inom_intervall_plus_minus_5cm_15m": punkt_res.get(
                "andel_inom_intervall_plus_minus_5cm_15m"
            ),
            "antal_djup_exkl_vatten_byggnad": punkt_res.get("antal_djup_exkl_vatten_byggnad"),
            "median_abs_avvikelse_exkl_vatten_byggnad_m": punkt_res.get(
                "median_abs_avvikelse_exkl_vatten_byggnad_m"
            ),
            "uppfyller_a13": bool(all(v is True for v in utv_krav_primara)),
            "uppfyller_a13_geometrimatchad": uppfyller_geometri,
        }
    else:
        for nyckel, grans in (
            ("kontrollpunkter_inom_10cm", f">= {min_andel_10cm * 100:.0f} % inom ± {tol_10cm:.2f} m"),
            ("djupklass_samma_andel", f">= {min_andel_klass * 100:.0f} % i samma djupklass (<0,1; 0,1–0,3; 0,3–0,5; >0,5 m)"),
            ("djupklass_mer_an_en_klass_for_lag", f"<= {max_for_lag} punkter mer än en klass för låga"),
            ("medianfel_m", f">= {min_medianfel:.2f} m (aldrig negativt)"),
        ):
            krav[nyckel] = {
                "grans": grans,
                "uppmatt": None,
                "uppfylld": None,
                "kommentar": "Inga utvärderade MIKE 21-djuppunkter i körningen.",
            }
        krav["mike21_median_avvikelse_m"] = {
            "grans": "<= 0.05 m (historisk 2026-11-29-gräns, informativ)",
            "uppmatt": None,
            "uppfylld": None,
            "informativ": True,
            "kommentar": "Inga utvärderade MIKE 21-djuppunkter i körningen.",
        }
        krav["mike21_andel_inom_5cm"] = {
            "grans": ">= 80 % inom intervall ± 0,05 m (historisk 2026-11-29-gräns, informativ)",
            "uppmatt": None,
            "uppfylld": None,
            "informativ": True,
            "kommentar": "Inga utvärderade MIKE 21-djuppunkter i körningen.",
        }
        mike21_del = {
            "tillganglig": False,
            "ar_fullvardigt_facit": True,
            "skal": "Inga MIKE 21-djupkontrollpunkter utvärderade i denna körning.",
            "uppfyller_a13": None,
        }

    # 2b. Riktning före/efter förslag (där facit ändras > 0,05 m)
    riktning_troskel = float(A13_SKYFALL_GRANSER["riktning_troskel_m"])
    if riktning_res is not None:
        n_andrade = int(riktning_res.get("antal_andrade_over_troskel", 0))
        n_ratt = int(riktning_res.get("antal_ratt_tecken", 0))
        andel_ratt = _rent_tal(riktning_res.get("andel_ratt_tecken"))
        krav["riktning_fore_efter"] = {
            "grans": f"Rätt tecken där facit ändras > {riktning_troskel:.2f} m",
            "uppmatt": andel_ratt,
            "antal_andrade_over_troskel": n_andrade,
            "antal_ratt_tecken": n_ratt,
            "uppfylld": (n_ratt == n_andrade) if n_andrade > 0 else None,
        }
        if n_andrade == 0:
            krav["riktning_fore_efter"]["kommentar"] = (
                f"Ingen referenspunkt ändras > {riktning_troskel:.2f} m mellan före och efter."
            )
    else:
        krav["riktning_fore_efter"] = {
            "grans": f"Rätt tecken där facit ändras > {riktning_troskel:.2f} m",
            "uppmatt": None,
            "uppfylld": None,
            "kommentar": "Ingen före/efter-jämförelse angiven i enstaka körning.",
        }

    # 3. (b) SMHI 2026 10 m LISFLOOD-FP
    if raster_res is not None and ref_kalla == "smhi_2026" and raster_res.get("vid_0_20_m") is not None:
        m20 = raster_res["vid_0_20_m"]
        iou_20 = _rent_tal(m20.get("iou_vat"))
        rec_20 = _rent_tal(m20.get("recall_vat"))
        krav["smhi_iou_vid_0_20m"] = {
            "grans": f">= {A13_SKYFALL_GRANSER['smhi_min_iou']:.2f} vid >= 0,20 m",
            "uppmatt": iou_20,
            "uppfylld": (iou_20 is not None and iou_20 >= float(A13_SKYFALL_GRANSER["smhi_min_iou"])),
        }
        krav["smhi_recall_vid_0_20m"] = {
            "grans": f">= {A13_SKYFALL_GRANSER['smhi_min_recall']:.2f} vid >= 0,20 m",
            "uppmatt": rec_20,
            "uppfylld": (rec_20 is not None and rec_20 >= float(A13_SKYFALL_GRANSER["smhi_min_recall"])),
        }
        smhi_del: dict[str, Any] = {
            "tillganglig": True,
            "ar_fullvardigt_facit": True,
            "kalla": "SMHI 2026 nationell skyfallskartering (LISFLOOD-FP v8.2.1, 10 m)",
            "vid_0_20_m": m20,
            "upplosnings_och_argangsanalys": {
                "floden_in_cellstorlek_m": raster_res.get("floden_in_cellstorlek_m"),
                "ref_in_cellstorlek_m": raster_res.get("ref_in_cellstorlek_m"),
                "jamforelse_cellstorlek_m": raster_res.get("cellstorlek_m"),
                "anmarkning": (
                    "Floden använder 2022 års 0,5 m DTM omsamplad till 1 m + 3D-byggnader; "
                    "SMHI 2026 använder 10 m LISFLOOD-FP. Kvarvarande avvikelser från upplösning, "
                    "markslagsklassning och höjdmodellens årgång ska bedömas separat."
                ),
            },
            "uppfyller_a13": bool(
                krav["smhi_iou_vid_0_20m"]["uppfylld"]
                and krav["smhi_recall_vid_0_20m"]["uppfylld"]
            ),
        }
    else:
        krav["smhi_iou_vid_0_20m"] = {
            "grans": f">= {A13_SKYFALL_GRANSER['smhi_min_iou']:.2f} vid >= 0,20 m",
            "uppmatt": None,
            "uppfylld": None,
            "kommentar": "Inget lokalt SMHI 2026 10 m LISFLOOD-FP-raster angivet (--ref-kalla smhi_2026).",
        }
        krav["smhi_recall_vid_0_20m"] = {
            "grans": f">= {A13_SKYFALL_GRANSER['smhi_min_recall']:.2f} vid >= 0,20 m",
            "uppmatt": None,
            "uppfylld": None,
            "kommentar": "Inget lokalt SMHI 2026 10 m LISFLOOD-FP-raster angivet (--ref-kalla smhi_2026).",
        }
        smhi_del = {
            "tillganglig": False,
            "ar_fullvardigt_facit": True,
            "skal": "Inget lokalt SMHI 2026 10 m LISFLOOD-FP-raster angivet.",
            "uppfyller_a13": None,
        }

    # 4. (c) Äldre LstO-lågpunktskartering — alltid uttryckligen märkt som EJ fullvärdigt facit!
    if raster_res is not None and ref_kalla == "lsto_lagpunkter":
        lsto_del: dict[str, Any] = {
            "tillganglig": True,
            "ar_fullvardigt_hydrodynamiskt_facit": False,
            "anmarkning": (
                "Äldre statisk 2 m NNH-lågpunktsanalys (Länsstyrelsen Västra Götaland) utan "
                "3D-byggnader, takavrinning eller hydrodynamik. Redovisas enbart som "
                "upplysning och ingår INTE i A13-godkännandet."
            ),
            "iou_primar": raster_res.get("iou_vat"),
            "recall_primar": raster_res.get("recall_vat"),
            "vid_0_20_m": raster_res.get("vid_0_20_m"),
        }
    else:
        lsto_del = {
            "tillganglig": False,
            "ar_fullvardigt_hydrodynamiskt_facit": False,
            "anmarkning": (
                "Äldre LstO-lågpunktskartering är ej fullvärdigt hydrodynamiskt facit och "
                "har inte angetts i denna körning."
            ),
        }

    uppdelning = {
        "mike21_kretslopp_och_vatten": mike21_del,
        "smhi_2026_lisflood_10m": smhi_del,
        "lsto_aldre_lagpunktskartering": lsto_del,
    }

    utvarderade_utfall = [
        post["uppfylld"]
        for post in krav.values()
        if post["uppfylld"] is not None and not post.get("informativ", False)
    ]
    saknar_externt_facit = any(
        post["uppfylld"] is None
        for post in krav.values()
        if not post.get("informativ", False)
    )
    if not utvarderade_utfall:
        samlat: bool | None = None
    elif any(v is False for v in utvarderade_utfall):
        samlat = False
    elif saknar_externt_facit:
        samlat = None
    else:
        samlat = True

    a13 = {
        "godkand_av": "Joel (2026-12-04, docs/BESLUT.md & docs/VALIDERING.md; ersätter A13 från 2026-11-29)",
        "granser": dict(A13_SKYFALL_GRANSER),
        "krav": krav,
        "alla_provade_krav_uppfyllda": (
            all(utvarderade_utfall) if utvarderade_utfall else None
        ),
        "komplett_a13_uppfylld": samlat,
        "saknar_externt_facit": saknar_externt_facit,
    }
    return a13, uppdelning


def _fmt_tal(v: float | None, dec: int = 4, enhet: str = "") -> str:
    if v is None:
        return "–"
    return f"{v:.{dec}f}{enhet}"


def formatera_rapport_md(dok: Mapping[str, Any]) -> str:
    """Formaterar K37-jämförelsedokumentet som läsbar, saklig Markdown-rapport (inga procentbetyg)."""
    fall = dok["delar"]["skyfall"]["fall"][0]
    det = fall["detaljer"]
    rader: list[str] = [
        f"# T09b / Etapp 4 Skyfallsjämförelse — `{fall['id']}`",
        "",
        f"- **Format:** `{dok['format']}`",
        f"- **Skapad (UTC):** `{dok['skapad_utc']}`",
        f"- **Kodversion:** `{dok['kodversion']}`",
    ]
    if det.get("omrade"):
        rader.append(f"- **Område:** `{det['omrade']}`")
    if det.get("profil"):
        rader.append(f"- **Profil:** `{det['profil']}`")
    rader.append("")

    sim = det.get("simulering_2d")
    if sim is not None:
        fys = sim["fysik"]
        rim = sim["rimlighet"]
        regn = sim["regn"]
        dom = sim["doman"]
        rader.extend(
            [
                "## 2D-simulering (`vatten.2d`) och fysikalisk rimlighet",
                "",
                f"- **Profilkälla:** {sim['profil_konfig']['kalla']}",
                f"- **Regn:** `{regn['namn']}` (`{regn['total_djup_mm']:.2f} mm`, sluttid `{regn['slut_tid_s']:.0f} s`)",
                f"- **Domän:** `{dom['hojd_celler']}×{dom['bredd_celler']}` fina celler (`{dom['cellstorlek_fin_m']:g} m`), "
                f"subgrid `{dom['subgrid_faktor']}×` (`{dom['cellstorlek_grov_m']:g} m`), rutor: `{', '.join(dom['rutor'])}`",
                f"- **Maxdjup:** `{_fmt_tal(fys['max_djup_m'], 4, ' m')}` | "
                f"**Maxhastighet:** `{_fmt_tal(fys['max_hastighet_m_s'], 3, ' m/s')}` "
                f"(spikar > {rim['max_hastighet_grans_m_s']:.1f} m/s: `{rim['antal_hastighetsspikar']}`) | "
                f"**Max fara:** `{_fmt_tal(fys['max_fara_m2_s'], 4, ' m²/s')}`",
                f"- **Massbalans:** in `{fys['in_m3']:.1f} m³`, ut `{fys['ut_m3']:.1f} m³`, "
                f"lagrat `{fys['lagrat_m3']:.1f} m³`, initial `{fys['initial_forlust_m3']:.1f} m³`, "
                f"infiltrerat `{fys['infiltrerat_m3']:.1f} m³`, avtappat `{fys['avtappat_m3']:.1f} m³`, "
                f"relativt volymfel `{fys['volymfel_rel']:.3e}`",
                f"- **Rimlighetskontroll (`vatten.rimlighet`):** `rimlighet_ok={rim['rimlighet_ok']}`, "
                f"artefaktflaggor: `{len(rim['artefakt_flaggor'])}`",
                "",
            ]
        )
        if sim.get("varningar"):
            rader.append("**Varningar och datanoteringar:**")
            for v in sim["varningar"]:
                rader.append(f"- {v}")
            rader.append("")

    a13 = det.get("a13_utvardering")
    if a13 is not None:
        rader.extend(
            [
                "## Utvärdering mot gällande godkännandegränser (2026-12-04, ersätter A13 från 2026-11-29)",
                "",
                "| Delkrav | Gällande gräns | Uppmätt | Utfall |",
                "|---|---|---|---|",
            ]
        )
        for namn, post in a13["krav"].items():
            if namn == "hastighetsspikar":
                uppmatt_s = (
                    f"{post['uppmatt_spikar']} spikar (max {_fmt_tal(post['uppmatt_max_hastighet_m_s'], 3, ' m/s')})"
                    if post["uppmatt_spikar"] is not None
                    else "ej kört"
                )
            elif namn == "volymfel_rel":
                uppmatt_s = f"{post['uppmatt']:.3e}" if post["uppmatt"] is not None else "ej kört"
            elif namn in (
                "kontrollpunkter_inom_10cm",
                "djupklass_samma_andel",
                "riktning_fore_efter",
                "mike21_andel_inom_5cm",
            ):
                uppmatt_s = f"{post['uppmatt'] * 100:.1f} %" if post["uppmatt"] is not None else "ej prövat"
            elif namn == "djupklass_mer_an_en_klass_for_lag":
                uppmatt_s = str(post["uppmatt"]) if post["uppmatt"] is not None else "ej prövat"
            else:
                uppmatt_s = _fmt_tal(post["uppmatt"], 4) if post["uppmatt"] is not None else "ej prövat"
            utfall_s = {True: "uppfyllt", False: "EJ UPPFYLLT", None: "ej prövat (saknar facit/körning)"}[
                post["uppfylld"]
            ]
            rader.append(f"| `{namn}` | {post['grans']} | {uppmatt_s} | {utfall_s} |")
        rader.append("")

    upp = det.get("referens_uppdelning")
    if upp is not None:
        rader.extend(
            [
                "## Tredelad referensredovisning",
                "",
                f"1. **Kretslopp & vatten MIKE 21:** tillgänglig=`{upp['mike21_kretslopp_och_vatten']['tillganglig']}`",
                f"2. **SMHI 2026 10 m LISFLOOD-FP:** tillgänglig=`{upp['smhi_2026_lisflood_10m']['tillganglig']}`",
                f"3. **Äldre LstO-lågpunktskartering (ej fullvärdigt hydrodynamiskt facit):** "
                f"tillgänglig=`{upp['lsto_aldre_lagpunktskartering']['tillganglig']}`",
                "",
            ]
        )

    rj = det.get("raster_jamforelse")
    if rj is not None:
        kalla_etikett = det.get("ref_kalla") or "referensraster"
        rader.extend(
            [
                f"## Rasterjämförelse (Floden vs `{kalla_etikett}`)",
                "",
                f"- **Jämförda celler:** `{rj['antal_celler_jamforda']}` (cellstorlek `{rj['cellstorlek_m']:g} m`, maskerade vattenceller: `{rj['maskerade_vattenceller']}`)",
                f"- **MAE:** `{_fmt_tal(rj['mae_m'], 4, ' m')}` | **RMSE:** `{_fmt_tal(rj['rmse_m'], 4, ' m')}` | **Bias:** `{_fmt_tal(rj['bias_m'], 4, ' m')}` | **P95 |fel|:** `{_fmt_tal(rj['p95_abs_fel_m'], 4, ' m')}`",
                f"- **Våtmarks-IoU (≥ {rj['primar_troskel_m']:g} m):** `{_fmt_tal(rj['iou_vat'], 4)}` (precision `{_fmt_tal(rj['precision_vat'], 4)}`, recall `{_fmt_tal(rj['recall_vat'], 4)}`)",
                f"- **Våt yta (Floden / Referens):** `{rj['vat_yta_floden_m2']:.1f} m²` / `{rj['vat_yta_ref_m2']:.1f} m²`",
                "",
            ]
        )
        if rj.get("vid_0_20_m") is not None:
            m20 = rj["vid_0_20_m"]
            rader.append(
                f"- **Vid A13-tröskel ≥ 0,20 m:** IoU `{_fmt_tal(m20['iou_vat'], 4)}`, "
                f"precision `{_fmt_tal(m20['precision_vat'], 4)}`, recall `{_fmt_tal(m20['recall_vat'], 4)}`"
            )
            rader.append("")
        if rj.get("trosklar"):
            rader.extend(
                [
                    "| Tröskel (m) | IoU | Precision | Recall | Våt yta Floden (m²) | Våt yta Ref (m²) |",
                    "|---:|---:|---:|---:|---:|---:|",
                ]
            )
            for t in rj["trosklar"]:
                rader.append(
                    f"| {t['troskel_m']:.2f} | {_fmt_tal(t['iou_vat'], 4)} | "
                    f"{_fmt_tal(t['precision_vat'], 4)} | {_fmt_tal(t['recall_vat'], 4)} | "
                    f"{t['vat_yta_floden_m2']:.1f} | {t['vat_yta_ref_m2']:.1f} |"
                )
            rader.append("")

    pj = det.get("punkt_jamforelse")
    if pj is not None:
        rader.extend(
            [
                "## Kontrollpunkter (Kretslopp & vatten MIKE 21 / kommunala utredningar)",
                "",
                f"- **Utvärderade djuppunkter:** `{pj['antal_djup_utvarderade']}` / `{pj['antal_punkter_totalt']}` "
                f"(varav `omrade_max`: `{pj.get('antal_omrade_max_punkter', 0)}`)",
                f"- **Strikt enskild cell:** inom exakt intervall `{pj['antal_inom_intervall_cell']}`, "
                f"inom ±0,05 m `{pj['antal_inom_intervall_plus_minus_5cm_cell']}`, "
                f"median |avvikelse| `{_fmt_tal(pj.get('median_abs_avvikelse_cell_m'), 4, ' m')}`",
                f"- **Geometrimatchad (`punkt` / `omrade_max`):** inom exakt intervall `{pj.get('antal_inom_intervall_utvarderad', '–')}`, "
                f"inom ±0,05 m `{pj.get('antal_inom_intervall_plus_minus_5cm_utvarderad', '–')}`, "
                f"median |avvikelse| `{_fmt_tal(pj.get('median_abs_avvikelse_utvarderad_m'), 4, ' m')}`",
                "",
                "| ID | Område | Typ | Markslag | Ref (m) | Cell (m) | Utvärderat (m) | ±15 m max (m) | Cell (±5 cm) | Geometri (±5 cm) |",
                "|---|---|---|---:|---|---:|---:|---:|---|---|",
            ]
        )
        for p in pj["punkter"]:
            if p["ref_djup_min_m"] is not None or p["ref_djup_max_m"] is not None:
                lo_s = f"{p['ref_djup_min_m']:.2f}" if p["ref_djup_min_m"] is not None else "–"
                hi_s = f"{p['ref_djup_max_m']:.2f}" if p["ref_djup_max_m"] is not None else "∞"
                ref_s = f"{lo_s}–{hi_s}"
            elif p["ref_djup_m"] is not None:
                ref_s = f"{p['ref_djup_m']:.2f}"
            else:
                ref_s = f"({p['typ']})"

            def _status_etikett(utanfor_b: bool, exakt_b: bool | None, fem_b: bool | None) -> str:
                if utanfor_b:
                    return "utanför raster"
                if exakt_b is True:
                    return "ja (exakt)"
                if fem_b is True:
                    return "ja (±5 cm)"
                if exakt_b is False:
                    return "nej"
                return "info"

            status_cell = _status_etikett(
                bool(p["utanfor_raster"]),
                p.get("inom_intervall"),
                p.get("inom_intervall_plus_minus_5cm"),
            )
            status_utv = _status_etikett(
                bool(p["utanfor_raster"]),
                p.get("inom_intervall_utvarderad"),
                p.get("inom_intervall_plus_minus_5cm_utvarderad"),
            )
            ms_s = str(p["markslag_kod"]) if p.get("markslag_kod") is not None else "–"
            utv_typ_s = str(p.get("utvarderingstyp", "punkt"))
            if utv_typ_s == "omrade_max":
                utv_typ_s = f"omrade_max({float(p.get('utvarderingsradie_m', 0.0)):g}m)"
            rader.append(
                f"| `{p['id']}` | `{p['omrade']}` | `{utv_typ_s}` | {ms_s} | {ref_s} | "
                f"{_fmt_tal(p['floden_cell_m'], 3)} | {_fmt_tal(p.get('floden_utvarderat_m'), 3)} | "
                f"{_fmt_tal(p.get('floden_max_15m_m'), 3)} | {status_cell} | {status_utv} |"
            )
        rader.append("")

    rader.extend(["## Indata-proveniens (SHA-256)", ""])
    for nyckel, post in det["proveniens"]["indata_sha256"].items():
        rader.append(f"- `{nyckel}`: `{post['fil']}` (`{post['sha256']}`)")
    rader.append("")
    return "\n".join(rader)


def _sanitera_maskininfo(maskin: Mapping[str, Any]) -> dict[str, Any]:
    """Tar bort absoluta lokala arbetsmappssökvägar ur K37 `maskin` (A12-hygien)."""
    ut = dict(maskin)
    rust = ut.get("rust_karna")
    if isinstance(rust, Mapping):
        rust_ren = dict(rust)
        sokvag = rust_ren.get("sokvag")
        if isinstance(sokvag, str) and sokvag:
            rust_ren["sokvag"] = Path(sokvag).name
        ut["rust_karna"] = rust_ren
    return ut


def kor_jamforelse(
    *,
    floden_raster: Path,
    ref_raster: Path | None = None,
    ref_punkter: Path | None = None,
    mask_vatten: Path | None = None,
    manifest: Path | None = None,
    troskel_m: float = 0.10,
    skala_m: float | None = None,
    omrade: str | None = None,
    profil: str | None = None,
    ref_kalla: str = "auto",
    simulering_2d: Mapping[str, Any] | None = None,
    riktning_res: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Kör komplett T09b/Etapp 4-jämförelse och returnerar ett K37-validerat dokument."""
    if ref_raster is None and ref_punkter is None and simulering_2d is None:
        raise ValueError("Ange minst en av --ref-raster, --ref-punkter eller 2D-simulering.")

    eff_ref_kalla = _detektera_ref_kalla(ref_raster, ref_kalla)

    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        raster_res: dict[str, Any] | None = None
        if ref_raster is not None:
            raster_res = jamfor_rastrer(
                floden_raster,
                ref_raster,
                mask_vatten_fil=mask_vatten,
                troskel_m=troskel_m,
                skala_m=skala_m,
            )

        punkt_res: dict[str, Any] | None = None
        if ref_punkter is not None:
            punkt_res = jamfor_kontrollpunkter(
                floden_raster,
                ref_punkter,
                omrade=omrade,
                mask_vatten_fil=mask_vatten,
            )

        manifest_meta: dict[str, Any] | None = None
        if manifest is not None:
            manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
            if isinstance(manifest_data, Mapping):
                manifest_meta = {
                    "kodversion": manifest_data.get("kodversion"),
                    "skapad_utc": manifest_data.get("skapad_utc"),
                    "parametrar": manifest_data.get("parametrar"),
                }

        indata_sha: dict[str, dict[str, str]] = {
            "floden_raster": {"fil": floden_raster.name, "sha256": sha256_fil(floden_raster)},
        }
        for nyckel, fil in (
            ("ref_raster", ref_raster),
            ("ref_punkter", ref_punkter),
            ("mask_vatten", mask_vatten),
            ("manifest", manifest),
        ):
            if fil is not None:
                indata_sha[nyckel] = {"fil": fil.name, "sha256": sha256_fil(fil)}
    finally:
        _, topp_b = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    tid_s = time.perf_counter() - t0

    sim_ren: dict[str, Any] | None = None
    if simulering_2d is not None:
        sim_ren = {k: v for k, v in simulering_2d.items() if k != "filer"}

    a13_res, uppdelning = utvardera_skyfall_a13(
        simulering=sim_ren,
        punkt_res=punkt_res,
        raster_res=raster_res,
        ref_kalla=eff_ref_kalla,
        riktning_res=riktning_res,
    )

    avvikelse: dict[str, Any] | None = None
    if raster_res is not None and raster_res["mae_m"] is not None:
        avvikelse = {
            "varde": float(raster_res["mae_m"]),
            "enhet": "m",
            "godkand": None,
        }
    elif punkt_res is not None and punkt_res["medel_abs_avvikelse_cell_m"] is not None:
        avvikelse = {
            "varde": float(punkt_res["medel_abs_avvikelse_cell_m"]),
            "enhet": "m",
            "godkand": (
                punkt_res["antal_inom_intervall_cell"] == punkt_res["antal_djup_utvarderade"]
                if punkt_res["antal_djup_utvarderade"] > 0
                else None
            ),
        }

    del_suffix = f"-{profil}" if profil else ""
    fall_id = f"t09b-{omrade}{del_suffix}" if omrade else f"t09b-skyfall{del_suffix}"
    fall_post: dict[str, Any] = {
        "id": fall_id,
        "status": "ok",
        "tid_s": {"median": round(tid_s, 6)},
        "minne": {
            "rss_topp_mb": None,
            "tracemalloc_topp_mb": round(topp_b / (1024.0 * 1024.0), 3),
        },
        "avvikelse": avvikelse,
        "detaljer": {
            "omrade": omrade,
            "profil": profil,
            "ref_kalla": eff_ref_kalla,
            "proveniens": {
                "indata_sha256": indata_sha,
                "manifest": manifest_meta,
            },
            "simulering_2d": sim_ren,
            "raster_jamforelse": raster_res,
            "punkt_jamforelse": punkt_res,
            "referens_uppdelning": uppdelning,
            "a13_utvardering": a13_res,
        },
    }

    return skapa_dokument(
        kalla="server",
        kodversion=hamta_kodversion(),
        maskin=_sanitera_maskininfo(maskininfo()),
        installning={
            "verktyg": "jamfor_smhi_skyfall",
            "omrade": omrade,
            "profil": profil,
            "ref_kalla": eff_ref_kalla,
            "troskel_m": troskel_m,
            "skala_m": skala_m,
            "har_2d_simulering": sim_ren is not None,
            "har_ref_raster": ref_raster is not None,
            "har_ref_punkter": ref_punkter is not None,
            "har_vattenmask": mask_vatten is not None,
        },
        delar={
            "skyfall": {
                "status": "kord",
                "fall": [fall_post],
            }
        },
        anmarkning=(
            "T09b / Etapp 4 deterministisk lika-mot-lika skyfallsjämförelse "
            "(MIKE 21-kontrollpunkter, SMHI 2026 10 m LISFLOOD-FP och äldre LstO särredovisade)."
        ),
    )


def main(argv: Sequence[str] | None = None) -> int:
    ap = bygg_parser()
    args = ap.parse_args(argv)

    if int(args.subgrid_faktor) < 1:
        print(
            f"Fel: --subgrid-faktor måste vara >= 1, fick {args.subgrid_faktor}.",
            file=sys.stderr,
        )
        return 2

    kor_2d = args.k1_rutor is not None or args.geografi is not None
    if not kor_2d and args.floden_raster is None:
        print(
            "Fel: ange antingen --floden-raster eller 2D-indata (--k1-rutor / --geografi).",
            file=sys.stderr,
        )
        return 2
    if not kor_2d and args.ref_raster is None and args.ref_punkter is None:
        print(
            "Fel: ange minst en av --ref-raster eller --ref-punkter.",
            file=sys.stderr,
        )
        return 2

    for flagga, fil in (
        ("--floden-raster", args.floden_raster),
        ("--ref-raster", args.ref_raster),
        ("--ref-punkter", args.ref_punkter),
        ("--mask-vatten", args.mask_vatten),
        ("--manifest", args.manifest),
    ):
        if fil is not None and not fil.is_file():
            print(f"Fel: filen för {flagga} saknas: {fil}", file=sys.stderr)
            return 2

    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        sim_res: dict[str, Any] | None = None
        floden_raster = args.floden_raster
        mask_vatten = args.mask_vatten

        eff_profil = str(args.profil) if args.profil is not None else ("konservativ" if kor_2d else None)
        if kor_2d:
            assert eff_profil is not None
            if args.k1_rutor is not None:
                rutor = list(args.k1_rutor)
            else:
                if args.geografi_rot is None:
                    raise ValueError("--geografi kräver även --geografi-rot.")
                rutor, _ = _losa_geografi_rutor(
                    args.geografi_rot,
                    str(args.geografi),
                    version=args.geografi_version,
                    rutnamn=args.rutor,
                )
            if args.ut_katalog is not None:
                ut_kat = args.ut_katalog
            else:
                temp_ctx = tempfile.TemporaryDirectory(prefix="floden_e4_2d_")
                ut_kat = Path(temp_ctx.name)
            sim_res = kor_2d_skyfall_for_jamforelse(
                rutor,
                profil=eff_profil,
                ut_katalog=ut_kat,
                omrade=args.omrade,
                ref_punkter=args.ref_punkter,
                varaktighet_min=args.varaktighet_min,
                klimatfaktor=args.klimatfaktor,
                avtappning_mm_h=args.avtappning_mm_h,
                jordart=args.jordart,
                smhi_avdrag_lage=str(args.smhi_avdrag_lage),
                subgrid_faktor=int(args.subgrid_faktor),
                efterrinning_s=float(args.efterrinning_s),
                takvatten=not bool(args.utan_takvatten),
                uppstroms_inflode=bool(args.uppstroms_inflode),
                uppstroms_metod=args.uppstroms_metod,
                uppstroms_buffert_rutor=int(args.uppstroms_buffert_rutor),
            )
            floden_raster = sim_res["filer"]["max_djup"]
            if mask_vatten is None:
                mask_vatten = sim_res["filer"]["markslag"]

        assert floden_raster is not None
        dok = kor_jamforelse(
            floden_raster=floden_raster,
            ref_raster=args.ref_raster,
            ref_punkter=args.ref_punkter,
            mask_vatten=mask_vatten,
            manifest=args.manifest,
            troskel_m=args.troskel_m,
            skala_m=args.skala_m,
            omrade=args.omrade,
            profil=eff_profil,
            ref_kalla=str(args.ref_kalla),
            simulering_2d=sim_res,
        )
    except (FileNotFoundError, ValueError, json.JSONDecodeError, KeyError) as exc:
        print(f"Fel: {exc}", file=sys.stderr)
        return 2
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    rapport_md = formatera_rapport_md(dok)

    if args.ut_json is not None:
        args.ut_json.parent.mkdir(parents=True, exist_ok=True)
        args.ut_json.write_text(
            json.dumps(dok, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    if args.ut_md is not None:
        args.ut_md.parent.mkdir(parents=True, exist_ok=True)
        args.ut_md.write_text(rapport_md, encoding="utf-8")

    print(rapport_md)
    if args.ut_json is not None:
        print(f"JSON skriven till: {args.ut_json}")
    if args.ut_md is not None:
        print(f"Markdown skriven till: {args.ut_md}")

    det = dok["delar"]["skyfall"]["fall"][0]["detaljer"]
    if args.krav_godkand:
        rj = det.get("raster_jamforelse")
        if rj is not None and rj["antal_celler_jamforda"] == 0:
            return 1
        a13 = det.get("a13_utvardering")
        if a13 is not None and a13.get("alla_provade_krav_uppfyllda") is False:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
