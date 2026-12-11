# ruff: noqa: E501
"""Enhetstester för Etapp 4: A1 lika-mot-lika skyfall, A5 Radiance-validering, A12 & A13."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from tools.jamfor_smhi_skyfall import (
    A13_SKYFALL_GRANSER,
    bygg_profil_kalltermer,
    bygg_profil_konfig,
    djupklass,
    formatera_rapport_md,
    kor_2d_skyfall_for_jamforelse,
    kor_jamforelse,
    utvardera_riktning_fore_efter,
    utvardera_skyfall_a13,
)
from tools.jamfor_smhi_skyfall import (
    main as skyfall_main,
)
from tools.validera_radiance import (
    A13_DAGSLJUS_GRANSER,
    VSC_OSKYMD_PCT,
    _sammanfoga_ring_med_hal,
    _sanitera_radiance_info,
    berakna_felmatt,
    exportera_k1_till_radiance,
    formatera_radiance_rapport_md,
    kor_radiance_validering,
    tolka_rtrace_sol_utdata,
    tolka_rtrace_svf_utdata,
    tolka_rtrace_vsc_utdata,
    utvardera_dagsljus_a13,
    validera_rad_fil,
)
from tools.validera_radiance import (
    main as radiance_main,
)

from benchmark.format import kontrollera
from dagsljus.matt import N_HORISONTELL_OSKYMD
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from testsvit.k1_io import GeoTransformInfo, skriv_geotiff
from vatten.rimlighet import RimlighetsFel, kontrollera_skyfall_rimlighet

REPO = Path(__file__).resolve().parents[2]
CHECKPOINTS_FIL = REPO / "data" / "referens" / "goteborg_checkpoints.json"
VALIDERING_MD = REPO / "docs" / "VALIDERING.md"


def _skapa_syntetisk_k1_v2_ruta(
    mapp: Path,
    *,
    hojd: int = 40,
    bredd: int = 40,
    cell_m: float = 2.0,
    x_min: float = -210000.0,
    y_max: float = 6414000.0,
    med_brant_kant: bool = True,
) -> Path:
    """Skapar en komplett syntetisk K1 v2-ruta (terrang, mark, markslag, byggnader med gårdshål)."""
    mapp.mkdir(parents=True, exist_ok=True)
    yy, xx = np.mgrid[0:hojd, 0:bredd]
    # Svag lutning + sänka + valfri 2 m brant kant för att provocera gamla hastighetsspikar.
    terrang = (12.0 - 0.02 * yy - 0.01 * xx).astype(np.float32)
    if med_brant_kant:
        terrang[20:, :] -= 2.0
    # Liten sänka i nedre delen så vatten samlas mätbart
    cy, cx = 28, 20
    dist2 = (yy - cy) ** 2 + (xx - cx) ** 2
    terrang[dist2 <= 25] -= 0.45

    markslag = np.full((hojd, bredd), 1, dtype=np.uint8)  # hårdgjort
    markslag[:, :12] = 4  # gräs (genomsläpplig mark för Green–Ampt)
    markslag[34:, 34:] = 8  # vattenyta

    # Två byggnader: en enkel rektangel och ett ringhus med innergårdshål.
    b1_poly = (
        (x_min + 26.0, y_max - 22.0),
        (x_min + 38.0, y_max - 22.0),
        (x_min + 38.0, y_max - 10.0),
        (x_min + 26.0, y_max - 10.0),
    )
    # Ringhus med innergårdshål (ytterring moturs, hål medurs).
    b2_yttre = (
        (x_min + 46.0, y_max - 36.0),
        (x_min + 70.0, y_max - 36.0),
        (x_min + 70.0, y_max - 12.0),
        (x_min + 46.0, y_max - 12.0),
    )
    b2_hal = (
        (x_min + 52.0, y_max - 30.0),
        (x_min + 52.0, y_max - 18.0),
        (x_min + 64.0, y_max - 18.0),
        (x_min + 64.0, y_max - 30.0),
    )
    byggnader = [
        ByggnadsPost(
            byggnad_id="b_enkel_01",
            polygon=b1_poly,
            takhojd_rh2000=24.0,
            markhojd_rh2000=11.5,
            hojd_m=12.5,
            kalla="syntet",
            hojdkalla="kalla_tak",
        ),
        ByggnadsPost(
            byggnad_id="b_ringhus_02",
            polygon=b2_yttre,
            hal=(b2_hal,),
            takhojd_rh2000=27.0,
            markhojd_rh2000=11.0,
            hojd_m=16.0,
            kalla="syntet",
            hojdkalla="kalla_tak",
        ),
    ]
    skriv_byggnader_gpkg(
        mapp / "byggnader.gpkg",
        byggnader,
        (x_min, y_max - hojd * cell_m, x_min + bredd * cell_m, y_max),
    )

    # Bränn in byggnader i mark.tif och markslag.tif
    mark = terrang.copy()
    for r in range(hojd):
        py = y_max - (r + 0.5) * cell_m
        for c in range(bredd):
            px = x_min + (c + 0.5) * cell_m
            in_b1 = (x_min + 26.0 <= px <= x_min + 38.0) and (y_max - 22.0 <= py <= y_max - 10.0)
            in_b2_out = (x_min + 46.0 <= px <= x_min + 70.0) and (y_max - 36.0 <= py <= y_max - 12.0)
            in_b2_hole = (x_min + 52.0 <= px <= x_min + 64.0) and (y_max - 30.0 <= py <= y_max - 18.0)
            if in_b1:
                mark[r, c] = 24.0
                markslag[r, c] = 9
            elif in_b2_out and not in_b2_hole:
                mark[r, c] = 27.0
                markslag[r, c] = 9

    skriv_geotiff(mapp / "terrang.tif", terrang, x_min=x_min, y_max=y_max, pixelstorlek=cell_m, epsg=3011)
    skriv_geotiff(mapp / "mark.tif", mark, x_min=x_min, y_max=y_max, pixelstorlek=cell_m, epsg=3011)
    skriv_geotiff(mapp / "markslag.tif", markslag, x_min=x_min, y_max=y_max, pixelstorlek=cell_m, epsg=3011)
    skriv_geotiff(
        mapp / "osakerhet.tif",
        np.full((hojd, bredd), 0.1, dtype=np.float32),
        x_min=x_min,
        y_max=y_max,
        pixelstorlek=cell_m,
        epsg=3011,
    )
    return mapp


def _skriv_raster(
    sokvag: Path,
    data: np.ndarray[Any, Any],
    *,
    x0: float = -210000.0,
    y1: float = 6414000.0,
    cell_m: float = 10.0,
) -> Path:
    with rasterio.open(
        sokvag,
        "w",
        driver="GTiff",
        height=data.shape[0],
        width=data.shape[1],
        count=1,
        dtype=data.dtype,
        crs="EPSG:3011",
        transform=from_origin(x0, y1, cell_m, cell_m),
    ) as dst:
        dst.write(data, 1)
    return sokvag


# --------------------------------------------------------------------------- A5: Radiance .rad & rtrace


def test_rad_export_giltig_geometri_lokal_forskjutning_och_gardshal(tmp_path: Path) -> None:
    """Verifierar att K1 v2 -> .rad ger giltiga polygoner, float32-säker förskjutning och korrekt hålarea."""
    ruta = _skapa_syntetisk_k1_v2_ruta(tmp_path / "k1_ruta")
    ut = tmp_path / "rad_ut"
    exp = exportera_k1_till_radiance(ruta, ut_mapp=ut, mark_steg_m=4.0, reflektans=0.0)

    assert Path(exp["scen_rad"]).is_file()
    assert Path(exp["sky_filer"]["sky_vsc_rad"]).is_file()
    assert Path(exp["sky_filer"]["cie_overcast_cal"]).is_file()
    assert Path(exp["sky_filer"]["sky_vsc_gensky_rad"]).is_file()
    assert Path(exp["sky_filer"]["sky_svf_rad"]).is_file()

    val = validera_rad_fil(Path(exp["scen_rad"]))
    assert val["giltig"] is True
    assert val["float32_saker_forskjutning"] is True
    assert exp["antal_byggnader"] == 2
    assert exp["antal_byggnader_med_hal"] == 1
    assert exp["antal_markpolygoner"] > 0
    assert exp["antal_vaggpolygoner"] == 4 + 8  # rektangel (4) + ringhus ytter (4) + hål (4)
    assert exp["antal_takpolygoner"] == 2
    assert val["antal_polygoner"] == (
        exp["antal_markpolygoner"] + exp["antal_vaggpolygoner"] + exp["antal_takpolygoner"]
    )
    bbox = val["lokal_bbox_m"]
    assert bbox["x_min"] >= -1.0 and bbox["x_max"] <= 81.0
    assert bbox["y_min"] >= -1.0 and bbox["y_max"] <= 81.0

    # Kontrollera att bryggsnittet för ringhuset bevarar exakt area: 24*24 - 12*12 = 432 m².
    yttre = ((0.0, 0.0), (24.0, 0.0), (24.0, 24.0), (0.0, 24.0))
    hal = (((6.0, 6.0), (6.0, 18.0), (18.0, 18.0), (18.0, 6.0)),)
    sammanslagen = _sammanfoga_ring_med_hal(yttre, hal)
    area = 0.5 * sum(
        sammanslagen[i][0] * sammanslagen[(i + 1) % len(sammanslagen)][1]
        - sammanslagen[(i + 1) % len(sammanslagen)][0] * sammanslagen[i][1]
        for i in range(len(sammanslagen))
    )
    assert area == pytest.approx(432.0, abs=1e-9)


def test_tolka_rtrace_vsc_och_soltimmar_analytiskt() -> None:
    """Verifierar exakt VSC-tolkning (oskymd CIE = 39,62 %) och solstrållängder (`rtrace -oL`)."""
    # Oskymd vertikal fasad under CIE overcast sky med Lz=1: E_v = (2/3)(pi/4 + 2/3)
    e_v_oskymd = (2.0 / 3.0) * (math.pi / 4.0 + 2.0 / 3.0)
    vsc_text = f"{e_v_oskymd:.8f} {e_v_oskymd:.8f} {e_v_oskymd:.8f}\n0.0 0.0 0.0\n"
    vsc = tolka_rtrace_vsc_utdata(vsc_text, e_h0=N_HORISONTELL_OSKYMD)
    assert vsc.shape == (2,)
    assert vsc[0] == pytest.approx(VSC_OSKYMD_PCT, abs=1e-5)
    assert vsc[1] == pytest.approx(0.0, abs=1e-9)

    # 2 punkter × 4 solsteg à 0,25 h: punkt 0 ser 3 steg (0,75 h), punkt 1 ser 1 steg (0,25 h).
    sol_text = "\n".join(
        [
            "1.000000e+10",
            "1.000000e+10",
            "14.25",
            "1.000000e+10",
            "8.50",
            "12.00",
            "1.000000e+10",
            "3.10",
        ]
    )
    sol_h = tolka_rtrace_sol_utdata(sol_text, n_punkter=2, n_steg_upp=4, steg_h=0.25)
    assert sol_h.tolist() == pytest.approx([0.75, 0.25], abs=1e-9)

    # Homogen himmel (L=1 => E_h0 = pi): oskymd = 1.0, helt skymd = 0.0
    svf_text = f"{math.pi:.10f} {math.pi:.10f} {math.pi:.10f}\n0.0 0.0 0.0\n"
    svf = tolka_rtrace_svf_utdata(svf_text)
    assert svf.tolist() == pytest.approx([1.0, 0.0], abs=1e-9)

    # A12-sanering: inga lokala arbetsmappssökvägar läcker ut i K37 JSON
    san = _sanitera_radiance_info(
        {
            "tillganglig": True,
            "lage": "lokal",
            "oconv": "/Users/exempel/.local/opt/radiance/bin/oconv",
            "rtrace": "/Users/exempel/.local/opt/radiance/bin/rtrace",
            "gensky": "/Users/exempel/.local/opt/radiance/bin/gensky",
            "raypath": "/Users/exempel/.local/opt/radiance/lib",
        }
    )
    assert san["oconv"] == "oconv"
    assert san["rtrace"] == "rtrace"
    assert san["gensky"] == "gensky"
    assert "raypath" not in san


def test_dagsljus_a13_pass_och_fail_granser() -> None:
    """Prövar varje enskild godkännandegräns för dagsljus (2026-12-04, ersätter A13 2026-11-29)."""
    rng = np.random.default_rng(42)
    n = 240
    ref_vsc = rng.uniform(5.0, 39.0, size=n)
    floden_vsc_ok = ref_vsc + np.clip(rng.normal(0.1, 0.5, size=n), -2.5, 2.5)
    sol_ref = {"2026-03-20": rng.uniform(2.0, 10.0, size=200), "2026-06-21": rng.uniform(4.0, 16.0, size=200)}
    sol_ok = {
        d: v + rng.uniform(-0.12, 0.12, size=v.size) for d, v in sol_ref.items()
    }

    res_ok = utvardera_dagsljus_a13(
        vsc_floden=floden_vsc_ok,
        vsc_radiance=ref_vsc,
        sol_floden_per_datum=sol_ok,
        sol_radiance_per_datum=sol_ref,
    )
    assert res_ok["komplett_a13_uppfylld"] is True
    assert all(k["uppfylld"] is True for k in res_ok["krav"].values())

    # För få VSC-punkter (< 200) => FAIL
    res_fa = utvardera_dagsljus_a13(
        vsc_floden=floden_vsc_ok[:150],
        vsc_radiance=ref_vsc[:150],
        sol_floden_per_datum=sol_ok,
        sol_radiance_per_datum=sol_ref,
    )
    assert res_fa["krav"]["vsc_antal_punkter"]["uppfylld"] is False
    assert res_fa["komplett_a13_uppfylld"] is False

    # För stort VSC MAE (> 1,0 procentenheter, även under gamla 1,5) => FAIL
    res_mae = utvardera_dagsljus_a13(
        vsc_floden=ref_vsc + 1.2,
        vsc_radiance=ref_vsc,
        sol_floden_per_datum=sol_ok,
        sol_radiance_per_datum=sol_ref,
    )
    assert res_mae["krav"]["vsc_mae_procentenheter"]["uppfylld"] is False
    assert res_mae["komplett_a13_uppfylld"] is False

    # Största VSC-fel > 3,0 procentenheter (trots litet MAE) => FAIL
    vsc_spik = ref_vsc.copy()
    vsc_spik[0] += 3.5
    res_max = utvardera_dagsljus_a13(
        vsc_floden=vsc_spik,
        vsc_radiance=ref_vsc,
        sol_floden_per_datum=sol_ok,
        sol_radiance_per_datum=sol_ref,
    )
    assert res_max["krav"]["vsc_mae_procentenheter"]["uppfylld"] is True
    assert res_max["krav"]["vsc_max_fel_procentenheter"]["uppfylld"] is False
    assert res_max["komplett_a13_uppfylld"] is False

    # För stort soltimmarsfel (MAE > 0,25 h) => FAIL
    sol_dalig = {d: v + 0.30 for d, v in sol_ref.items()}
    res_sol = utvardera_dagsljus_a13(
        vsc_floden=floden_vsc_ok,
        vsc_radiance=ref_vsc,
        sol_floden_per_datum=sol_dalig,
        sol_radiance_per_datum=sol_ref,
    )
    assert res_sol["krav"]["sol_samlat_mae_h"]["uppfylld"] is False
    assert res_sol["komplett_a13_uppfylld"] is False

    # Utan Radiance => komplett_a13_uppfylld är None (aldrig påhittat godkännande)
    res_tom = utvardera_dagsljus_a13(
        vsc_floden=floden_vsc_ok,
        vsc_radiance=None,
        sol_floden_per_datum=sol_ok,
        sol_radiance_per_datum=None,
    )
    assert res_tom["komplett_a13_uppfylld"] is None


def test_kor_radiance_validering_utan_och_med_extern_rtrace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kör hela kedjan på syntetisk K1 v2-ruta: ärligt false utan rtrace och K37+A13 med extern rtrace."""
    ruta = _skapa_syntetisk_k1_v2_ruta(tmp_path / "k1")
    monkeypatch.setattr(
        "tools.validera_radiance.detektera_radiance",
        lambda **_: {
            "tillganglig": False,
            "lage": "saknas",
            "oconv": None,
            "rtrace": None,
            "gensky": None,
            "docker_image": "ladybugtools/radiance:latest",
            "skal": "Test: ingen lokal Radiance.",
        },
    )

    ut_kat = tmp_path / "ut_utan"
    dok = kor_radiance_validering(
        ruta,
        ut_katalog=ut_kat,
        omrade="syntet",
        mark_steg_m=4.0,
        cellstorlek_m=2.0,
        fasad_steg_m=3.0,
        max_vsc_punkter=250,
        max_sol_punkter=100,
        steg_min=30.0,
        azimutriktningar=64,
        kantmarginal_vsc_m=0.0,
        kantmarginal_sol_m=4.0,
    )
    kontrollera(dok)
    det = dok["delar"]["dagsljus"]["fall"][0]["detaljer"]
    assert det["jamford_mot_radiance"] is False
    assert det["metodstatus"] == "skiss"
    assert det["a13_utvardering"]["komplett_a13_uppfylld"] is None
    assert "-lw 0.0001" in det["reproducerbara_radiance_kommandon"]["rtrace_vsc"]
    assert "-lw 0.0001" in det["reproducerbara_radiance_kommandon"]["docker_exempel"]
    sokvag_rad = dok["maskin"]["rust_karna"]["sokvag"]
    assert sokvag_rad is None or "/" not in sokvag_rad
    assert (ut_kat / "scen.rad").is_file()
    assert (ut_kat / "sensorer_vsc.pts").is_file()
    assert (ut_kat / "sensorer_svf.pts").is_file()
    assert (ut_kat / "vsc_jamforelse.csv").is_file()
    assert (ut_kat / "svf_jamforelse.csv").is_file()
    assert (ut_kat / "sol_jamforelse_2026-03-20.csv").is_file()
    assert det["svf_floden"]["antal_markpunkter"] == det["soltimmar_floden"]["antal_markpunkter"]
    assert det["svf_floden"]["radiance_jamforelse"] is None

    md = formatera_radiance_rapport_md(dok)
    assert "GODKÄND (100 %)" not in md
    assert "ej prövat" in md

    # Mata nu tillbaka syntetisk rtrace-referens via CLI `--extern-rtrace-json`
    n_vsc = det["vsc_floden"]["antal_giltiga_valda"]
    n_sol = det["soltimmar_floden"]["antal_markpunkter"]
    # Läs Flodens faktiska VSC ur vsc_jamforelse.csv och lägg på 0,3 procentenheter brus
    floden_vsc_vals: list[float] = []
    for rad in (ut_kat / "vsc_jamforelse.csv").read_text(encoding="utf-8").splitlines()[1:]:
        floden_vsc_vals.append(float(rad.split(",")[6]))
    assert len(floden_vsc_vals) == n_vsc
    ext_json = tmp_path / "extern_rtrace.json"
    ext_json.write_text(
        json.dumps(
            {
                "vsc_procent": [v - 0.3 for v in floden_vsc_vals],
                "soltimmar_h": {
                    "2026-03-20": [det["soltimmar_floden"]["per_datum"]["2026-03-20"]["floden_medel_h"]] * n_sol,
                    "2026-06-21": [det["soltimmar_floden"]["per_datum"]["2026-06-21"]["floden_medel_h"]] * n_sol,
                },
            }
        ),
        encoding="utf-8",
    )
    ut_json = tmp_path / "rad_ext_k37.json"
    rc = radiance_main(
        [
            "--k1-ruta",
            str(ruta),
            "--omrade",
            "syntet-ext",
            "--mark-steg-m",
            "4.0",
            "--cellstorlek-m",
            "2.0",
            "--fasad-steg-m",
            "3.0",
            "--steg-min",
            "30.0",
            "--azimutriktningar",
            "64",
            "--max-vsc-punkter",
            "250",
            "--max-sol-punkter",
            "100",
            "--kantmarginal-vsc-m",
            "0.0",
            "--kantmarginal-sol-m",
            "4.0",
            "--extern-rtrace-json",
            str(ext_json),
            "--ut-json",
            str(ut_json),
        ]
    )
    assert rc == 0
    dok_ext = json.loads(ut_json.read_text(encoding="utf-8"))
    kontrollera(dok_ext)
    det_ext = dok_ext["delar"]["dagsljus"]["fall"][0]["detaljer"]
    assert det_ext["jamford_mot_radiance"] is True
    assert det_ext["a13_utvardering"]["vsc_matt"]["mae"] == pytest.approx(0.3, abs=1e-3)


