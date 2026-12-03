"""Tier 4 E2E-tester — verklighetsnära stadsplaneringsscenarier (inkl. Göteborg Guldheden)."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pytest
from tools.kor_surrogat_pilot import bygg_guldheden_designrum

from gemensamt.hash import sha256_fil
from gemensamt.manifest import KONTRAKT_K0, las_manifest
from lapp.tillampa import tillampa_lapp
from surrogat import (
    BESKED_ETIKETTER,
    MARKSLAG_BYGGNAD,
    ByggbarhetsVillkor,
    FlodenMotor,
    GeometriSpec,
    LatinHypercubeUrval,
    LisfloodMotor,
    MotorIndata,
    MottagarBesked,
    Mottagare,
    ParameterSpec,
    ParametriseradMall,
    berakna_punkt_sha256,
    bygg_lapp_och_regn,
    klassificera_besked,
    skapa_mottagarbesked,
    skriv_forskningsdataset,
)
from tests.surrogat_e2e._stod import (
    REPO_ROT,
    bygg_syntetisk_motor_indata,
    skapa_mock_lisflood_skript,
)
from vatten.blaytor import k1_filer, las_k1

pytestmark = [pytest.mark.tier4, pytest.mark.target_milestone("m3")]

_FORBJUDNA_GIS_KOLUMNER: frozenset[str] = frozenset(
    {"geom", "geometry", "wkb", "wkt", "polygon", "e_m", "n_m"}
)


def _rektangel(e0: float, n0: float, e1: float, n1: float) -> tuple[tuple[float, float], ...]:
    return ((e0, n0), (e1, n0), (e1, n1), (e0, n1))


def _bygg_stadsgard_indata() -> MotorIndata:
    """24×24 m syntetisk stadsgård med sluttning mot gårdssänka, utryckningsväg och granntomt."""
    hojd, bredd = 24, 24
    rader = np.arange(hojd, dtype=np.float32)[:, np.newaxis]
    kols = np.arange(bredd, dtype=np.float32)[np.newaxis, :]
    # Grundlutning från nordväst (hög rygg) mot sydost
    mark_z = 12.2 - 0.03 * kols - 0.02 * rader
    # Lågpunkt på innergården (rader 10..15, kol 10..15)
    mark_z[10:16, 10:16] = 10.95
    # Granne i östra kanten (rader 12..17, kol 19..22) något nedsänkt
    mark_z[12:18, 19:23] = 10.85
    # Byggnadskropp längs norra sidan (rader 2..4, kol 4..10)
    markslag = np.full((hojd, bredd), 1, dtype=np.uint8)
    markslag[2:5, 4:11] = MARKSLAG_BYGGNAD
    return bygg_syntetisk_motor_indata(
        bredd=bredd,
        hojd=hojd,
        mark_z=mark_z.astype(np.float32),
        markslag=markslag,
        y_max=6576024.0,
    )


# ---------------------------------------------------------------------------
# Scenario 1: Urban innergård + granngräns (6 parametrar)
# ---------------------------------------------------------------------------


@pytest.mark.feature("f1", "f2", "f4", "f5")
def test_scenario1_urban_innergard_6_parametrar_floden_statisk_och_2d(tmp_path: Path) -> None:
    """6-parameters urban innergård med linjära villkor, 3 mottagare, statisk+2D och export."""
    indata = _bygg_stadsgard_indata()
    bas_sha = "1" * 64
    mall = ParametriseradMall(
        mall_id="urban_gard_6p_v1",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("hojdyta_delta_m", "m", -0.25, 0.25, "hojdyta_delta_m"),
            ParameterSpec("magasin_djup_m", "m", 0.0, 0.60, "magasin_djup_m"),
            ParameterSpec("vall_hojd_m", "m", 0.0, 0.50, "vall_hojd_m"),
            ParameterSpec("hardgjord_andel", "andel", 0.20, 0.90, "hardgjord_andel"),
            ParameterSpec("klimatfaktor", "-", 1.20, 1.40, "klimatfaktor"),
            ParameterSpec("regn_varaktighet_min", "min", 10.0, 30.0, "regn_varaktighet_min"),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="schakt_vall_budget",
                beskrivning="magasin_djup_m + vall_hojd_m <= 0.85",
                koefficienter={"magasin_djup_m": 1.0, "vall_hojd_m": 1.0},
                max_summa=0.85,
            ),
            ByggbarhetsVillkor(
                namn="avrinning_kompensation",
                beskrivning="0.5 * hardgjord_andel - magasin_djup_m <= 0.30",
                koefficienter={"hardgjord_andel": 0.5, "magasin_djup_m": -1.0},
                max_summa=0.30,
            ),
        ),
        geometrier={
            "hojdyta_delta_m": GeometriSpec(
                polygon=_rektangel(150010.0, 6576008.0, 150016.0, 6576014.0),
            ),
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150004.0, 6576008.0, 150009.0, 6576014.0),
                markslag=4,
            ),
            "vall_hojd_m": GeometriSpec(
                polygon=_rektangel(150016.0, 6576006.0, 150018.0, 6576015.0),
                markslag=3,
            ),
            "hardgjord_andel": GeometriSpec(
                polygon=_rektangel(150002.0, 6576002.0, 150010.0, 6576007.0),
                markslag=1,
                markslag_genomslapplig=4,
            ),
        },
        bas_regn_mm=55.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=15.0,
        efterrinning_s=120.0,
    )

    mott = [
        Mottagare(
            "gard", "Förskolegård", 150012.5, 6576011.5, 0.10, radie_m=1.5, kategori="kanslig"
        ),
        Mottagare("utryckning", "Utryckningsväg", 150002.5, 6576021.5, 0.15, radie_m=1.0),
        Mottagare(
            "granne", "Granngräns", 150020.5, 6576009.5, 0.05, radie_m=1.5, kategori="granne"
        ),
    ]

    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 4)
    assert len(punkter) == 4

    motor_stat = FlodenMotor("statisk")
    motor_stat.forbered_bas(indata, bas_recept_sha256=bas_sha)
    motor_2d = FlodenMotor("2d", anvand_rust=False)

    resultat_stat = []
    resultat_2d = []
    for p in punkter:
        lapp, regn = bygg_lapp_och_regn(mall, p, bas_sha)
        p_sha = berakna_punkt_sha256(mall, p, bas_sha)
        till = tillampa_lapp(
            indata.mark_z,
            indata.osakerhet_z,
            indata.markslag,
            indata.geo,
            lapp,
            bas_recept_sha256=bas_sha,
        )
        resultat_stat.append(motor_stat.kor(till, regn, mott, p_sha))
        resultat_2d.append(motor_2d.kor(till, regn, mott, p_sha))

    besked_per_mott: dict[str, MottagarBesked] = {}
    for m in mott:
        alla_d = [
            r.djup_per_mottagare_m[m.mottagare_id]
            for r in (*resultat_stat, *resultat_2d)
        ]
        besked = skapa_mottagarbesked(m.mottagare_id, min(alla_d), max(alla_d), m.gransvarde_m)
        besked_per_mott[m.mottagare_id] = besked
        assert besked.etikett == BESKED_ETIKETTER[besked.status]

    assert besked_per_mott["utryckning"].status == "under"
    assert besked_per_mott["granne"].status == "over"
    assert besked_per_mott["gard"].status in {"over", "osakert"}

    ut_mapp = tmp_path / "scenario1"
    filer = skriv_forskningsdataset(
        [*resultat_stat, *resultat_2d],
        mall,
        ut_mapp,
        punkter=punkter,
        mottagare=mott,
    )
    tabell = pq.read_table(filer["dataset_parquet"])
    assert tabell.num_rows == 8
    assert {c.lower() for c in tabell.column_names}.isdisjoint(_FORBJUDNA_GIS_KOLUMNER)
    assert all(t > 0.0 for t in tabell["kortid_s"].to_pylist())
    assert all(v is not None and v < 1e-9 for v in tabell["volymfel_rel"].to_pylist())

    designrum = json.loads(filer["designrum_json"].read_text(encoding="utf-8"))
    assert designrum["kontrakt"] == "surrogat-designrum/v1"
    assert designrum["gis_fri"] is True

    manifest = las_manifest(filer["run"])
    assert manifest.kontrakt == KONTRAKT_K0
    assert manifest.matvarden["antal_korningar"] == 8
    assert manifest.matvarden["antal_punkter"] == 4


# ---------------------------------------------------------------------------
# Scenario 2: A1-analytisk baslinje + parametriserad åtgärd
# ---------------------------------------------------------------------------


@pytest.mark.feature("f2", "f4")
def test_scenario2_a1_analytisk_baslinje_och_parametriserad_atgard(
    a1_k1_indata: Any,
    a1_facit: dict[str, Any],
) -> None:
    """Verifierar A1-facit (`0.50 m`, `volymfel < 1e-12`) och att åtgärd minskar djupet."""
    mott = [Mottagare("a1_centrum", "Sänkans mitt", 150007.5, 6576007.5, 0.25, radie_m=0.5)]

    motor_stat = FlodenMotor("statisk")
    motor_2d = FlodenMotor("2d")

    res_bas_stat = motor_stat.kor(a1_k1_indata, {"regn_mm": 300.0}, mott, "a1_bas_stat")
    assert res_bas_stat.djup_per_mottagare_m["a1_centrum"] == pytest.approx(
        float(a1_facit["max_djup_m"]), abs=1e-6
    )
    assert res_bas_stat.volymfel_rel is not None and res_bas_stat.volymfel_rel < 1e-12

    regn_bas_2d = {"regn_mm": 300.0, "varaktighet_min": 10.0, "slut_tid_s": 900.0}
    res_bas_2d = motor_2d.kor(a1_k1_indata, regn_bas_2d, mott, "a1_bas_2d")
    assert res_bas_2d.volymfel_rel is not None and res_bas_2d.volymfel_rel < 1e-12

    # Sidofördröjningsmagasin i västra delen av sänkan fångar överrinnande volym (> 16.75 m^3)
    bas_sha = "2" * 64
    mall = ParametriseradMall(
        mall_id="a1_atgard_v1",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 1.5, "magasin_djup_m"),
        ),
        geometrier={
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150002.0, 6576002.0, 150007.0, 6576007.0),
                markslag=4,
            ),
        },
        bas_regn_mm=300.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=10.0,
        efterrinning_s=300.0,
    )
    lapp, regn_atg = bygg_lapp_och_regn(mall, {"magasin_djup_m": 1.20}, bas_sha)
    till = tillampa_lapp(
        a1_k1_indata.mark_z,
        a1_k1_indata.osakerhet_z,
        a1_k1_indata.markslag,
        a1_k1_indata.geo,
        lapp,
        bas_recept_sha256=bas_sha,
    )

    res_atg_stat = motor_stat.kor(till, regn_atg, mott, "a1_atg_stat")
    res_atg_2d = motor_2d.kor(till, regn_atg, mott, "a1_atg_2d")

    assert res_atg_stat.djup_per_mottagare_m["a1_centrum"] < res_bas_stat.djup_per_mottagare_m[
        "a1_centrum"
    ]
    assert res_atg_2d.djup_per_mottagare_m["a1_centrum"] < res_bas_2d.djup_per_mottagare_m[
        "a1_centrum"
    ]
    assert res_atg_stat.volymfel_rel is not None and res_atg_stat.volymfel_rel < 1e-12
    assert res_atg_2d.volymfel_rel is not None and res_atg_2d.volymfel_rel < 1e-12


# ---------------------------------------------------------------------------
# Scenario 3: Multi-fidelitetstriage (statisk -> osäkra punkter -> selektiv 2D)
# ---------------------------------------------------------------------------


@pytest.mark.feature("f1", "f2", "f4", "f5")
def test_scenario3_multifidelitets_triage_osakra_punkter_till_2d(
    tmp_path: Path,
    syntetisk_motor_indata: MotorIndata,
) -> None:
    """6 designer sållas i statisk motor; enbart `'osakert'`-designer körs vidare i 2D."""
    bas_sha = "3" * 64
    mall = ParametriseradMall(
        mall_id="triage_batch_v1",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 0.70, "magasin_djup_m"),
            ParameterSpec("klimatfaktor", "-", 1.0, 1.50, "klimatfaktor"),
        ),
        villkor=(
            ByggbarhetsVillkor(
                namn="triage_budget",
                beskrivning="magasin_djup_m + 0.3 * klimatfaktor <= 1.0",
                koefficienter={"magasin_djup_m": 1.0, "klimatfaktor": 0.3},
                max_summa=1.0,
            ),
        ),
        geometrier={
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150006.0, 6576006.0, 150010.0, 6576010.0),
                markslag=4,
            ),
        },
        bas_regn_mm=22.0,
        bas_klimatfaktor=1.0,
        bas_varaktighet_min=10.0,
        efterrinning_s=60.0,
    )
    mott = [Mottagare("sanka", "Centrumsänka", 150008.0, 6576008.0, 0.10, radie_m=1.0)]
    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 6)
    assert len(punkter) == 6

    motor_stat = FlodenMotor("statisk")
    motor_stat.forbered_bas(syntetisk_motor_indata, bas_recept_sha256=bas_sha)
    motor_2d = FlodenMotor("2d", anvand_rust=False)

    stat_resultat = []
    osakra_kandidater = []
    alla_resultat = []
    osakerhetsband_m = 0.06

    for p in punkter:
        lapp, regn = bygg_lapp_och_regn(mall, p, bas_sha)
        p_sha = berakna_punkt_sha256(mall, p, bas_sha)
        till = tillampa_lapp(
            syntetisk_motor_indata.mark_z,
            syntetisk_motor_indata.osakerhet_z,
            syntetisk_motor_indata.markslag,
            syntetisk_motor_indata.geo,
            lapp,
            bas_recept_sha256=bas_sha,
        )
        res_s = motor_stat.kor(till, regn, mott, p_sha)
        stat_resultat.append(res_s)
        alla_resultat.append(res_s)

        d_stat = res_s.djup_per_mottagare_m["sanka"]
        status_stat = klassificera_besked(
            max(0.0, d_stat - osakerhetsband_m),
            d_stat + osakerhetsband_m,
            0.10,
        )
        if status_stat == "osakert":
            osakra_kandidater.append((p_sha, till, regn, d_stat))

    # Minst en osäker design ska trigga selektiv 2D (och inte nödvändigtvis alla)
    assert len(osakra_kandidater) >= 1
    assert len(osakra_kandidater) < len(punkter)

    for p_sha, till, regn, d_stat in osakra_kandidater:
        res_2d = motor_2d.kor(till, regn, mott, p_sha)
        alla_resultat.append(res_2d)
        d_2d = res_2d.djup_per_mottagare_m["sanka"]
        besked = skapa_mottagarbesked("sanka", min(d_stat, d_2d), max(d_stat, d_2d), 0.10)
        assert besked.etikett == BESKED_ETIKETTER[besked.status]

    filer = skriv_forskningsdataset(
        alla_resultat,
        mall,
        tmp_path / "scenario3_triage",
        punkter=punkter,
        mottagare=mott,
    )
    tabell = pq.read_table(filer["dataset_parquet"])
    assert tabell.num_rows == 6 + len(osakra_kandidater)
    manifest = las_manifest(filer["run"])
    assert manifest.kontrakt == KONTRAKT_K0
    assert manifest.matvarden["per_motor"]["floden_statisk"]["antal"] == 6
    assert manifest.matvarden["per_motor"]["floden_2d"]["antal"] == len(osakra_kandidater)


# ---------------------------------------------------------------------------
# Scenario 4: LISFLOOD-FP interoperabilitet + sammanslagning med Floden
# ---------------------------------------------------------------------------


@pytest.mark.feature("f3", "f2", "f4", "f5")
def test_scenario4_lisflood_interoperabilitet_och_floden_sammanslagning(tmp_path: Path) -> None:
    """Urban syntetisk K1 + K3 -> LISFLOOD-export & mockkörning + Floden statisk -> Parquet."""
    indata = _bygg_stadsgard_indata()
    bas_sha = "4" * 64
    mall = ParametriseradMall(
        mall_id="urban_lisflood_v1",
        bas_recept_sha256=bas_sha,
        parametrar=(
            ParameterSpec("magasin_djup_m", "m", 0.0, 0.5, "magasin_djup_m"),
            ParameterSpec("vall_hojd_m", "m", 0.0, 0.5, "vall_hojd_m"),
        ),
        geometrier={
            "magasin_djup_m": GeometriSpec(
                polygon=_rektangel(150004.0, 6576008.0, 150009.0, 6576014.0),
                markslag=4,
            ),
            "vall_hojd_m": GeometriSpec(
                polygon=_rektangel(150016.0, 6576006.0, 150018.0, 6576015.0),
                markslag=3,
            ),
        },
        bas_regn_mm=50.0,
        bas_varaktighet_min=15.0,
        efterrinning_s=120.0,
    )
    mott = [
        Mottagare("gard", "Innergård", 150012.5, 6576011.5, 0.12, radie_m=1.5),
        Mottagare("granne", "Granngräns", 150020.5, 6576009.5, 0.08, radie_m=1.5),
    ]
    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 2)

    geo = indata.geo
    max_mat = np.full((geo.hojd, geo.bredd), 0.03, dtype=np.float32)
    max_mat[12, 12] = 0.24
    max_mat[14, 20] = 0.09
    mock_bin = skapa_mock_lisflood_skript(
        tmp_path / "bin",
        max_matris=max_mat,
        geo=geo,
        vol_m3=28.8,
        verror_m3=0.0,
    )
    motor_lis = LisfloodMotor(
        binar_sokvag=mock_bin,
        arbets_rot=tmp_path / "lis_work",
        timeout_s=10.0,
    )
    motor_stat = FlodenMotor("statisk")
    motor_stat.forbered_bas(indata, bas_recept_sha256=bas_sha)

    resultat = []
    for p in punkter:
        lapp, regn = bygg_lapp_och_regn(mall, p, bas_sha)
        p_sha = berakna_punkt_sha256(mall, p, bas_sha)
        till = tillampa_lapp(
            indata.mark_z,
            indata.osakerhet_z,
            indata.markslag,
            indata.geo,
            lapp,
            bas_recept_sha256=bas_sha,
        )
        resultat.append(motor_stat.kor(till, regn, mott, p_sha))
        resultat.append(motor_lis.kor((indata, lapp), regn, mott, p_sha))

    # Verifiera att .dem/.rain/.par exporterades
    assert len(list((tmp_path / "lis_work").rglob("modell.dem"))) == 2
    assert len(list((tmp_path / "lis_work").rglob("modell.rain"))) == 2
    assert len(list((tmp_path / "lis_work").rglob("modell.par"))) == 2

    filer = skriv_forskningsdataset(
        resultat,
        mall,
        tmp_path / "scenario4_export",
        punkter=punkter,
        mottagare=mott,
    )
    tabell = pq.read_table(filer["dataset_parquet"])
    assert tabell.num_rows == 4
    assert set(tabell["motor_namn"].to_pylist()) == {"floden_statisk", "lisflood"}
    assert {c.lower() for c in tabell.column_names}.isdisjoint(_FORBJUDNA_GIS_KOLUMNER)

    manifest = las_manifest(filer["run"])
    assert manifest.kontrakt == KONTRAKT_K0
    assert set(manifest.matvarden["per_motor"]) == {"floden_statisk", "lisflood"}


# ---------------------------------------------------------------------------
# Scenario 5: Göteborg Guldheden verklig K1/v2-ruta + blandad byggnadsmottagare
# ---------------------------------------------------------------------------


@pytest.mark.local_geo
@pytest.mark.feature("f2", "f4", "f5")
def test_scenario5_goteborg_guldheden_verklig_k1_blandad_byggnadsmottagare(
    tmp_path: Path,
    guldheden_tile_mapp: Path,
) -> None:
    """Verklig `goteborg-guldheden@v2` (500×500) med K3-lapp, blandad fasadmottagare och export."""
    recept = json.loads((guldheden_tile_mapp / "recept.json").read_text(encoding="utf-8"))
    bas_sha = str(recept.get("recept_sha256") or sha256_fil(guldheden_tile_mapp / "recept.json"))

    k1 = las_k1(k1_filer(guldheden_tile_mapp))
    assert (k1.geo.bredd, k1.geo.hojd) == (500, 500)

    # Hitta dynamiskt en verklig mottagarkoordinat där radie_m=2.0 täcker både byggnad och mark
    radie_m = 2.0
    r_arr, k_arr = np.indices((k1.geo.hojd, k1.geo.bredd))
    cx_arr = k1.geo.x_min + (k_arr + 0.5) * k1.geo.pixelstorlek_x
    cy_arr = k1.geo.y_max - (r_arr + 0.5) * k1.geo.pixelstorlek_y

    blandad_e: float | None = None
    blandad_n: float | None = None
    bygg_mask = k1.markslag == MARKSLAG_BYGGNAD
    for rad in range(50, 450):
        for kol in range(50, 450):
            if not bygg_mask[rad, kol]:
                ruta = bygg_mask[rad - 2 : rad + 3, kol - 2 : kol + 3]
                if bool(np.any(ruta)) and not bool(np.all(ruta)):
                    e_cand = float(cx_arr[rad, kol])
                    n_cand = float(cy_arr[rad, kol])
                    dist2 = (cx_arr[rad - 3 : rad + 4, kol - 3 : kol + 4] - e_cand) ** 2 + (
                        cy_arr[rad - 3 : rad + 4, kol - 3 : kol + 4] - n_cand
                    ) ** 2
                    lokal_bygg = bygg_mask[rad - 3 : rad + 4, kol - 3 : kol + 4]
                    i_cirkel = dist2 <= radie_m * radie_m
                    if bool(np.any(lokal_bygg[i_cirkel])) and bool(np.any(~lokal_bygg[i_cirkel])):
                        blandad_e = e_cand
                        blandad_n = n_cand
                        break
        if blandad_e is not None:
            break

    assert blandad_e is not None and blandad_n is not None
    # Verifiera dynamiskt över hela rutnätet att både byggnad (9) och mark ingår i radien
    dist2_full = (cx_arr - blandad_e) ** 2 + (cy_arr - blandad_n) ** 2
    i_radie = dist2_full <= radie_m * radie_m
    antal_bygg = int(np.sum(k1.markslag[i_radie] == MARKSLAG_BYGGNAD))
    antal_mark = int(np.sum(k1.markslag[i_radie] != MARKSLAG_BYGGNAD))
    assert antal_bygg > 0
    assert antal_mark > 0

    mall, guldheden_mott = bygg_guldheden_designrum(bas_sha)
    blandad_mott = Mottagare(
        mottagare_id="fasad_blandad",
        namn="Fasad intill byggnad",
        e_m=blandad_e,
        n_m=blandad_n,
        gransvarde_m=0.15,
        radie_m=radie_m,
        kategori="kanslig",
    )
    mott = [*guldheden_mott, blandad_mott]

    punkter = LatinHypercubeUrval(slumpfro=42).valj_punkter(mall, 1)
    lapp, regn_param = bygg_lapp_och_regn(mall, punkter[0], bas_sha)
    p_sha = berakna_punkt_sha256(mall, punkter[0], bas_sha)
    lappad = tillampa_lapp(
        k1.mark_z,
        k1.osakerhet_z,
        k1.markslag,
        k1.geo,
        lapp,
        bas_brytlinjer=k1.brytlinjer,
        bas_oppningar=k1.oppningar,
        bas_recept_sha256=bas_sha,
    )

    res_stat = FlodenMotor("statisk").kor(
        lappad,
        {**regn_param, "initialforlust_mm": {1: 1.0, 4: 5.0, 8: 0.0, 9: 0.0}},
        mott,
        p_sha,
    )
    # Standardmotor (anvand_rust=None) med subgrid_faktor=4 på 250 000 celler
    res_2d = FlodenMotor("2d", subgrid_faktor=4).kor(
        lappad,
        {**regn_param, "initialforlust_mm": 2.0, "jordart": "sand"},
        mott,
        p_sha,
    )

    for res in (res_stat, res_2d):
        assert res.kortid_s > 0.0
        assert res.volymfel_rel is not None and res.volymfel_rel < 1e-12
        for m in mott:
            d = res.djup_per_mottagare_m[m.mottagare_id]
            assert math.isfinite(d) and d >= 0.0
        assert res.djup_per_mottagare_m["lagpunkt_gard"] > 0.10
        assert res.djup_per_mottagare_m["magasin_utlopp"] > 0.10
    assert res_2d.djup_per_mottagare_m["fasad_blandad"] > 0.0

    filer = skriv_forskningsdataset(
        [res_stat, res_2d],
        mall,
        tmp_path / "guldheden_s5",
        punkter=punkter,
        mottagare=mott,
    )
    tabell = pq.read_table(filer["dataset_parquet"])
    assert tabell.num_rows == 2
    assert {c.lower() for c in tabell.column_names}.isdisjoint(_FORBJUDNA_GIS_KOLUMNER)
    assert "djup_fasad_blandad_m" in tabell.column_names


# ---------------------------------------------------------------------------
# Scenario 6: Skarp pilot-CLI-körning mot Göteborg Guldheden
# ---------------------------------------------------------------------------


@pytest.mark.local_geo
@pytest.mark.feature("f6", "f5", "f1")
def test_scenario6_goteborg_guldheden_pilot_cli_skarp_korning(
    tmp_path: Path,
    guldheden_tile_mapp: Path,
) -> None:
    """Skarp `tools/kor_surrogat_pilot.py --antal-punkter 1` mot `goteborg-guldheden@v2`."""
    ut_mapp = tmp_path / "guldheden_cli_s6"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROT / "tools" / "kor_surrogat_pilot.py"),
            "--k1-mapp",
            str(guldheden_tile_mapp),
            "--antal-punkter",
            "1",
            "--slumpfro",
            "42",
            "--subgrid-faktor",
            "4",
            "--ut-mapp",
            str(ut_mapp),
        ],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}"
    assert "=== Sammanfattning surrogatpilot ===" in proc.stdout
    assert "Motorstatistik:" in proc.stdout
    assert "Mottagardjup per motor (m):" in proc.stdout
    assert "Exporterade filer:" in proc.stdout
    assert "floden_statisk" in proc.stdout
    assert "floden_2d" in proc.stdout

    tabell = pq.read_table(ut_mapp / "dataset.parquet")
    assert tabell.num_rows == 2
    assert {c.lower() for c in tabell.column_names}.isdisjoint(_FORBJUDNA_GIS_KOLUMNER)
    assert set(tabell["motor_namn"].to_pylist()) == {"floden_statisk", "floden_2d"}
    assert all(t > 0.0 for t in tabell["kortid_s"].to_pylist())
    assert all(v is not None and v < 1e-12 for v in tabell["volymfel_rel"].to_pylist())
    assert all(d > 0.10 for d in tabell["djup_lagpunkt_gard_m"].to_pylist())
    assert all(d > 0.10 for d in tabell["djup_magasin_utlopp_m"].to_pylist())

    designrum = json.loads((ut_mapp / "designrum.json").read_text(encoding="utf-8"))
    assert designrum["kontrakt"] == "surrogat-designrum/v1"
    assert designrum["gis_fri"] is True

    manifest = las_manifest(ut_mapp / "run.json")
    assert manifest.kontrakt == KONTRAKT_K0
    utdata_per_roll = {post.roll: post for post in manifest.utdata}
    assert utdata_per_roll["dataset_parquet"].sha256 == sha256_fil(ut_mapp / "dataset.parquet")
    assert utdata_per_roll["designrum_json"].sha256 == sha256_fil(ut_mapp / "designrum.json")
