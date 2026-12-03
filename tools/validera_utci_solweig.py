"""Valideringsverktyg för termiskt mikroklimat: UTCI (Bröde 2012) och 6-riktnings T_mrt (SOLWEIG).

Jämför Flodens `src/mikroklimat/` deterministiskt på tre tydligt åtskilda nivåer:
1. Publicerade Bröde m.fl. (2012) / `UTCI_a002.f90` / `pythermalcomfort`-referenspunkter
   (15 punkter över hela stresskalan `-5..+4`, samt Hardy 1998 ITS-90 ångtryck och Brödes
   logaritmiska vindprofil).
2. Analytiska och syntetiska 6-riktnings `T_mrt`-referensfall (ISO 7726 / Prata 1996 /
   Lindberg m.fl. 2008 / Lindberg & Grimmond 2011 / Holmer m.fl. 2015) kontrollerade mot
   oberoende förstaprinicip-ekvationer och ett 2D-kvartersraster.
3. Valfri extern jämförelse mot SOLWEIG/UMEP GeoTIFF-raster (`--ref-tmrt-tif`, `--ref-utci-tif`),
   antingen mot Flodens sparade GeoTIFF (`--floden-tmrt-tif` / `--floden-utci-tif`) eller
   direkt mot en ny Floden-körning på samma rutnät (`--svf-tif` + `--skuggmask-tif`).
   När inget externt SOLWEIG/UMEP-raster anges sätts alltid `jamford_mot_solweig = false`.

Resultatet skrivs som ett giltigt K37-dokument (`floden-benchmark/v1`) och valfri saklig
Markdown-rapport med obligatoriskt A12-granskningshuvud (inga procentbetyg).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import tracemalloc
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from numpy.typing import NDArray

from benchmark.format import maskininfo, skapa_dokument
from gemensamt.hash import sha256_fil
from gemensamt.manifest import hamta_kodversion
from mikroklimat.fysik import (
    METODSTATUS_MIKROKLIMAT,
    berakna_varmestress,
    varmestress_till_dict,
)
from mikroklimat.tmrt import (
    ALBEDO_MARK_STANDARD,
    ALBEDO_VAGG_STANDARD,
    ALPHA_K_STANDARD,
    EMISSIVITET_MARK_STANDARD,
    EMISSIVITET_TRAD_STANDARD,
    EMISSIVITET_VAGG_STANDARD,
    EPS_P_STANDARD,
    KELVIN_OFFSET_C,
    STEFAN_BOLTZMANN_W_M2_K4,
    T_MARK_SOLTILLAGG_STANDARD_C,
    T_VAGG_SOLTILLAGG_STANDARD_C,
    TRAD_TRANSMISSIVITET_STANDARD,
    VAGG_SOLANDEL_STANDARD,
    VINKELFAKTOR_NED,
    VINKELFAKTOR_SIDA,
    VINKELFAKTOR_UPP,
    berakna_tmrt,
    klar_himmel_emissivitet_prata,
)
from mikroklimat.utci import (
    berakna_utci,
    klassificera_utci,
    mattat_angtryck_hpa,
    vind_fotgangarhojd_till_10m,
)


# Publicerade referenspunkter för UTCI_a002.f90 (Bröde m.fl. 2012, Int. J. Biometeorol. 56:481–494)
# och pythermalcomfort (`ts_utci.json`). Flodens kod ändrar aldrig de 210 koefficienterna.
@dataclass(frozen=True)
class UtciReferensPunkt:
    """En publicerad UTCI-referenspunkt ur `UTCI_a002.f90` / Bröde (2012)."""

    punkt_id: str
    beskrivning: str
    kalla: str
    t_luft_c: float
    t_mrt_c: float
    vind_10m_m_s: float
    relativ_fuktighet_pct: float
    ref_utci_a002_c: float
    forvantad_klass_id: int
    fiala_identitet_c: float | None = None


BRODE_UTCI_REFERENSPUNKTER: tuple[UtciReferensPunkt, ...] = (
    UtciReferensPunkt(
        punkt_id="brode_ref_20c",
        beskrivning="Referensvillkor (T_a=T_mrt=20 °C, v_10=0,5 m/s, RH=50 %)",
        kalla="Bröde m.fl. (2012) / UTCI_a002.f90 (globalt polynom-RMSE 1,1 °C mot Fiala)",
        t_luft_c=20.0,
        t_mrt_c=20.0,
        vind_10m_m_s=0.5,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=19.8476494539,
        forvantad_klass_id=0,
        fiala_identitet_c=20.0,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_25_27",
        beskrivning="Varm neutral (T_a=25, T_mrt=27, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        t_luft_c=25.0,
        t_mrt_c=27.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=25.190912,
        forvantad_klass_id=0,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_25_25",
        beskrivning="Isoterm neutral (T_a=25, T_mrt=25, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort exempel",
        t_luft_c=25.0,
        t_mrt_c=25.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=24.612126,
        forvantad_klass_id=0,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_19_24",
        beskrivning="Soligt vårväder (T_a=19, T_mrt=24, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        t_luft_c=19.0,
        t_mrt_c=24.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=20.028248,
        forvantad_klass_id=0,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_19_14",
        beskrivning="Skuggat vårväder (T_a=19, T_mrt=14, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        t_luft_c=19.0,
        t_mrt_c=14.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=16.766112,
        forvantad_klass_id=0,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_27_22_v1",
        beskrivning="Lätt vind i skugga (T_a=27, T_mrt=22, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        t_luft_c=27.0,
        t_mrt_c=22.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=25.433861,
        forvantad_klass_id=0,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_27_22_v10",
        beskrivning="Frisk vind i skugga (T_a=27, T_mrt=22, v_10=10,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        t_luft_c=27.0,
        t_mrt_c=22.0,
        vind_10m_m_s=10.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=20.013178,
        forvantad_klass_id=0,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_27_22_v16",
        beskrivning="Hård vind i skugga (T_a=27, T_mrt=22, v_10=16,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        t_luft_c=27.0,
        t_mrt_c=22.0,
        vind_10m_m_s=16.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=15.795433,
        forvantad_klass_id=0,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_30_27",
        beskrivning="Måttlig värmestress (T_a=30, T_mrt=27, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        t_luft_c=30.0,
        t_mrt_c=27.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=29.526872,
        forvantad_klass_id=1,
    ),
    UtciReferensPunkt(
        punkt_id="ts_utci_9_9",
        beskrivning="Svag köldstress (T_a=9, T_mrt=9, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        t_luft_c=9.0,
        t_mrt_c=9.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=8.654022,
        forvantad_klass_id=-1,
    ),
    UtciReferensPunkt(
        punkt_id="utci_a002_stark_varme",
        beskrivning="Stark värmestress i sol (T_a=30, T_mrt=60, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / Bröde m.fl. (2012)",
        t_luft_c=30.0,
        t_mrt_c=60.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=37.923599,
        forvantad_klass_id=2,
    ),
    UtciReferensPunkt(
        punkt_id="utci_a002_mycket_stark_varme",
        beskrivning="Mycket stark värmestress (T_a=35, T_mrt=65, v_10=0,5, RH=40 %)",
        kalla="UTCI_a002.f90 / Bröde m.fl. (2012)",
        t_luft_c=35.0,
        t_mrt_c=65.0,
        vind_10m_m_s=0.5,
        relativ_fuktighet_pct=40.0,
        ref_utci_a002_c=42.949248,
        forvantad_klass_id=3,
    ),
    UtciReferensPunkt(
        punkt_id="utci_a002_het_skugga",
        beskrivning="Hög lufttemperatur (T_a=40, T_mrt=40, v_10=1,0, RH=50 %)",
        kalla="UTCI_a002.f90 / Bröde m.fl. (2012)",
        t_luft_c=40.0,
        t_mrt_c=40.0,
        vind_10m_m_s=1.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=43.609084,
        forvantad_klass_id=3,
    ),
    UtciReferensPunkt(
        punkt_id="utci_a002_mycket_stark_kyla",
        beskrivning="Mycket stark köldstress (T_a=-10, T_mrt=-10, v_10=10,0, RH=50 %)",
        kalla="UTCI_a002.f90 / Bröde m.fl. (2012)",
        t_luft_c=-10.0,
        t_mrt_c=-10.0,
        vind_10m_m_s=10.0,
        relativ_fuktighet_pct=50.0,
        ref_utci_a002_c=-39.657197,
        forvantad_klass_id=-4,
    ),
    UtciReferensPunkt(
        punkt_id="utci_a002_extrem_kyla",
        beskrivning="Extrem köldstress (T_a=-30, T_mrt=-50, v_10=15,0, RH=20 %)",
        kalla="UTCI_a002.f90 / Bröde m.fl. (2012)",
        t_luft_c=-30.0,
        t_mrt_c=-50.0,
        vind_10m_m_s=15.0,
        relativ_fuktighet_pct=20.0,
        ref_utci_a002_c=-68.017374,
        forvantad_klass_id=-5,
    ),
)

# Tabellerade referensvärden ur Hardy (1998) ITS-90 över vatten [hPa].
HARDY_ITS90_REFERENS: tuple[tuple[float, float, float], ...] = (
    (0.0, 6.11213, 1e-3),
    (20.0, 23.3834, 1e-2),
    (40.0, 73.8127, 5e-2),
)

UTCI_POLYNOM_MAX_TOL_C = 1e-5
TMRT_ANALYTISK_MAX_TOL_C = 1e-11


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


def _rent_tal(varde: float | int | None) -> float | None:
    if varde is None:
        return None
    f = float(varde)
    return f if math.isfinite(f) else None


def validera_brode_utci_punkter() -> dict[str, Any]:
    """Kontrollerar Flodens UTCI, Hardy ITS-90 och vindskalning mot Bröde (2012) / UTCI_a002."""
    rader: list[dict[str, Any]] = []
    fel_lista: list[float] = []
    abs_fel_lista: list[float] = []
    klass_traff = 0

    for p in BRODE_UTCI_REFERENSPUNKTER:
        res = berakna_utci(p.t_luft_c, p.t_mrt_c, p.vind_10m_m_s, p.relativ_fuktighet_pct)
        floden_c = float(res.utci_c)
        klass_id = int(res.klass_id)
        diff_c = floden_c - p.ref_utci_a002_c
        abs_diff_c = abs(diff_c)
        klass_ok = klass_id == p.forvantad_klass_id
        if klass_ok:
            klass_traff += 1
        fel_lista.append(diff_c)
        abs_fel_lista.append(abs_diff_c)

        post: dict[str, Any] = {
            "punkt_id": p.punkt_id,
            "beskrivning": p.beskrivning,
            "kalla": p.kalla,
            "indata": {
                "t_luft_c": p.t_luft_c,
                "t_mrt_c": p.t_mrt_c,
                "vind_10m_m_s": p.vind_10m_m_s,
                "relativ_fuktighet_pct": p.relativ_fuktighet_pct,
            },
            "floden_utci_c": floden_c,
            "ref_utci_a002_c": p.ref_utci_a002_c,
            "avvikelse_c": diff_c,
            "abs_avvikelse_c": abs_diff_c,
            "floden_klass_id": klass_id,
            "forvantad_klass_id": p.forvantad_klass_id,
            "klass_match": klass_ok,
            "utanfor_giltighetsomrade": bool(res.utanfor_giltighetsomrade),
            "inom_polynom_tolerans": abs_diff_c <= UTCI_POLYNOM_MAX_TOL_C,
        }
        if p.fiala_identitet_c is not None:
            post["fiala_identitet_c"] = p.fiala_identitet_c
            post["residual_mot_fiala_c"] = floden_c - p.fiala_identitet_c
        rader.append(post)

    # Hardy (1998) ITS-90 mättat ångtryck.
    hardy_kontroller: list[dict[str, Any]] = []
    for t_c, ref_hpa, tol_hpa in HARDY_ITS90_REFERENS:
        es_hpa = float(mattat_angtryck_hpa(t_c))
        abs_fel = abs(es_hpa - ref_hpa)
        hardy_kontroller.append(
            {
                "t_luft_c": t_c,
                "floden_es_hpa": es_hpa,
                "ref_its90_hpa": ref_hpa,
                "abs_avvikelse_hpa": abs_fel,
                "tolerans_hpa": tol_hpa,
                "inom_tolerans": abs_fel <= tol_hpa,
            }
        )

    # Bröde (2012) logaritmisk vindprofil (z=1.1 m och z=1.5 m till 10 m över z0=0.01 m).
    vind_kontroller: list[dict[str, Any]] = []
    for z_m in (1.1, 1.5):
        facit_faktor = math.log(10.0 / 0.01) / math.log(z_m / 0.01)
        floden_v10 = float(vind_fotgangarhojd_till_10m(2.0, hojd_m=z_m, skrovlighet_z0_m=0.01))
        facit_v10 = 2.0 * facit_faktor
        abs_fel_v = abs(floden_v10 - facit_v10)
        vind_kontroller.append(
            {
                "hojd_m": z_m,
                "skrovlighet_z0_m": 0.01,
                "v_z_m_s": 2.0,
                "floden_v10_m_s": floden_v10,
                "analytisk_v10_m_s": facit_v10,
                "abs_avvikelse_m_s": abs_fel_v,
                "inom_tolerans": abs_fel_v <= 1e-13,
            }
        )

    fel_arr = np.asarray(fel_lista, dtype=np.float64)
    abs_arr = np.asarray(abs_fel_lista, dtype=np.float64)
    max_abs = float(np.max(abs_arr))
    alla_ok = (
        max_abs <= UTCI_POLYNOM_MAX_TOL_C
        and klass_traff == len(BRODE_UTCI_REFERENSPUNKTER)
        and all(h["inom_tolerans"] for h in hardy_kontroller)
        and all(v["inom_tolerans"] for v in vind_kontroller)
    )

    return {
        "referenskalla": "Bröde m.fl. (2012) / UTCI_a002.f90 / pythermalcomfort ts_utci.json",
        "antal_punkter": len(BRODE_UTCI_REFERENSPUNKTER),
        "antal_klass_match": klass_traff,
        "polynom_tolerans_c": UTCI_POLYNOM_MAX_TOL_C,
        "max_abs_fel_c": max_abs,
        "mae_c": float(np.mean(abs_arr)),
        "rmse_c": float(np.sqrt(np.mean(fel_arr**2))),
        "bias_c": float(np.mean(fel_arr)),
        "alla_inom_tolerans": alla_ok,
        "punkter": rader,
        "hardy_its90": hardy_kontroller,
        "vindprofil_brode": vind_kontroller,
    }


def _oberoende_6rikt_tmrt_c(
    *,
    svf: float,
    skuggmask: float,
    solhojd_rad: float,
    sol_direkt_w_m2: float,
    sol_diffus_w_m2: float,
    t_luft_c: float,
    relativ_fuktighet_pct: float,
    trad_mask: float = 0.0,
    emissivitet_himmel: float | None = None,
    emissivitet_mark: float = EMISSIVITET_MARK_STANDARD,
    emissivitet_vagg: float = EMISSIVITET_VAGG_STANDARD,
    albedo_mark: float = ALBEDO_MARK_STANDARD,
    albedo_vagg: float = ALBEDO_VAGG_STANDARD,
    t_mark_soltillagg_c: float = T_MARK_SOLTILLAGG_STANDARD_C,
    t_vagg_soltillagg_c: float = T_VAGG_SOLTILLAGG_STANDARD_C,
) -> float:
    """Oberoende skalär förstaprinicip-evaluering av ISO 7726 / Lindberg 6-riktnings T_mrt [°C]."""
    tk = t_luft_c + KELVIN_OFFSET_C
    eps_sky = (
        float(klar_himmel_emissivitet_prata(t_luft_c, relativ_fuktighet_pct))
        if emissivitet_himmel is None
        else emissivitet_himmel
    )
    tau_eff = 1.0 - trad_mask * (1.0 - TRAD_TRANSMISSIVITET_STANDARD)
    psi_sol = skuggmask * tau_eff
    svf_eff = svf * tau_eff
    f_trad = svf - svf_eff
    f_vagg = 1.0 - svf

    har_sol = solhojd_rad > 0.0 and sol_direkt_w_m2 > 0.0
    sin_h = math.sin(solhojd_rad) if solhojd_rad > 0.0 else 0.0
    cos_h = math.cos(solhojd_rad) if solhojd_rad > 0.0 else 0.0

    k_dir_h = sol_direkt_w_m2 * sin_h
    k_vagg_refl = albedo_vagg * f_vagg * (VAGG_SOLANDEL_STANDARD * k_dir_h + sol_diffus_w_m2)
    k_ned = psi_sol * k_dir_h + svf_eff * sol_diffus_w_m2 + k_vagg_refl
    k_upp = albedo_mark * k_ned
    k_sida = (
        (1.0 / math.pi) * psi_sol * sol_direkt_w_m2 * cos_h
        + 0.5 * svf_eff * sol_diffus_w_m2
        + 0.5 * k_vagg_refl
        + 0.5 * k_upp
    )

    tk_mark = tk + (psi_sol * t_mark_soltillagg_c if har_sol else 0.0)
    tk_vagg_sol = tk + (t_vagg_soltillagg_c if har_sol else 0.0)
    sigma_ta4 = STEFAN_BOLTZMANN_W_M2_K4 * (tk**4)
    l_sky = eps_sky * sigma_ta4
    l_trad = EMISSIVITET_TRAD_STANDARD * sigma_ta4 + (1.0 - EMISSIVITET_TRAD_STANDARD) * l_sky
    l_vagg = (
        emissivitet_vagg
        * STEFAN_BOLTZMANN_W_M2_K4
        * (VAGG_SOLANDEL_STANDARD * (tk_vagg_sol**4) + (1.0 - VAGG_SOLANDEL_STANDARD) * (tk**4))
        + (1.0 - emissivitet_vagg) * l_sky
    )
    l_ned = svf_eff * l_sky + f_trad * l_trad + f_vagg * l_vagg
    l_upp = emissivitet_mark * STEFAN_BOLTZMANN_W_M2_K4 * (tk_mark**4) + (
        1.0 - emissivitet_mark
    ) * l_ned
    l_sida = 0.5 * (l_ned + l_upp)

    s_str = ALPHA_K_STANDARD * (
        VINKELFAKTOR_NED * k_ned + VINKELFAKTOR_UPP * k_upp + 4.0 * VINKELFAKTOR_SIDA * k_sida
    ) + EPS_P_STANDARD * (
        VINKELFAKTOR_NED * l_ned + VINKELFAKTOR_UPP * l_upp + 4.0 * VINKELFAKTOR_SIDA * l_sida
    )
    return float((s_str / (EPS_P_STANDARD * STEFAN_BOLTZMANN_W_M2_K4)) ** 0.25 - KELVIN_OFFSET_C)


def validera_tmrt_solweig_referensfall() -> dict[str, Any]:
    """Kör 6-riktnings T_mrt- och värmestressfall (ISO 7726 / Lindberg / SOLWEIG)."""
    fall_spec: list[dict[str, Any]] = [
        {
            "fall_id": "S1_isoterm_svartkropp",
            "beskrivning": "Isoterm svartkroppsjämvikt (K=0, alla eps=1, T_yta=T_a=20 °C)",
            "referenskalla": "ISO 7726:1998 exakt analytisk identitet (T_mrt == T_a)",
            "params": {
                "svf": 1.0,
                "skuggmask": 0.0,
                "solhojd_rad": 0.0,
                "sol_direkt_w_m2": 0.0,
                "sol_diffus_w_m2": 0.0,
                "t_luft_c": 20.0,
                "relativ_fuktighet_pct": 50.0,
                "emissivitet_himmel": 1.0,
                "emissivitet_mark": 1.0,
                "emissivitet_vagg": 1.0,
                "t_mark_soltillagg_c": 0.0,
                "t_vagg_soltillagg_c": 0.0,
            },
            "vind_10m_m_s": 0.5,
            "exakt_facit_c": 20.0,
        },
        {
            "fall_id": "S2_klar_natt_prata",
            "beskrivning": "Klar natt över fri horisont (SVF=1, T_a=15 °C, RH=50 %, Prata 1996)",
            "referenskalla": "Prata (1996) + ISO 7726 6-riktnings långvågsbalans",
            "params": {
                "svf": 1.0,
                "skuggmask": 0.0,
                "solhojd_rad": -0.2,
                "sol_direkt_w_m2": 0.0,
                "sol_diffus_w_m2": 0.0,
                "t_luft_c": 15.0,
                "relativ_fuktighet_pct": 50.0,
            },
            "vind_10m_m_s": 1.5,
            "exakt_facit_c": None,
        },
        {
            "fall_id": "S3_solbelyst_torg_sommar",
            "beskrivning": (
                "Solbelyst öppet torg vid sommarsolstånd (SVF=1, sol=55°, DNI=800, diff=120)"
            ),
            "referenskalla": (
                "Lindberg m.fl. (2008) / Holmer m.fl. (2015) 6-riktnings cylindermodell"
            ),
            "params": {
                "svf": 1.0,
                "skuggmask": 1.0,
                "solhojd_rad": math.radians(55.0),
                "sol_direkt_w_m2": 800.0,
                "sol_diffus_w_m2": 120.0,
                "t_luft_c": 28.0,
                "relativ_fuktighet_pct": 45.0,
            },
            "vind_10m_m_s": 2.0,
            "exakt_facit_c": None,
        },
        {
            "fall_id": "S4_skuggat_gaturum",
            "beskrivning": "Skuggat tätt gaturum (SVF=0,35, skuggmask=0, samma sommarväder som S3)",
            "referenskalla": "Lindberg m.fl. (2008) 6-riktnings skuggeffekt",
            "params": {
                "svf": 0.35,
                "skuggmask": 0.0,
                "solhojd_rad": math.radians(55.0),
                "sol_direkt_w_m2": 800.0,
                "sol_diffus_w_m2": 120.0,
                "t_luft_c": 28.0,
                "relativ_fuktighet_pct": 45.0,
            },
            "vind_10m_m_s": 2.0,
            "exakt_facit_c": None,
        },
        {
            "fall_id": "S5_lovtrad_skugga",
            "beskrivning": "Under lövträdkrona (SVF=0,90, trad_mask=1, tau=0,03, sommarväder S3)",
            "referenskalla": "Lindberg & Grimmond (2011) krontransmissivitet tau=0,03",
            "params": {
                "svf": 0.90,
                "skuggmask": 1.0,
                "trad_mask": 1.0,
                "solhojd_rad": math.radians(55.0),
                "sol_direkt_w_m2": 800.0,
                "sol_diffus_w_m2": 120.0,
                "t_luft_c": 28.0,
                "relativ_fuktighet_pct": 45.0,
            },
            "vind_10m_m_s": 2.0,
            "exakt_facit_c": None,
        },
    ]

    fall_ut: list[dict[str, Any]] = []
    max_abs_fel_c = 0.0
    resultat_per_id: dict[str, dict[str, Any]] = {}

    for spec in fall_spec:
        params: dict[str, Any] = spec["params"]
        tmrt_res = berakna_tmrt(**params)
        floden_tmrt_c = float(tmrt_res.t_mrt_c)
        analytisk_c = (
            float(spec["exakt_facit_c"])
            if spec["exakt_facit_c"] is not None
            else _oberoende_6rikt_tmrt_c(**params)
        )
        abs_fel = abs(floden_tmrt_c - analytisk_c)
        max_abs_fel_c = max(max_abs_fel_c, abs_fel)

        utci_res = berakna_utci(
            t_luft_c=params["t_luft_c"],
            t_mrt_c=floden_tmrt_c,
            vind_10m_m_s=float(spec["vind_10m_m_s"]),
            relativ_fuktighet_pct=params["relativ_fuktighet_pct"],
        )
        post = {
            "fall_id": spec["fall_id"],
            "beskrivning": spec["beskrivning"],
            "referenskalla": spec["referenskalla"],
            "floden_t_mrt_c": floden_tmrt_c,
            "oberoende_6rikt_t_mrt_c": analytisk_c,
            "abs_avvikelse_t_mrt_c": abs_fel,
            "inom_analytisk_tolerans": abs_fel <= TMRT_ANALYTISK_MAX_TOL_C,
            "floden_s_str_w_m2": float(tmrt_res.s_str_w_m2),
            "floden_emissivitet_himmel": float(tmrt_res.emissivitet_himmel),
            "floden_utci_c": float(utci_res.utci_c),
            "floden_utci_klass_id": int(utci_res.klass_id),
        }
        fall_ut.append(post)
        resultat_per_id[spec["fall_id"]] = post

    # Fysikaliska ordningskontroller (S3 solbelyst > S4 skugga & S5 lövträd; S2 < T_a).
    fysik_invarianter = {
        "natt_avkylning_tmrt_under_t_luft": (
            resultat_per_id["S2_klar_natt_prata"]["floden_t_mrt_c"] < 15.0
        ),
        "gaturum_skugga_svalare_an_solbelyst_torg": (
            resultat_per_id["S4_skuggat_gaturum"]["floden_t_mrt_c"]
            < resultat_per_id["S3_solbelyst_torg_sommar"]["floden_t_mrt_c"]
            and resultat_per_id["S4_skuggat_gaturum"]["floden_utci_c"]
            < resultat_per_id["S3_solbelyst_torg_sommar"]["floden_utci_c"]
        ),
        "lovtrad_svalare_an_solbelyst_torg": (
            resultat_per_id["S5_lovtrad_skugga"]["floden_t_mrt_c"]
            < resultat_per_id["S3_solbelyst_torg_sommar"]["floden_t_mrt_c"]
            and resultat_per_id["S5_lovtrad_skugga"]["floden_utci_c"]
            < resultat_per_id["S3_solbelyst_torg_sommar"]["floden_utci_c"]
        ),
        "delta_tmrt_trad_mot_torg_c": (
            resultat_per_id["S5_lovtrad_skugga"]["floden_t_mrt_c"]
            - resultat_per_id["S3_solbelyst_torg_sommar"]["floden_t_mrt_c"]
        ),
        "delta_utci_trad_mot_torg_c": (
            resultat_per_id["S5_lovtrad_skugga"]["floden_utci_c"]
            - resultat_per_id["S3_solbelyst_torg_sommar"]["floden_utci_c"]
        ),
    }

    # S6: 2D syntetiskt kvartersraster (12x12) för helhets- och deterministisk hashkontroll.
    svf_2d = np.full((12, 12), 0.85, dtype=np.float64)
    skugga_2d = np.ones((12, 12), dtype=np.float64)
    trad_2d = np.zeros((12, 12), dtype=np.float64)
    # Byggnader = NaN i kanterna
    svf_2d[:3, :4] = np.nan
    skugga_2d[:3, :4] = np.nan
    # Skuggat gaturum
    svf_2d[3:6, :] = 0.40
    skugga_2d[3:6, :] = 0.0
    # Trädkronor på gård
    trad_2d[7:10, 6:10] = 1.0

    vs_a = berakna_varmestress(
        svf=svf_2d,
        skuggmask=skugga_2d,
        solhojd_rad=math.radians(55.0),
        sol_direkt_w_m2=800.0,
        sol_diffus_w_m2=120.0,
        t_luft_c=28.0,
        relativ_fuktighet_pct=45.0,
        vind_10m_m_s=2.0,
        trad_mask=trad_2d,
    )
    vs_b = berakna_varmestress(
        svf=svf_2d,
        skuggmask=skugga_2d,
        solhojd_rad=math.radians(55.0),
        sol_direkt_w_m2=800.0,
        sol_diffus_w_m2=120.0,
        t_luft_c=28.0,
        relativ_fuktighet_pct=45.0,
        vind_10m_m_s=2.0,
        trad_mask=trad_2d,
    )
    dict_a = varmestress_till_dict(vs_a)
    dict_b = varmestress_till_dict(vs_b)
    syntetiskt_kvarter = {
        "form": list(svf_2d.shape),
        "antal_byggnadsceller_nan": int(np.sum(np.isnan(svf_2d))),
        "nan_bevarad_exakt": bool(
            np.array_equal(np.isnan(svf_2d), np.isnan(vs_a.tmrt.t_mrt_c))
            and np.array_equal(np.isnan(svf_2d), np.isnan(vs_a.utci.utci_c))
        ),
        "deterministisk_sha256": dict_a["kontrollsummor"] == dict_b["kontrollsummor"],
        "kontrollsummor": dict_a["kontrollsummor"],
        "statistik": dict_a["statistik"],
    }

    alla_ok = (
        max_abs_fel_c <= TMRT_ANALYTISK_MAX_TOL_C
        and bool(fysik_invarianter["natt_avkylning_tmrt_under_t_luft"])
        and bool(fysik_invarianter["gaturum_skugga_svalare_an_solbelyst_torg"])
        and bool(fysik_invarianter["lovtrad_svalare_an_solbelyst_torg"])
        and syntetiskt_kvarter["nan_bevarad_exakt"]
        and syntetiskt_kvarter["deterministisk_sha256"]
    )

    return {
        "analytisk_tolerans_c": TMRT_ANALYTISK_MAX_TOL_C,
        "max_abs_fel_c": max_abs_fel_c,
        "alla_inom_tolerans": alla_ok,
        "fall": fall_ut,
        "fysik_invarianter": fysik_invarianter,
        "syntetiskt_kvarter_2d": syntetiskt_kvarter,
        "kanda_modellskillnader_mot_full_solweig": [
            "Isotrop SVF + skalär vagg_solandel (standard 0,50) i stället för riktade "
            "kardinal-SVF:er (svfN/E/S/W) och anisotrop Perez-himmel.",
            "Statiska yttemperaturtillägg (t_mark_soltillagg_c, t_vagg_soltillagg_c) "
            "utan termisk vågfördröjning under sen eftermiddag/kväll.",
            "Klarhimmelsemissivitet enligt Prata (1996) som standard; molnighet kräver "
            "explicit emissivitet_himmel samt direkt/diffus solstrålning.",
        ],
    }


def _las_geotiff_float64(fil: Path) -> tuple[NDArray[np.float64], dict[str, Any]]:
    """Läser band 1 ur en GeoTIFF som float64 där nodata konverteras till `np.nan`."""
    if not fil.is_file():
        raise FileNotFoundError(f"GeoTIFF-fil saknas: {fil}")
    with rasterio.open(fil) as ds:
        raw = ds.read(1).astype(np.float64)
        nodata = ds.nodata
        if nodata is not None:
            if math.isnan(float(nodata)):
                pass
            else:
                raw = np.where(raw == float(nodata), np.nan, raw)
        meta = {
            "fil": fil.name,
            "sha256": sha256_fil(fil),
            "form": [int(raw.shape[0]), int(raw.shape[1])],
            "crs": str(ds.crs) if ds.crs is not None else None,
            "transform": list(ds.transform)[:6],
            "nodata": _rent_tal(nodata) if nodata is not None else None,
        }
    return raw, meta


def jamfor_raster_par(
    floden_arr: NDArray[np.float64],
    ref_arr: NDArray[np.float64],
    *,
    storhet: str,
    berakna_utci_klass_overensstammelse: bool = False,
) -> dict[str, Any]:
    """Beräknar deterministiska skillnadsmått (`floden - ref`) på gemensamt ändliga pixlar."""
    if floden_arr.shape != ref_arr.shape:
        raise ValueError(
            f"Rasterformerna matchar inte för {storhet}: "
            f"Floden {floden_arr.shape} vs referens {ref_arr.shape}."
        )
    giltig = np.isfinite(floden_arr) & np.isfinite(ref_arr)
    antal_gemensamma = int(np.count_nonzero(giltig))
    if antal_gemensamma == 0:
        raise ValueError(f"Inga gemensamt ändliga celler att jämföra för {storhet}.")

    f_vals = floden_arr[giltig]
    r_vals = ref_arr[giltig]
    diff = f_vals - r_vals
    abs_diff = np.abs(diff)

    pearson_r: float | None
    if antal_gemensamma >= 2 and float(np.std(f_vals)) > 0.0 and float(np.std(r_vals)) > 0.0:
        pearson_r = float(np.corrcoef(f_vals, r_vals)[0, 1])
    else:
        pearson_r = None

    ut: dict[str, Any] = {
        "storhet": storhet,
        "form": [int(floden_arr.shape[0]), int(floden_arr.shape[1])],
        "antal_celler_totalt": int(floden_arr.size),
        "antal_gemensamma_celler": antal_gemensamma,
        "antal_bara_floden_celler": int(
            np.count_nonzero(np.isfinite(floden_arr) & ~np.isfinite(ref_arr))
        ),
        "antal_bara_ref_celler": int(
            np.count_nonzero(~np.isfinite(floden_arr) & np.isfinite(ref_arr))
        ),
        "floden_medel_c": float(np.mean(f_vals)),
        "ref_medel_c": float(np.mean(r_vals)),
        "bias_c": float(np.mean(diff)),
        "mae_c": float(np.mean(abs_diff)),
        "rmse_c": float(np.sqrt(np.mean(diff**2))),
        "median_abs_fel_c": float(np.median(abs_diff)),
        "p95_abs_fel_c": float(np.percentile(abs_diff, 95)),
        "max_abs_fel_c": float(np.max(abs_diff)),
        "pearson_r": _rent_tal(pearson_r),
    }

    if berakna_utci_klass_overensstammelse:
        k_floden = klassificera_utci(f_vals)
        k_ref = klassificera_utci(r_vals)
        antal_samma = int(np.count_nonzero(k_floden == k_ref))
        ut["utci_klass_samma_antal"] = antal_samma
        ut["utci_klass_samma_andel"] = float(antal_samma / antal_gemensamma)

    return ut


def _kontrollera_georeferens(
    meta_a: Mapping[str, Any], meta_b: Mapping[str, Any], etikett: str
) -> list[str]:
    """Kontrollerar CRS och affin transform; returnerar eventuella varningar (tystar aldrig)."""
    varningar: list[str] = []
    if meta_a.get("crs") != meta_b.get("crs"):
        varningar.append(
            f"{etikett}: CRS skiljer sig ({meta_a.get('crs')!r} vs {meta_b.get('crs')!r})."
        )
    ta = meta_a.get("transform")
    tb = meta_b.get("transform")
    if (
        isinstance(ta, Sequence)
        and isinstance(tb, Sequence)
        and len(ta) == 6
        and len(tb) == 6
        and any(
            not math.isclose(float(x), float(y), rel_tol=0.0, abs_tol=1e-6)
            for x, y in zip(ta, tb, strict=True)
        )
    ):
        varningar.append(
            f"{etikett}: GeoTransform skiljer sig mellan Floden- och referensraster."
        )
    return varningar


def kor_utci_solweig_validering(
    *,
    omrade: str = "referens",
    ref_tmrt_tif: Path | None = None,
    ref_utci_tif: Path | None = None,
    floden_tmrt_tif: Path | None = None,
    floden_utci_tif: Path | None = None,
    svf_tif: Path | None = None,
    skuggmask_tif: Path | None = None,
    trad_mask_tif: Path | None = None,
    t_luft_c: float = 28.0,
    relativ_fuktighet_pct: float = 45.0,
    vind_10m_m_s: float = 2.0,
    solhojd_deg: float = 55.0,
    sol_direkt_w_m2: float = 800.0,
    sol_diffus_w_m2: float = 120.0,
) -> dict[str, Any]:
    """Kör komplett K37-validering för UTCI och T_mrt med valfri extern SOLWEIG-jämförelse."""
    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        t_u0 = time.perf_counter()
        brode_ut = validera_brode_utci_punkter()
        t_u1 = time.perf_counter()

        t_m0 = time.perf_counter()
        tmrt_ut = validera_tmrt_solweig_referensfall()
        t_m1 = time.perf_counter()

        har_extern_ref = ref_tmrt_tif is not None or ref_utci_tif is not None
        extern_tmrt_jamf: dict[str, Any] | None = None
        extern_utci_jamf: dict[str, Any] | None = None
        extern_varningar: list[str] = []
        extern_kalla: str | None = None

        t_e0 = time.perf_counter()
        if har_extern_ref:
            floden_vs_tmrt: NDArray[np.float64] | None = None
            floden_vs_utci: NDArray[np.float64] | None = None
            floden_geo_meta: dict[str, Any] | None = None

            behover_berakning = (
                (ref_tmrt_tif is not None and floden_tmrt_tif is None)
                or (ref_utci_tif is not None and floden_utci_tif is None)
            )
            if behover_berakning:
                if svf_tif is None or skuggmask_tif is None:
                    raise ValueError(
                        "För extern rasterjämförelse med --ref-tmrt-tif / --ref-utci-tif krävs "
                        "antingen matchande --floden-tmrt-tif / --floden-utci-tif eller både "
                        "--svf-tif och --skuggmask-tif för att köra Floden på samma rutnät."
                    )
                svf_arr, svf_meta = _las_geotiff_float64(svf_tif)
                skugga_arr, _ = _las_geotiff_float64(skuggmask_tif)
                trad_arr = (
                    _las_geotiff_float64(trad_mask_tif)[0]
                    if trad_mask_tif is not None
                    else None
                )
                vs_extern = berakna_varmestress(
                    svf=svf_arr,
                    skuggmask=skugga_arr,
                    solhojd_rad=math.radians(solhojd_deg),
                    sol_direkt_w_m2=sol_direkt_w_m2,
                    sol_diffus_w_m2=sol_diffus_w_m2,
                    t_luft_c=t_luft_c,
                    relativ_fuktighet_pct=relativ_fuktighet_pct,
                    vind_10m_m_s=vind_10m_m_s,
                    trad_mask=trad_arr,
                )
                floden_vs_tmrt = vs_extern.tmrt.t_mrt_c
                floden_vs_utci = vs_extern.utci.utci_c
                floden_geo_meta = svf_meta
                extern_kalla = "beraknad_fran_svf_skuggmask"
            else:
                extern_kalla = "floden_geotiff"

            if ref_tmrt_tif is not None:
                ref_t_arr, ref_t_meta = _las_geotiff_float64(ref_tmrt_tif)
                if floden_tmrt_tif is not None:
                    floden_t_arr, floden_t_meta = _las_geotiff_float64(floden_tmrt_tif)
                else:
                    assert floden_vs_tmrt is not None and floden_geo_meta is not None
                    floden_t_arr = floden_vs_tmrt
                    floden_t_meta = floden_geo_meta
                extern_varningar.extend(
                    _kontrollera_georeferens(floden_t_meta, ref_t_meta, "T_mrt")
                )
                extern_tmrt_jamf = jamfor_raster_par(
                    floden_t_arr, ref_t_arr, storhet="t_mrt_c"
                )
                extern_tmrt_jamf["floden_fil"] = floden_t_meta
                extern_tmrt_jamf["ref_fil"] = ref_t_meta

            if ref_utci_tif is not None:
                ref_u_arr, ref_u_meta = _las_geotiff_float64(ref_utci_tif)
                if floden_utci_tif is not None:
                    floden_u_arr, floden_u_meta = _las_geotiff_float64(floden_utci_tif)
                else:
                    assert floden_vs_utci is not None and floden_geo_meta is not None
                    floden_u_arr = floden_vs_utci
                    floden_u_meta = floden_geo_meta
                extern_varningar.extend(
                    _kontrollera_georeferens(floden_u_meta, ref_u_meta, "UTCI")
                )
                extern_utci_jamf = jamfor_raster_par(
                    floden_u_arr,
                    ref_u_arr,
                    storhet="utci_c",
                    berakna_utci_klass_overensstammelse=True,
                )
                extern_utci_jamf["floden_fil"] = floden_u_meta
                extern_utci_jamf["ref_fil"] = ref_u_meta
        t_e1 = time.perf_counter()

        _, topp_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    topp_mb = round(topp_bytes / (1024.0 * 1024.0), 3)
    tot_tid_s = time.perf_counter() - t0
    jamford_mot_solweig = extern_tmrt_jamf is not None or extern_utci_jamf is not None

    extern_sektion: dict[str, Any] = {
        "jamford_mot_solweig": jamford_mot_solweig,
        "floden_kalla": extern_kalla,
        "tmrt": extern_tmrt_jamf,
        "utci": extern_utci_jamf,
        "varningar": extern_varningar,
        "skal": (
            "Extern SOLWEIG/UMEP-rasterjämförelse genomförd."
            if jamford_mot_solweig
            else (
                "Inget lokalt SOLWEIG/UMEP-referensraster angivet "
                "(--ref-tmrt-tif / --ref-utci-tif)."
            )
        ),
    }

    fall_lista: list[dict[str, Any]] = [
        {
            "id": "utci_brode_2012_referenspunkter",
            "status": "ok",
            "tid_s": {"median": round(t_u1 - t_u0, 6)},
            "minne": {"tracemalloc_topp_mb": topp_mb},
            "avvikelse": {
                "varde": brode_ut["max_abs_fel_c"],
                "enhet": "°C",
                "godkand": brode_ut["alla_inom_tolerans"],
            },
            "detaljer": {
                "metodstatus": METODSTATUS_MIKROKLIMAT,
                "jamford_mot_solweig": False,
                "brode_utci": brode_ut,
            },
        },
        {
            "id": "tmrt_6riktning_solweig_referensfall",
            "status": "ok",
            "tid_s": {"median": round(t_m1 - t_m0, 6)},
            "minne": {"tracemalloc_topp_mb": topp_mb},
            "avvikelse": {
                "varde": tmrt_ut["max_abs_fel_c"],
                "enhet": "°C",
                "godkand": tmrt_ut["alla_inom_tolerans"],
            },
            "detaljer": {
                "metodstatus": METODSTATUS_MIKROKLIMAT,
                "jamford_mot_solweig": False,
                "tmrt_referensfall": tmrt_ut,
            },
        },
    ]

    if jamford_mot_solweig:
        prim_mae = (
            extern_tmrt_jamf["mae_c"]
            if extern_tmrt_jamf is not None
            else (extern_utci_jamf["mae_c"] if extern_utci_jamf is not None else 0.0)
        )
        fall_lista.append(
            {
                "id": f"solweig_extern_raster_{omrade}",
                "status": "ok",
                "tid_s": {"median": round(t_e1 - t_e0, 6)},
                "minne": {"tracemalloc_topp_mb": topp_mb},
                "avvikelse": {
                    "varde": prim_mae,
                    "enhet": "°C MAE",
                    "godkand": None,
                },
                "detaljer": {
                    "metodstatus": METODSTATUS_MIKROKLIMAT,
                    "jamford_mot_solweig": True,
                    "extern_solweig": extern_sektion,
                },
            }
        )
    else:
        fall_lista.append(
            {
                "id": f"solweig_extern_raster_{omrade}",
                "status": "hoppas_over",
                "skal": extern_sektion["skal"],
                "detaljer": {
                    "metodstatus": METODSTATUS_MIKROKLIMAT,
                    "jamford_mot_solweig": False,
                    "extern_solweig": extern_sektion,
                },
            }
        )

    return skapa_dokument(
        kalla="server",
        kodversion=hamta_kodversion(),
        maskin=_sanitera_maskininfo(maskininfo()),
        installning={
            "verktyg": "validera_utci_solweig",
            "omrade": omrade,
            "metodstatus": METODSTATUS_MIKROKLIMAT,
            "jamford_mot_solweig": jamford_mot_solweig,
            "tot_tid_s": round(tot_tid_s, 6),
        },
        delar={
            "mikroklimat": {
                "status": "kord",
                "fall": fall_lista,
            }
        },
        anmarkning=(
            "Deterministisk validering av Flodens UTCI (Bröde 2012 / UTCI_a002) och "
            "6-riktnings T_mrt (ISO 7726 / Lindberg/SOLWEIG). Skiljer strikt mellan "
            "Flodens uppmätta utdata, publicerade referensvärden och valfri extern "
            "SOLWEIG/UMEP-rasterjämförelse. Metodstatus förblir skiss."
        ),
    )


def formatera_utci_solweig_rapport_md(dok: Mapping[str, Any]) -> str:
    """Formaterar K37-dokumentet som saklig Markdown med A12-huvud (inga procentbetyg)."""
    inst = dok["installning"]
    fall_lista = dok["delar"]["mikroklimat"]["fall"]
    brode = fall_lista[0]["detaljer"]["brode_utci"]
    tmrt = fall_lista[1]["detaljer"]["tmrt_referensfall"]
    ext = fall_lista[2]["detaljer"]["extern_solweig"]

    rader = [
        f"# Valideringsunderlag: UTCI och 6-riktnings $T_{{\\text{{mrt}}}}$ — `{inst['omrade']}`",
        "",
        f"- **Författare:** AI-agent (`validera_utci_solweig`, kodversion `{dok['kodversion']}`)",
        "- **Granskare:** Ej granskat ännu — ska granskas av oberoende modell av annan "
        "leverantör (utan tillgång till författarens körlogg/arbetsmapp)",
        "- **Stickprov (människa):** Ej utfört ännu (Joel)",
        "",
        f"- **Format:** `{dok['format']}`",
        f"- **Skapad (UTC):** `{dok['skapad_utc']}`",
        f"- **Metodstatus:** `{inst['metodstatus']}` (oförändrad)",
        f"- **Jämförd mot externt SOLWEIG/UMEP-raster (`jamford_mot_solweig`):** "
        f"`{str(inst['jamford_mot_solweig']).lower()}`",
        "",
        "## 1. UTCI mot publicerade Bröde (2012) / `UTCI_a002.f90`-referenspunkter",
        "",
        f"- **Antal referenspunkter:** `{brode['antal_punkter']}` "
        f"(klassöverensstämmelse `{brode['antal_klass_match']}/{brode['antal_punkter']}`)",
        f"- **Uppmätt avvikelse mot `UTCI_a002.f90`:** max `{brode['max_abs_fel_c']:.3e} °C`, "
        f"MAE `{brode['mae_c']:.3e} °C`, RMSE `{brode['rmse_c']:.3e} °C`, "
        f"bias `{brode['bias_c']:+.3e} °C` (tolerans `≤ {brode['polynom_tolerans_c']:.1e} °C`)",
        "",
        "| Punkt | $T_a$ (°C) | $T_{\\text{mrt}}$ (°C) | $v_{10}$ (m/s) | RH (%) | "
        "Floden (°C) | Ref `UTCI_a002` (°C) | Avvikelse (°C) | Klass |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for p in brode["punkter"]:
        inp = p["indata"]
        rader.append(
            f"| `{p['punkt_id']}` | {inp['t_luft_c']:.1f} | {inp['t_mrt_c']:.1f} | "
            f"{inp['vind_10m_m_s']:.1f} | {inp['relativ_fuktighet_pct']:.0f} | "
            f"{p['floden_utci_c']:.6f} | {p['ref_utci_a002_c']:.6f} | "
            f"{p['avvikelse_c']:+.2e} | `{p['floden_klass_id']}` |"
        )

    rader.extend(
        [
            "",
            "## 2. 6-riktnings $T_{\\text{mrt}}$ mot ISO 7726 / Lindberg-referensfall",
            "",
            f"- **Max absolut avvikelse mot oberoende förstaprinicip-formel:** "
            f"`{tmrt['max_abs_fel_c']:.3e} °C` "
            f"(tolerans `≤ {tmrt['analytisk_tolerans_c']:.1e} °C`)",
            f"- **Syntetiskt 2D-kvarter (`12×12`):** `NaN` bevarad exakt = "
            f"`{tmrt['syntetiskt_kvarter_2d']['nan_bevarad_exakt']}`, "
            f"deterministisk SHA-256 = `{tmrt['syntetiskt_kvarter_2d']['deterministisk_sha256']}`",
            "",
            "| Fall | Floden $T_{\\text{mrt}}$ (°C) | Oberoende 6-rikt (°C) | "
            "Avvikelse (°C) | Floden UTCI (°C) | Stressklass |",
            "| --- | ---: | ---: | ---: | ---: | :---: |",
        ]
    )
    for f in tmrt["fall"]:
        rader.append(
            f"| `{f['fall_id']}` | {f['floden_t_mrt_c']:.4f} | "
            f"{f['oberoende_6rikt_t_mrt_c']:.4f} | {f['abs_avvikelse_t_mrt_c']:.2e} | "
            f"{f['floden_utci_c']:.3f} | `{f['floden_utci_klass_id']}` |"
        )

    rader.extend(
        [
            "",
            "## 3. Extern rasterjämförelse mot SOLWEIG / UMEP",
            "",
            f"- **Status:** `jamford_mot_solweig = {str(ext['jamford_mot_solweig']).lower()}` — "
            f"{ext['skal']}",
        ]
    )
    if ext["tmrt"] is not None:
        t = ext["tmrt"]
        rader.append(
            f"- **$T_{{\\text{{mrt}}}}$ (`{t['antal_gemensamma_celler']}` celler):** "
            f"MAE `{t['mae_c']:.4f} °C`, RMSE `{t['rmse_c']:.4f} °C`, "
            f"bias `{t['bias_c']:+.4f} °C`, p95 `{t['p95_abs_fel_c']:.4f} °C`, "
            f"max `{t['max_abs_fel_c']:.4f} °C`"
        )
    if ext["utci"] is not None:
        u = ext["utci"]
        rader.append(
            f"- **UTCI (`{u['antal_gemensamma_celler']}` celler):** "
            f"MAE `{u['mae_c']:.4f} °C`, RMSE `{u['rmse_c']:.4f} °C`, "
            f"bias `{u['bias_c']:+.4f} °C`, p95 `{u['p95_abs_fel_c']:.4f} °C`, "
            f"samma stressklass `{u['utci_klass_samma_antal']}/{u['antal_gemensamma_celler']}`"
        )
    if ext["varningar"]:
        for v in ext["varningar"]:
            rader.append(f"- **Varning:** {v}")

    rader.extend(
        [
            "",
            "## 4. Kända modellskillnader mot fullständig 3D-SOLWEIG",
            "",
        ]
    )
    for punkt in tmrt["kanda_modellskillnader_mot_full_solweig"]:
        rader.append(f"- {punkt}")
    rader.append("")
    return "\n".join(rader)


def bygg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="validera_utci_solweig",
        description=(
            "Validerar Flodens UTCI och 6-riktnings T_mrt mot publicerade Bröde (2012)-punkter, "
            "ISO 7726 / Lindberg-referensfall och valfria externa SOLWEIG/UMEP GeoTIFF-raster."
        ),
    )
    ap.add_argument("--omrade", type=str, default="referens", help="Etikett för körningen.")
    ap.add_argument(
        "--ref-tmrt-tif",
        type=Path,
        default=None,
        help="Valfritt externt SOLWEIG/UMEP GeoTIFF-raster för T_mrt [°C].",
    )
    ap.add_argument(
        "--ref-utci-tif",
        type=Path,
        default=None,
        help="Valfritt externt SOLWEIG/UMEP GeoTIFF-raster för UTCI [°C].",
    )
    ap.add_argument(
        "--floden-tmrt-tif",
        type=Path,
        default=None,
        help="Valfritt Floden GeoTIFF-raster för T_mrt [°C] att jämföra mot --ref-tmrt-tif.",
    )
    ap.add_argument(
        "--floden-utci-tif",
        type=Path,
        default=None,
        help="Valfritt Floden GeoTIFF-raster för UTCI [°C] att jämföra mot --ref-utci-tif.",
    )
    ap.add_argument(
        "--svf-tif",
        type=Path,
        default=None,
        help="Valfritt SVF-raster [0..1] för att köra Floden direkt mot --ref-*-tif.",
    )
    ap.add_argument(
        "--skuggmask-tif",
        type=Path,
        default=None,
        help="Valfritt solbelysningsraster [0..1] tillsammans med --svf-tif.",
    )
    ap.add_argument(
        "--trad-mask-tif",
        type=Path,
        default=None,
        help="Valfritt trädkroneraster [0..1] tillsammans med --svf-tif.",
    )
    ap.add_argument("--t-luft-c", type=float, default=28.0, help="Lufttemperatur [°C].")
    ap.add_argument("--rh-pct", type=float, default=45.0, help="Relativ luftfuktighet [%].")
    ap.add_argument("--vind-10m-m-s", type=float, default=2.0, help="Vindhastighet på 10 m [m/s].")
    ap.add_argument("--solhojd-deg", type=float, default=55.0, help="Solhöjd [grader].")
    ap.add_argument(
        "--sol-direkt-w-m2", type=float, default=800.0, help="Direkt normal solstrålning [W/m²]."
    )
    ap.add_argument(
        "--sol-diffus-w-m2", type=float, default=120.0, help="Diffus horisontell strålning [W/m²]."
    )
    ap.add_argument("--ut-json", type=Path, default=None, help="Skriv K37 JSON till fil.")
    ap.add_argument("--ut-md", type=Path, default=None, help="Skriv Markdown-rapport till fil.")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = bygg_parser()
    args = ap.parse_args(argv)
    try:
        dok = kor_utci_solweig_validering(
            omrade=str(args.omrade),
            ref_tmrt_tif=args.ref_tmrt_tif,
            ref_utci_tif=args.ref_utci_tif,
            floden_tmrt_tif=args.floden_tmrt_tif,
            floden_utci_tif=args.floden_utci_tif,
            svf_tif=args.svf_tif,
            skuggmask_tif=args.skuggmask_tif,
            trad_mask_tif=args.trad_mask_tif,
            t_luft_c=float(args.t_luft_c),
            relativ_fuktighet_pct=float(args.rh_pct),
            vind_10m_m_s=float(args.vind_10m_m_s),
            solhojd_deg=float(args.solhojd_deg),
            sol_direkt_w_m2=float(args.sol_direkt_w_m2),
            sol_diffus_w_m2=float(args.sol_diffus_w_m2),
        )
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"Fel: {exc}", file=sys.stderr)
        return 2

    md = formatera_utci_solweig_rapport_md(dok)
    if args.ut_json is not None:
        args.ut_json.parent.mkdir(parents=True, exist_ok=True)
        args.ut_json.write_text(
            json.dumps(dok, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    if args.ut_md is not None:
        args.ut_md.parent.mkdir(parents=True, exist_ok=True)
        args.ut_md.write_text(md, encoding="utf-8")

    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