def test_berakna_felmatt_exakta_tal() -> None:
    m = berakna_felmatt([10.0, 20.0, 30.0, 40.0], [9.0, 21.0, 28.0, 40.0])
    # diff = [+1, -1, +2, 0] -> abs = [1, 1, 2, 0]
    assert m["n_punkter"] == 4
    assert m["mae"] == pytest.approx(1.0)
    assert m["bias"] == pytest.approx(0.5)
    assert m["rmse"] == pytest.approx(math.sqrt(6.0 / 4.0))
    assert m["max_abs_fel"] == pytest.approx(2.0)


# --------------------------------------------------------------------------- A1: Lika-mot-lika skyfall


def test_skyfall_profiler_konfig_och_kalltermer() -> None:
    """Verifierar `konservativ`, `smhi_lik` (initial & avtappning) och `mike21_matchad`."""
    ms = np.array([[1, 4, 8, 9], [1, 5, 7, 1]], dtype=np.uint8)

    k_konf = bygg_profil_konfig("konservativ", omrade="haga")
    assert bygg_profil_kalltermer(ms, k_konf) is None

    # smhi_lik (initial): 18 mm initialt på hårdgjort (1), 2 mm + Green-Ampt på gräs/skog/grus, 0 på vatten
    s_konf = bygg_profil_konfig("smhi_lik", omrade="guldheden", ref_punkter_fil=CHECKPOINTS_FIL)
    assert s_konf["varaktighet_min"] == pytest.approx(360.0)
    assert s_konf["klimatfaktor"] == pytest.approx(1.2)
    s_term = bygg_profil_kalltermer(ms, s_konf)
    assert s_term is not None and s_term.infiltration is not None
    assert s_term.avtappning is None  # ingen dubbelräkning i initial-läge
    assert s_term.infiltration.initial_mm[0, 0] == pytest.approx(18.0)  # hårdgjort
    assert s_term.infiltration.ksat_mm_h[0, 0] == pytest.approx(0.0)
    assert s_term.infiltration.ksat_mm_h[0, 1] > 0.0  # gräs (Green–Ampt)
    assert s_term.infiltration.initial_mm[0, 1] == pytest.approx(2.0)
    assert s_term.infiltration.initial_mm[0, 2] == pytest.approx(0.0)  # vatten

    # smhi_lik (avtappning): 3 mm/h Avtappning enbart på hårdgjort + Green–Ampt på genomsläpplig mark
    sa_konf = bygg_profil_konfig(
        "smhi_lik",
        omrade="guldheden",
        ref_punkter_fil=CHECKPOINTS_FIL,
        smhi_avdrag_lage="avtappning",
    )
    sa_term = bygg_profil_kalltermer(ms, sa_konf)
    assert sa_term is not None and sa_term.avtappning is not None and sa_term.infiltration is not None
    assert sa_term.avtappning.kapacitet_mm_h[0, 0] == pytest.approx(3.0)
    assert sa_term.avtappning.kapacitet_mm_h[0, 1] == pytest.approx(0.0)
    assert sa_term.infiltration.initial_mm[0, 0] == pytest.approx(0.0)

    # mike21_matchad (Lindholmen): kf=1.25, 20 mm/h avtappning på land (0 på vatten/byggnad) + Green–Ampt
    m_konf = bygg_profil_konfig("mike21_matchad", omrade="lindholmen", ref_punkter_fil=CHECKPOINTS_FIL)
    assert m_konf["klimatfaktor"] == pytest.approx(1.25)
    assert m_konf["avtappning_mm_h"] == pytest.approx(20.0)
    m_term = bygg_profil_kalltermer(ms, m_konf)
    assert m_term is not None and m_term.avtappning is not None and m_term.infiltration is not None
    assert m_term.avtappning.kapacitet_mm_h[0, 0] == pytest.approx(20.0)
    assert m_term.avtappning.kapacitet_mm_h[0, 2] == pytest.approx(0.0)  # vatten
    assert m_term.avtappning.kapacitet_mm_h[0, 3] == pytest.approx(0.0)  # byggnad


