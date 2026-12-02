"""Enhets- och integrationsester för M3 (Spår 3): fasadbelägg per våning/byggnad, figurer,
referensflöde samt CX23 minnesbudget (< 900 MiB)."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from dagsljus.floden_losare import VscFasad, vaderstreck_fran_azimut
from rapport.fasadbelagg import las_fasadvarden, topp_utsatta_byggnader, vaningsmatt
from rapport.figurer import (
    FIGURSTILAR,
    rita_skuggmask_klockslag,
    rita_vaningsmatris_vsc,
)
from rapport.referensflode_dagsljus import DagsljusKontekst, pastaenden
from testsvit.k1_io import GeoTransformInfo


def test_vaderstreck_fran_azimut_alla_granser() -> None:
    fall = [
        (0.0, "N"),
        (22.49, "N"),
        (22.5, "NÖ"),
        (67.49, "NÖ"),
        (67.5, "Ö"),
        (112.49, "Ö"),
        (112.5, "SÖ"),
        (157.5, "S"),
        (202.5, "SV"),
        (247.5, "V"),
        (292.5, "NV"),
        (337.49, "NV"),
        (337.5, "N"),
        (359.99, "N"),
    ]
    for az, vantat in fall:
        assert vaderstreck_fran_azimut(az) == vantat


def test_fasadbelagg_vaningsaggregation_och_topp_utsatta_byggnader(tmp_path: Path) -> None:
    csv_fil = tmp_path / "vsc" / "efter" / "mm_0_0" / "vsc.csv"
    csv_fil.parent.mkdir(parents=True, exist_ok=True)
    with csv_fil.open("w", encoding="utf-8", newline="") as fh:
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
        # Byggnad A: utsatt bottenvåning (3 %, 10 %), bättre övre våning (28 %)
        wr.writerow(
            ["bA:0-0-0:1", "10", "10", "11.5", "180", "3.0", "0", "ok", "0", "bA", "1", "1.5", "S"]
        )
        wr.writerow(
            ["bA:0-1-0:1", "12", "10", "11.5", "180", "10.0", "0", "ok", "0", "bA", "1", "1.5", "S"]
        )
        wr.writerow(
            ["bA:0-0-0:2", "10", "10", "14.5", "180", "28.0", "0", "ok", "0", "bA", "2", "4.5", "S"]
        )
        # Byggnad B: genomgående god (30 %, 32 %)
        wr.writerow(
            ["bB:0-0-0:1", "30", "10", "11.5", "90", "30.0", "0", "ok", "0", "bB", "1", "1.5", "Ö"]
        )
        wr.writerow(
            ["bB:0-0-0:2", "30", "10", "14.5", "90", "32.0", "0", "ok", "0", "bB", "2", "4.5", "Ö"]
        )

    fv = las_fasadvarden(tmp_path, "vsc", "efter")
    assert set(fv.vaningar) == {1, 2}
    assert vaningsmatt(fv, 1, "vsc_min_procent")[0] == pytest.approx(3.0)
    assert vaningsmatt(fv, 1, "vsc_medel_procent")[0] == pytest.approx((3.0 + 10.0 + 30.0) / 3.0)
    assert vaningsmatt(fv, 1, "andel_under_27_pct")[0] == pytest.approx(200.0 / 3.0)
    assert vaningsmatt(fv, 1, "andel_under_15_pct")[0] == pytest.approx(200.0 / 3.0)
    assert vaningsmatt(fv, 1, "andel_under_5_pct")[0] == pytest.approx(100.0 / 3.0)

    topp = topp_utsatta_byggnader(fv, limit=10)
    assert [b.byggnad_id for b in topp] == ["bA", "bB"]
    assert topp[0].varsta_vaning == 1
    assert topp[0].vsc_min_procent == pytest.approx(3.0)
    assert topp[0].vsc_median_procent == pytest.approx(10.0)
    assert topp[0].andel_under_27_pct == pytest.approx(200.0 / 3.0)
    assert topp[0].andel_under_15_pct == pytest.approx(200.0 / 3.0)
    assert topp[0].bre_klass == "kritisk"
    assert topp[1].bre_klass == "god"


def test_figurer_vaningsmatris_och_skuggmask_och_bre_stil(tmp_path: Path) -> None:
    # M2-kontraktet: dagsljus_vsc_fasad behåller 9 klasser, dagsljus_vsc_bre ger 4 BRE-klasser
    assert len(FIGURSTILAR["dagsljus_vsc_fasad"].klasser) == 9
    assert len(FIGURSTILAR["dagsljus_vsc_bre"].klasser) == 4

    matris_fil = tmp_path / "vsc_vaningsmatris.png"
    im_m = rita_vaningsmatris_vsc(
        [
            {"vaning": 1, "kolumn": "N", "vsc": 4.2},
            {"vaning": 1, "kolumn": "S", "vsc": 18.0},
            {"vaning": 2, "kolumn": "N", "vsc": 11.5},
            {"vaning": 2, "kolumn": "S", "vsc": 31.2},
        ],
        kolumner=["N", "S"],
        vaningar=[1, 2],
        ut_fil=matris_fil,
    )
    assert matris_fil.is_file()
    assert im_m.width >= 200 and im_m.height >= 200
    with Image.open(matris_fil) as opened:
        assert np.asarray(opened.convert("RGB")).std() > 1.0

    skugga = np.zeros((4, 32, 32), dtype=np.uint8)
    skugga[0, :16, :] = 1
    skugga[1, :, :16] = 1
    skugga[2, 16:, :] = 1
    skugga[3, :, 16:] = 1
    sk_fil = tmp_path / "skuggmask_klockslag.png"
    im_s = rita_skuggmask_klockslag(
        skugga,
        [9.0, 12.0, 15.0, 18.0],
        datum="2026-06-21",
        geo=GeoTransformInfo(
            bredd=32,
            hojd=32,
            x_min=1000.0,
            y_max=2000.0,
            pixelstorlek_x=1.0,
            pixelstorlek_y=1.0,
            epsg=3011,
            dtype="uint8",
        ),
        ut_fil=sk_fil,
    )
    assert sk_fil.is_file()
    assert im_s.width >= 200 and im_s.height >= 200
    with Image.open(sk_fil) as opened:
        assert np.asarray(opened.convert("RGB")).std() > 1.0


def test_referensflode_dagsljus_med_karna_solmatt_ger_korrekta_nyckelord() -> None:
    ktx = DagsljusKontekst(
        sol="sol",
        vsc="vsc",
        fore="bas",
        efter=(("efter", "sol_jfr"),),
        ruta="mm_0_0",
        mottagare=None,
        sam="sam",
        skugga="skugga",
        sol_fasad="sol_fasad",
    )
    ps = {
        p["fraga_id"]: p
        for p in pastaenden(ktx, ("DL-02", "DL-10", "SO-04", "SO-10"))
    }
    assert "våning" in ps["DL-02"]["text"].lower()
    assert "typrumssållning" in ps["DL-02"]["text"].lower()
    assert "klockslag" in ps["SO-04"]["text"].lower()
    assert "sammanhängande" in ps["SO-10"]["text"].lower()
    assert "fasadpunkter" in ps["SO-10"]["text"].lower()


def test_cx23_dagsljus_peak_rss_under_900_mib(tmp_path: Path) -> None:
    """Verifierar att VscFasad + inomhus_sallning ryms väl under CX23-taket (< 900 MiB RSS)."""
    repo_rot = Path(__file__).resolve().parents[2]
    probe = tmp_path / "rss_probe.py"
    probe.write_text(
        f"""
