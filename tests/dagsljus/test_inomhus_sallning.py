"""Enhets- och analytiska facittester för `dagsljus.inomhus_sallning` (Nivå 3A, F9)."""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path

import pytest

from dagsljus.inomhus_sallning import (
    BRE_BEGRANSAD_GRANS_PROCENT,
    BRE_GOD_GRANS_PROCENT,
    BRE_KRITISK_GRANS_PROCENT,
    STANDARD_TYPRUM_PARAMETRAR,
    VSC_OSKYMD_PROCENT,
    grannpaverkan_bre,
    klassificera_bre_209,
    salla_typrum_df,
    salla_vsc_fil,
)


def _handraknad_df(
    vsc_pct: float,
    *,
    g: float = 0.15,
    t: float = 0.70,
    d: float = 4.0,
    r: float = 0.50,
    b: float = 0.0,
) -> float:
    """Handräknad Lynes/Hopkinson split-flux-formel ur specifikationens konstanter."""
    theta_0 = 90.0 * (vsc_pct / VSC_OSKYMD_PROCENT)
    balkong = math.degrees(math.atan(1.5 / b)) / 90.0 if b > 0.0 else 1.0
    a_tot = 2.0 * 4.0 * d + 2.0 * 2.7 * (4.0 + d)
    k_geom = (4.0 * 4.0) / a_tot
    return t * g * k_geom * (theta_0 * balkong) / (1.0 - r * r)


def test_bre_209_exakta_granser_och_fyra_distinkta_klasser() -> None:
    assert BRE_KRITISK_GRANS_PROCENT == 5.0
    assert BRE_BEGRANSAD_GRANS_PROCENT == 15.0
    assert BRE_GOD_GRANS_PROCENT == 27.0

    k0 = klassificera_bre_209(0.0)
    k4 = klassificera_bre_209(4.999)
    k5 = klassificera_bre_209(5.0)
    k14 = klassificera_bre_209(14.999)
    k15 = klassificera_bre_209(15.0)
    k26 = klassificera_bre_209(26.999)
    k27 = klassificera_bre_209(27.0)
    k100 = klassificera_bre_209(100.0)

    assert k0.klass == k4.klass == "kritisk"
    assert k5.klass == k14.klass == "starkt_begransad"
    assert k15.klass == k26.klass == "begransad"
    assert k27.klass == k100.klass == "god"
    assert len({k0.farg, k5.farg, k15.farg, k27.farg}) == 4
    assert len({k0.farg_namn, k5.farg_namn, k15.farg_namn, k27.farg_namn}) == 4

    for ogiltig in (-0.01, 100.01, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            klassificera_bre_209(ogiltig)


def test_grannpaverkan_bre_exakta_villkor_och_nollskydd() -> None:
    assert grannpaverkan_bre(40.0, 27.0).paverkad is False
    assert grannpaverkan_bre(30.0, 24.0).paverkad is False
    res = grannpaverkan_bre(30.0, 23.9)
    assert res.paverkad is True
    assert res.kvot == pytest.approx(23.9 / 30.0, abs=1e-9)

    noll = grannpaverkan_bre(0.0, 0.0)
    assert noll.paverkad is False
    assert noll.kvot == 0.0
    assert grannpaverkan_bre(0.0, 10.0).paverkad is False

    with pytest.raises(ValueError):
        grannpaverkan_bre(-1.0, 10.0)
    with pytest.raises(ValueError):
        grannpaverkan_bre(10.0, float("nan"))


@pytest.mark.parametrize(
    ("vsc", "kw"),
    [
        (27.0, {}),
        (15.0, {"glasandel_av_golv": 0.10, "rumsdjup_m": 5.5, "medelreflektans": 0.40}),
        (32.0, {"ljustransmittans": 0.65, "balkong_utkragning_m": 1.5}),
        (5.0, {"glasandel_av_golv": 0.22, "rumsdjup_m": 3.5, "medelreflektans": 0.60}),
    ],
)
def test_salla_typrum_df_mot_handraknat_facit(vsc: float, kw: dict[str, float]) -> None:
    res = salla_typrum_df(vsc, **kw)
    facit = _handraknad_df(
        vsc,
        g=kw.get("glasandel_av_golv", 0.15),
        t=kw.get("ljustransmittans", 0.70),
        d=kw.get("rumsdjup_m", 4.0),
        r=kw.get("medelreflektans", 0.50),
        b=kw.get("balkong_utkragning_m", 0.0),
    )
    assert res.metodstatus == "skiss"
    assert res.df_procent == pytest.approx(facit, abs=1e-4)
    vid_1pct = salla_typrum_df(vsc, **{**kw, "glasandel_av_golv": res.nodvandig_glasandel})
    assert vid_1pct.df_procent == pytest.approx(1.0, abs=1e-4)


def test_salla_typrum_df_spann_och_validering() -> None:
    res = salla_typrum_df(27.0)
    res_10 = salla_typrum_df(27.0, glasandel_av_golv=0.10)
    assert res.df_spann_min_procent == pytest.approx(res_10.df_procent)
    assert res.df_spann_max_procent == pytest.approx(res.df_procent)
    assert salla_typrum_df(0.0).df_procent == 0.0
    assert math.isinf(salla_typrum_df(0.0).nodvandig_glasandel)

    for bad in (
        {"glasandel_av_golv": 0.0},
        {"ljustransmittans": 1.2},
        {"rumsdjup_m": -1.0},
        {"medelreflektans": 1.0},
        {"balkong_utkragning_m": -0.1},
    ):
        with pytest.raises(ValueError):
            salla_typrum_df(20.0, **bad)


def test_salla_vsc_fil_skriver_csv_och_run_json_med_skiss_och_parametrar(tmp_path: Path) -> None:
    vsc_csv = tmp_path / "vsc.csv"
    with vsc_csv.open("w", encoding="utf-8", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(
            [
                "fasad_id",
                "x_m",
                "y_m",
                "z_m",
                "normal_azimut_grader",
                "vsc_procent",
                "trunkerade_riktningar",
                "status",
                "standardhojd",
                "byggnad_id",
                "vaning",
                "hojd_over_mark_m",
                "vaderstreck",
            ]
        )
        wr.writerow(
            [
                "b1:0-0-0:1", "100", "200", "11.5", "180", "27.0",
                "0", "ok", "0", "b1", "1", "1.5", "S",
            ]
        )
        wr.writerow(
            [
                "b1:0-0-0:2", "100", "200", "14.5", "180", "",
                "0", "inuti_hinder", "0", "b1", "2", "4.5", "S",
            ]
        )

    utmapp = tmp_path / "ut"
    par = {**STANDARD_TYPRUM_PARAMETRAR, "balkong_utkragning_m": 0.8}
    manifest_fil = salla_vsc_fil(vsc_csv, utmapp, **par)
    assert manifest_fil.is_file()
    manifest = json.loads(manifest_fil.read_text(encoding="utf-8"))
    assert manifest["metodstatus"] == "skiss"
    assert manifest["parametrar"] == pytest.approx(par)
    assert manifest["matvarden"]["antal_punkter_totalt"] == 2
    assert manifest["matvarden"]["antal_punkter_giltiga"] == 1
    with (utmapp / "inomhus_sallning.csv").open(encoding="utf-8", newline="") as fh:
        rader = list(csv.DictReader(fh))
    assert len(rader) == 2
    assert rader[0]["bre_klass"] == "god"
    assert float(rader[0]["df_skiss_procent"]) == pytest.approx(
        salla_typrum_df(27.0, **par).df_procent, abs=1e-3
    )
    assert rader[1]["df_skiss_procent"] == ""