def test_2d_lika_mot_lika_profiler_och_rimlighetskontroll_pa_brant_kant(tmp_path: Path) -> None:
    """Kör skarp 2D med `konservativ`, `smhi_lik` och `mike21_matchad` på brant 2 m-kant utan hastighetsspikar."""
    ruta = _skapa_syntetisk_k1_v2_ruta(tmp_path / "k1_brant", hojd=30, bredd=30, cell_m=2.0)

    res_k = kor_2d_skyfall_for_jamforelse(
        [ruta],
        profil="konservativ",
        ut_katalog=tmp_path / "ut_k",
        varaktighet_min=15.0,
        subgrid_faktor=2,
    )
    res_s = kor_2d_skyfall_for_jamforelse(
        [ruta],
        profil="smhi_lik",
        ut_katalog=tmp_path / "ut_s",
        varaktighet_min=15.0,
        subgrid_faktor=2,
    )
    res_m = kor_2d_skyfall_for_jamforelse(
        [ruta],
        profil="mike21_matchad",
        ut_katalog=tmp_path / "ut_m",
        varaktighet_min=15.0,
        subgrid_faktor=2,
    )

    for res in (res_k, res_s, res_m):
        assert res["rimlighet"]["rimlighet_ok"] is True
        assert res["rimlighet"]["antal_hastighetsspikar"] == 0
        assert res["fysik"]["max_hastighet_m_s"] <= 15.0
        assert res["fysik"]["volymfel_rel"] < A13_SKYFALL_GRANSER["max_volymfel_rel"]

    # smhi_lik ska ge både initialförlust (18 mm på hårdgjort) och Green–Ampt-infiltration (på gräs)
    assert res_s["fysik"]["initial_forlust_m3"] > 0.0
    assert res_s["fysik"]["infiltrerat_m3"] > 0.0
    assert res_s["fysik"]["max_djup_m"] <= res_k["fysik"]["max_djup_m"] + 1e-6
    assert not any("vat_area" in v for v in res_s["varningar"])

    # mike21_matchad ska ge både avtappning och Green–Ampt-infiltration
    assert res_m["fysik"]["avtappat_m3"] > 0.0
    assert res_m["fysik"]["infiltrerat_m3"] > 0.0
    assert res_m["fysik"]["max_djup_m"] <= res_k["fysik"]["max_djup_m"] + 1e-6
    assert not any("vat_area" in v for v in res_m["varningar"])