import os
import resource
import sys
from pathlib import Path

sys.path.insert(0, {str(repo_rot)!r})
from dagsljus.floden_losare import VscFasad
from dagsljus.inomhus_sallning import salla_vsc_fil
from karna.analyslosare import LosarKontext
from karna.rutscenario import Ruta, RutScenario
from markmodell.byggnadsregister import ByggnadsPost
from tests.e2e._stod import skriv_syntetisk_k1_v2_ruta

tmp = Path(__file__).parent
e0, n0 = -210000.0, 6413500.0
byggnader = tuple(
    ByggnadsPost(
        byggnad_id=f"b_{{i}}",
        polygon=(
            (e0 + 10.0 + (i % 5) * 18.0, n0 + 10.0 + (i // 5) * 18.0),
            (e0 + 20.0 + (i % 5) * 18.0, n0 + 10.0 + (i // 5) * 18.0),
            (e0 + 20.0 + (i % 5) * 18.0, n0 + 20.0 + (i // 5) * 18.0),
            (e0 + 10.0 + (i % 5) * 18.0, n0 + 20.0 + (i // 5) * 18.0),
        ),
        hal=(),
        takhojd_rh2000=22.0,
        markhojd_rh2000=10.0,
        hojd_m=12.0,
        kalla="rss_probe",
    )
    for i in range(25)
)
k1 = skriv_syntetisk_k1_v2_ruta(
    tmp / "k1", storlek=128, upplosning_m=1.0, origo_x=e0, origo_y=n0, byggnader=byggnader
)
ut = tmp / "ut"
ut.mkdir()
r = Ruta(
    ruta_id="mm_-210000_6413500",
    mapp=k1,
    hash="a" * 64,
    x_min=e0,
    y_min=n0,
    x_max=e0 + 128.0,
    y_max=n0 + 128.0,
)
losare = VscFasad()
par = losare.validera_parametrar({{"azimutriktningar": 32, "fasad_steg_m": 3.0}})
losare.kor(
    LosarKontext(
        utmapp=ut,
        scenario=RutScenario(id="bas", nyckel="b" * 64, rutor=(r,)),
        parametrar=par,
        indata={{}},
        beroenden={{}},
        ruta=r,
    )
)
salla_vsc_fil(ut / "vsc.csv", tmp / "sall")
rss_raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
# macOS ger bytes, Linux ger KiB
rss_mib = rss_raw / (1024 * 1024) if rss_raw > 10_000_000 else rss_raw / 1024.0
print(f"PEAK_RSS_MIB={{rss_mib:.2f}}")
assert rss_mib < 900.0
""",
        encoding="utf-8",
    )
    res = subprocess.run(
        [sys.executable, str(probe)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert res.returncode == 0, res.stdout + "\n" + res.stderr
    assert "PEAK_RSS_MIB=" in res.stdout
    # Kontrollera också att VscFasad-importen var aktiv
    assert VscFasad.namn == "dagsljus.vsc_fasad"
    sall_manifest = json.loads((tmp_path / "sall" / "run.json").read_text(encoding="utf-8"))
    assert sall_manifest["metodstatus"] == "skiss"


def test_planerarfigurer_genererar_tre_distinkta_dagsljusfigurer(tmp_path: Path) -> None:
    """Verifierar planerarfigurer-delen av F8 (planvy BRE, våningsmatris, 2×2 skuggmask)."""
    from floden_mcp.karna_api import FlodenTjanst
    from markmodell.byggnadsregister import ByggnadsPost
    from rapport.skissrapport import RapportTjanst
    from tests.e2e._stod import REPO_ROT, skriv_syntetisk_k1_v2_ruta
    from tests.e2e.test_e2e_dagsljus_fasad import _registrera_dagsljus_projekt_i_app
    from webb.api import FlodenApiApp

    ox, oy = -210000.0, 6413500.0
    hus = ByggnadsPost(
        byggnad_id="h_fig",
        polygon=(
            (ox + 10.0, oy + 10.0),
            (ox + 22.0, oy + 10.0),
            (ox + 22.0, oy + 22.0),
            (ox + 10.0, oy + 22.0),
        ),
        hal=(),
        takhojd_rh2000=19.0,
        markhojd_rh2000=10.0,
        hojd_m=9.0,
        kalla="m3_test",
    )
    k1_rot = tmp_path / "k1_src"
    skriv_syntetisk_k1_v2_ruta(
        k1_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus,),
    )
    fdir = tmp_path / "fragor"
    fdir.mkdir()
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[fdir],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "kor",
        kartverktygsmapp=tmp_path / "kv",
        datamappar=[tmp_path],
        rapportmapp=tmp_path / "rap",
        geomapp=tmp_path / "geo",
        projektmapp=tmp_path / "proj",
    )
    try:
        k1_lagrad = _registrera_dagsljus_projekt_i_app(app, k1_rot, projekt_id="m3-fig-proj")
        (fdir / "m3-fig.toml").write_text(
            'kontrakt = "K20/v1"\n'
            'fraga_id = "m3-fig"\n'
            'beskrivning = "M3 tre dagsljusfigurer"\n\n'
            f'[scenarier.bas]\nbas = "{k1_lagrad.as_posix()}"\n\n'
            '[[analyser]]\nid = "sol"\nlosare = "dagsljus.soltimmar_mark"\n'
            'parametrar = { datum = ["2026-03-20"], steg_min = 30, azimutriktningar = 32, '
            'hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
            '[[analyser]]\nid = "skugga"\nlosare = "dagsljus.skuggmask_vid_klockslag"\n'
            'parametrar = { datum = "2026-03-20", klockslag = [9.0, 12.0, 15.0, 18.0], '
            'azimutriktningar = 32, hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
            '[[analyser]]\nid = "vsc"\nlosare = "dagsljus.vsc_fasad"\n'
            'parametrar = { halvplansriktningar = 16, azimutriktningar = 32, fasad_steg_m = 6.0, '
            'vaningshojd_m = 3.0, hojd_over_golv_m = 1.5, hojd_max_m = 25.0, '
            'h_min_grader = 10.0 }\n',
            encoding="utf-8",
        )
        tjanst = FlodenTjanst(app, rot=REPO_ROT, mcp_mapp=tmp_path / "mcp")
        rt = RapportTjanst(tjanst, lokala_forval={})
        kor = tjanst.kor(projekt=None, fraga="m3-fig")
        kid = str(kor["korningar"][0]["korning_id"])
        tjanst.vanta([kid], tidsgrans_s=60.0)
        r = rt.skapa(projekt="m3-fig-proj", amne="dagsljus", korningar=[kid], ai_stod=False)
        pf = rt.planerarfigurer(r, skriv_filer=True)
        assert len(pf.dagsljusfigurer) == 3
        rmapp = rt.arkiv.rapportmapp(r.rapport_id)
        png_filer = sorted((rmapp / "kartor").glob("*.png"))
        vsc_kand = [p for p in png_filer if any(k in p.name.lower() for k in ("vsc", "fasad"))]
        matris_kand = [
            p for p in png_filer if any(k in p.name.lower() for k in ("vaning", "matris", "profil"))
        ]
        skugga_kand = [
            p
            for p in png_filer
            if any(k in p.name.lower() for k in ("skugga", "skuggmask", "klockslag"))
        ]
        assert any(
            len({pv, pm, ps}) == 3
            for pv in vsc_kand
            for pm in matris_kand
            for ps in skugga_kand
        )
        for png in png_filer:
            with Image.open(png) as im:
                assert im.width >= 200 and im.height >= 200
                assert np.asarray(im.convert("RGB")).std() > 1.0
    finally:
        app.stang()