def test_rimlighetskontroll_stoppar_hastighetsspik() -> None:
    """Verifierar att en injicerad spik > 15 m/s stoppas med `RimlighetsFel`."""
    geo = GeoTransformInfo(
        bredd=4, hojd=4, x_min=0.0, y_max=8.0, pixelstorlek_x=2.0, pixelstorlek_y=2.0, epsg=3011, dtype="float32"
    )
    djup = np.full((4, 4), 0.1, dtype=np.float32)
    z = np.full((4, 4), 10.0, dtype=np.float32)
    ms = np.full((4, 4), 1, dtype=np.uint8)
    hast = np.full((4, 4), 1.2, dtype=np.float32)
    hast[1, 2] = 42.5
    with pytest.raises(RimlighetsFel, match="42.50 m/s"):
        kontrollera_skyfall_rimlighet(djup, z, ms, geo, max_hastighet_m_s=hast, kasta_vid_fel=True)


def test_skyfall_a13_och_tredelad_referensuppdelning(tmp_path: Path) -> None:
    """Verifierar A13 pass/fail för MIKE 21 och SMHI 2026 samt att äldre LstO aldrig räknas som facit."""
    f_arr = np.zeros((10, 10), dtype=np.float32)
    f_arr[2:8, 2:8] = 0.35  # 36 celler >= 0,20 m
    r_smhi_ok = np.zeros((10, 10), dtype=np.float32)
    r_smhi_ok[2:8, 2:7] = 0.30  # 30 celler >= 0,20 m -> TP=30, FP=6, FN=0 -> IoU=30/36=0.833, recall=1.0
    r_smhi_dalig = np.zeros((10, 10), dtype=np.float32)
    r_smhi_dalig[0:2, 0:2] = 0.30  # 0 överlapp -> IoU=0.0, recall=0.0

    f_fil = _skriv_raster(tmp_path / "floden.tif", f_arr)
    smhi_ok_fil = _skriv_raster(tmp_path / "smhi_2026_10m.tif", r_smhi_ok)
    smhi_dalig_fil = _skriv_raster(tmp_path / "smhi_dalig.tif", r_smhi_dalig)
    lsto_fil = _skriv_raster(tmp_path / "lsto_lagpunkter_haga.tif", r_smhi_ok)

    # 1. SMHI 2026 PASS
    dok_ok = kor_jamforelse(
        floden_raster=f_fil,
        ref_raster=smhi_ok_fil,
        ref_kalla="smhi_2026",
        omrade="haga",
        profil="smhi_lik",
    )
    kontrollera(dok_ok)
    det_ok = dok_ok["delar"]["skyfall"]["fall"][0]["detaljer"]
    assert det_ok["referens_uppdelning"]["smhi_2026_lisflood_10m"]["tillganglig"] is True
    assert det_ok["referens_uppdelning"]["smhi_2026_lisflood_10m"]["uppfyller_a13"] is True
    assert det_ok["a13_utvardering"]["krav"]["smhi_iou_vid_0_20m"]["uppfylld"] is True
    assert det_ok["a13_utvardering"]["krav"]["smhi_recall_vid_0_20m"]["uppfylld"] is True

    # 2. SMHI 2026 FAIL
    dok_fail = kor_jamforelse(
        floden_raster=f_fil,
        ref_raster=smhi_dalig_fil,
        ref_kalla="smhi_2026",
        omrade="haga",
        profil="smhi_lik",
    )
    det_fail = dok_fail["delar"]["skyfall"]["fall"][0]["detaljer"]
    assert det_fail["referens_uppdelning"]["smhi_2026_lisflood_10m"]["uppfyller_a13"] is False
    assert det_fail["a13_utvardering"]["krav"]["smhi_iou_vid_0_20m"]["uppfylld"] is False
    assert det_fail["a13_utvardering"]["komplett_a13_uppfylld"] is False

    # 3. Äldre LstO auto-detekteras som ej fullvärdigt facit (fyller INTE SMHI A13!)
    dok_lsto = kor_jamforelse(
        floden_raster=f_fil,
        ref_raster=lsto_fil,
        ref_kalla="auto",
        omrade="haga",
        profil="konservativ",
    )
    det_lsto = dok_lsto["delar"]["skyfall"]["fall"][0]["detaljer"]
    assert det_lsto["ref_kalla"] == "lsto_lagpunkter"
    assert det_lsto["referens_uppdelning"]["lsto_aldre_lagpunktskartering"]["tillganglig"] is True
    assert (
        det_lsto["referens_uppdelning"]["lsto_aldre_lagpunktskartering"][
            "ar_fullvardigt_hydrodynamiskt_facit"
        ]
        is False
    )
    assert det_lsto["referens_uppdelning"]["smhi_2026_lisflood_10m"]["tillganglig"] is False
    assert det_lsto["a13_utvardering"]["krav"]["smhi_iou_vid_0_20m"]["uppfylld"] is None

    # 4. Kontrollpunkter & före/efter-riktning enligt 2026-12-04-gränserna (PASS vs FAIL)
    assert [djupklass(d) for d in (0.05, 0.10, 0.29, 0.30, 0.49, 0.50)] == [0, 1, 1, 2, 2, 3]
    rikt_ok = utvardera_riktning_fore_efter(
        [0.10, 0.20, 0.15],
        [0.25, 0.12, 0.16],
        [0.10, 0.22, 0.15],
        [0.20, 0.10, 0.18],  # punkt 3 ändras <= 0,05 m och ignoreras
    )
    assert rikt_ok["antal_andrade_over_troskel"] == 2
    assert rikt_ok["alla_ratt_tecken"] is True

    a13_m_ok, upp_m_ok = utvardera_skyfall_a13(
        simulering=None,
        punkt_res={
            "antal_djup_utvarderade": 5,
            "andel_inom_10cm_cell": 0.80,
            "andel_samma_djupklass_cell": 0.80,
            "antal_mer_an_en_klass_for_lag_cell": 0,
            "medianfel_cell_m": 0.02,
            "median_abs_avvikelse_cell_m": 0.07,
            "andel_inom_intervall_plus_minus_5cm_cell": 0.40,
        },
        raster_res=None,
        ref_kalla=None,
        riktning_res=rikt_ok,
    )
    assert upp_m_ok["mike21_kretslopp_och_vatten"]["uppfyller_a13"] is True
    assert a13_m_ok["krav"]["kontrollpunkter_inom_10cm"]["uppfylld"] is True
    assert a13_m_ok["krav"]["djupklass_samma_andel"]["uppfylld"] is True
    assert a13_m_ok["krav"]["djupklass_mer_an_en_klass_for_lag"]["uppfylld"] is True
    assert a13_m_ok["krav"]["medianfel_m"]["uppfylld"] is True
    assert a13_m_ok["krav"]["riktning_fore_efter"]["uppfylld"] is True
    assert a13_m_ok["alla_provade_krav_uppfyllda"] is True

    # Negativt medianfel (-0,02 m) underkänner trots >= 80 % inom ±0,10 m och samma klass
    a13_neg_med, upp_neg_med = utvardera_skyfall_a13(
        simulering=None,
        punkt_res={
            "antal_djup_utvarderade": 5,
            "andel_inom_10cm_cell": 1.0,
            "andel_samma_djupklass_cell": 1.0,
            "antal_mer_an_en_klass_for_lag_cell": 0,
            "medianfel_cell_m": -0.02,
        },
        raster_res=None,
        ref_kalla=None,
    )
    assert upp_neg_med["mike21_kretslopp_och_vatten"]["uppfyller_a13"] is False
    assert a13_neg_med["krav"]["medianfel_m"]["uppfylld"] is False
    assert a13_neg_med["alla_provade_krav_uppfyllda"] is False

    # > 1 klass för låg punkt underkänner trots >= 80 % samma klass
    a13_lag_kl, _ = utvardera_skyfall_a13(
        simulering=None,
        punkt_res={
            "antal_djup_utvarderade": 5,
            "andel_inom_10cm_cell": 0.80,
            "andel_samma_djupklass_cell": 0.80,
            "antal_mer_an_en_klass_for_lag_cell": 1,
            "medianfel_cell_m": 0.0,
        },
        raster_res=None,
        ref_kalla=None,
    )
    assert a13_lag_kl["krav"]["djupklass_mer_an_en_klass_for_lag"]["uppfylld"] is False
    assert a13_lag_kl["alla_provade_krav_uppfyllda"] is False

    # Fel tecken före/efter där facit ändras > 0,05 m => FAIL
    rikt_fel = utvardera_riktning_fore_efter(
        [0.10, 0.20],
        [0.05, 0.10],  # punkt 0 minskar när facit ökar (+0,10 m)
        [0.10, 0.22],
        [0.20, 0.10],
    )
    assert rikt_fel["alla_ratt_tecken"] is False
    a13_rikt_fel, _ = utvardera_skyfall_a13(
        simulering=None,
        punkt_res=None,
        raster_res=None,
        ref_kalla=None,
        riktning_res=rikt_fel,
    )
    assert a13_rikt_fel["krav"]["riktning_fore_efter"]["uppfylld"] is False
    assert a13_rikt_fel["alla_provade_krav_uppfyllda"] is False

    a13_m_fail, upp_m_fail = utvardera_skyfall_a13(
        simulering=None,
        punkt_res={
            "antal_djup_utvarderade": 5,
            "andel_inom_10cm_cell": 0.60,
            "andel_samma_djupklass_cell": 0.60,
            "antal_mer_an_en_klass_for_lag_cell": 1,
            "medianfel_cell_m": -0.09,
        },
        raster_res=None,
        ref_kalla=None,
    )
    assert upp_m_fail["mike21_kretslopp_och_vatten"]["uppfyller_a13"] is False
    assert a13_m_fail["krav"]["kontrollpunkter_inom_10cm"]["uppfylld"] is False
    assert a13_m_fail["krav"]["djupklass_samma_andel"]["uppfylld"] is False
    assert a13_m_fail["krav"]["djupklass_mer_an_en_klass_for_lag"]["uppfylld"] is False
    assert a13_m_fail["krav"]["medianfel_m"]["uppfylld"] is False
    assert a13_m_fail["alla_provade_krav_uppfyllda"] is False

    # 5. CLI end-to-end 2D på syntetisk K1-ruta + inga procentbetyg i Markdown
    ruta = _skapa_syntetisk_k1_v2_ruta(tmp_path / "k1_cli", hojd=20, bredd=20, cell_m=2.0)
    ut_json = tmp_path / "cli_2d.json"
    ut_md = tmp_path / "cli_2d.md"
    rc = skyfall_main(
        [
            "--k1-rutor",
            str(ruta),
            "--profil",
            "smhi_lik",
            "--varaktighet-min",
            "15",
            "--subgrid-faktor",
            "2",
            "--ut-json",
            str(ut_json),
            "--ut-md",
            str(ut_md),
        ]
    )
    assert rc == 0
    dok_cli = json.loads(ut_json.read_text(encoding="utf-8"))
    kontrollera(dok_cli)
    sokvag_cli = dok_cli["maskin"]["rust_karna"]["sokvag"]
    assert sokvag_cli is None or "/" not in sokvag_cli
    md_text = formatera_rapport_md(dok_cli)
    assert "GODKÄND (100 %)" not in md_text
    assert "0 spikar" in md_text


def test_validering_md_innehaller_a13_granser_och_a12_tvahandsprincip() -> None:
    """Verifierar att docs/VALIDERING.md dokumenterar Joels gällande 2026-12-04-gränser (ersätter A13) och A12."""
    text = VALIDERING_MD.read_text(encoding="utf-8")
    for obligatorisk in (
        "2026-12-04",
        "2026-11-29",
        "A13",
        "A12",
        "15,0 m/s",
        "± 0,10 m",
        "80 %",
        "0,1–0,3 m",
        "0,3–0,5 m",
        "0,05 m",
        "Medianfelet",
        "IoU ≥ 0,55",
        "recall ≥ 0,80",
        "MAE ≤ 1,0 procentenheter",
        "största fel ≤ 3,0 procentenheter",
        "MAE ≤ 0,25 h",
        "Författare",
        "Granskare",
        "Stickprov (människa)",
        "GODKÄND (100 %)",
    ):
        assert obligatorisk in text, f"Saknar obligatoriskt A12/2026-12-04-innehåll i docs/VALIDERING.md: {obligatorisk!r}"
    assert A13_DAGSLJUS_GRANSER["vsc_min_punkter"] == 200
    assert A13_DAGSLJUS_GRANSER["vsc_max_mae_procentenheter"] == pytest.approx(1.0)
    assert A13_DAGSLJUS_GRANSER["vsc_max_fel_procentenheter"] == pytest.approx(3.0)
    assert A13_DAGSLJUS_GRANSER["sol_max_mae_h"] == pytest.approx(0.25)
    assert A13_SKYFALL_GRANSER["max_hastighetsspikar"] == 0
    assert A13_SKYFALL_GRANSER["kontrollpunkter_tolerans_m"] == pytest.approx(0.10)
    assert A13_SKYFALL_GRANSER["kontrollpunkter_min_andel_inom_tolerans"] == pytest.approx(0.80)
    assert A13_SKYFALL_GRANSER["djupklass_min_andel_samma"] == pytest.approx(0.80)
    assert A13_SKYFALL_GRANSER["djupklass_max_mer_an_en_klass_for_lag"] == 0
    assert A13_SKYFALL_GRANSER["riktning_troskel_m"] == pytest.approx(0.05)
    assert A13_SKYFALL_GRANSER["medianfel_min_m"] == pytest.approx(0.0)


def test_granskningspaket_k37_och_a12_integritet() -> None:
    """Verifierar alla K37-JSON och A12-krav i granskningspaketet för person X."""
    paket = REPO / "docs" / "validering" / "granskningspaket-skyfall-dagsljus"
    readme = paket / "README.md"
    assert readme.is_file()
    md = readme.read_text(encoding="utf-8")
    for fält in ("Författare:", "Granskare:", "Stickprov (människa):", "`skiss`"):
        assert fält in md
    assert "GODKÄND (100 %)" not in md
    assert "_TBD_" not in md

    json_filer = sorted(paket.glob("*.json"))
    assert len(json_filer) == 10
    for jf in json_filer:
        ra_text = jf.read_text(encoding="utf-8")
        for forbjuden in ("/private/", "/tmp/", "/Users/"):
            assert forbjuden not in ra_text, f"Lokal sökväg {forbjuden!r} läckte i {jf.name}"
        dok = json.loads(ra_text)
        kontrollera(dok)
        rust_sok = dok["maskin"]["rust_karna"]["sokvag"]
        assert rust_sok is None or "/" not in rust_sok
        if "skyfall" in dok["delar"]:
            det = dok["delar"]["skyfall"]["fall"][0]["detaljer"]
            sim = det["simulering_2d"]
            assert sim["rimlighet"]["rimlighet_ok"] is True
            assert sim["rimlighet"]["antal_hastighetsspikar"] == 0
            assert sim["fysik"]["max_hastighet_m_s"] <= 15.0
            assert sim["fysik"]["volymfel_rel"] < A13_SKYFALL_GRANSER["max_volymfel_rel"]
        elif "dagsljus" in dok["delar"]:
            det = dok["delar"]["dagsljus"]["fall"][0]["detaljer"]
            assert det["metodstatus"] == "skiss"
            assert det["vsc_floden"]["antal_giltiga_valda"] >= 200
            assert det["rad_export"]["rad_validering"]["giltig"] is True
            assert det["rad_export"]["rad_validering"]["float32_saker_forskjutning"] is True
            assert det["jamford_mot_radiance"] is True
            rad_det = det["radiance_detektering"]
            assert rad_det["tillganglig"] is True
            for nyckel in ("oconv", "rtrace", "gensky"):
                assert rad_det[nyckel] is None or "/" not in str(rad_det[nyckel])
            a13 = det["a13_utvardering"]
            assert a13["komplett_a13_uppfylld"] is True
            if "2026-11-29" in str(a13.get("godkand_av", "")):
                # Fryst historiskt granskningspaket (2026-11-29 / 2026-12-03, t.ex. max_abs_fel=6,447 > 3,0):
                # prövas mot sin egen dokumenterade historiska gränstabell utan att ändra mätvärdena.
                hist_gr = a13["granser"]
                assert a13["vsc_matt"]["n_punkter"] >= hist_gr["vsc_min_punkter"]
                assert a13["vsc_matt"]["mae"] <= hist_gr["vsc_max_mae_procentenheter"]
                assert a13["vsc_matt"]["p95_abs_fel"] <= hist_gr["vsc_max_p95_procentenheter"]
                assert abs(a13["vsc_matt"]["bias"]) <= hist_gr["vsc_max_abs_bias_procentenheter"]
                assert a13["sol_samlat_matt"]["mae"] <= hist_gr["sol_max_mae_h"]
                assert a13["sol_samlat_matt"]["p95_abs_fel"] <= hist_gr["sol_max_p95_h"]
            else:
                assert a13["vsc_matt"]["n_punkter"] >= A13_DAGSLJUS_GRANSER["vsc_min_punkter"]
                assert a13["vsc_matt"]["mae"] <= A13_DAGSLJUS_GRANSER["vsc_max_mae_procentenheter"]
                assert a13["vsc_matt"]["max_abs_fel"] <= A13_DAGSLJUS_GRANSER["vsc_max_fel_procentenheter"]
                assert a13["sol_samlat_matt"]["mae"] <= A13_DAGSLJUS_GRANSER["sol_max_mae_h"]
            assert det["svf_floden"]["radiance_jamforelse"]["n_punkter"] >= 200
            assert "-lw 0.0001" in det["reproducerbara_radiance_kommandon"]["rtrace_vsc"]
            assert "-lw 0.0001" in det["reproducerbara_radiance_kommandon"]["docker_exempel"]


def test_radiance_cli_saknad_k1_ruta_ger_exit_2_utan_traceback(tmp_path: Path) -> None:
    """Saknad `--k1-ruta` ska ge felmeddelande `Fel: ...` och returkod 2 utan Python-traceback."""
    saknad = tmp_path / "finns_inte_k1"
    assert radiance_main(["--k1-ruta", str(saknad)]) == 2

    proc = subprocess.run(
        [sys.executable, str(REPO / "tools" / "validera_radiance.py"), "--k1-ruta", str(saknad)],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr
    assert "Fel:" in proc.stderr

