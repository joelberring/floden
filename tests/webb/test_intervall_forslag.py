"""Tester för monoton intervallanalys på ritade förslag (`efter`) för vatten (K40) och SVF (K41)."""

from __future__ import annotations

import json
import resource
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from testsvit.k1_io import skriv_geotiff
from webb.api import FlodenApiApp
from webb.kartverktyg import FORMAT as KARTVERKTYG_FORMAT
from webb.projekt import PROJEKT_ID

_REPO_ROT = Path(__file__).resolve().parents[2]


def _rss_mb() -> float:
    raw = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return raw / (1024.0 * 1024.0) if sys.platform == "darwin" else raw / 1024.0


def _skriv_k1_v2_demokvarter(
    rot: Path,
    *,
    terrang: np.ndarray,
    byggnader: list[ByggnadsPost],
    markslag: np.ndarray | None = None,
    osakerhet: np.ndarray | None = None,
    dx: float = 2.0,
    x_min: float = 150000.0,
    y_max: float = 6580060.0,
) -> Path:
    from markmodell.hinder_oppningar import brann_in_byggnader
    from markmodell.rutnat import Ruta

    ruta_mapp = rot / "vatten" / "bas" / "mm_150000_6580000"
    ruta_mapp.mkdir(parents=True, exist_ok=True)
    h, b = terrang.shape
    terr_f32 = np.asarray(terrang, dtype=np.float32)
    slag = (
        np.asarray(markslag, dtype=np.uint8)
        if markslag is not None
        else np.ones((h, b), dtype=np.uint8)
    )
    osak = (
        np.asarray(osakerhet, dtype=np.float32)
        if osakerhet is not None
        else np.full((h, b), 0.05, dtype=np.float32)
    )
    ruta_obj = Ruta(
        e_min_m=x_min,
        n_min_m=y_max - h * dx,
        storlek_m=b * dx,
        overlapp_m=0.0,
        upplosning_m=dx,
    )
    mark_z, mark_slag = brann_in_byggnader(
        np.where(np.isfinite(terr_f32), terr_f32, np.float32(0.0)),
        slag,
        ruta_obj,
        [p.till_byggnad() for p in byggnader],
    )
    mark_z = np.where(np.isfinite(terr_f32), mark_z, terr_f32)
    skriv_geotiff(ruta_mapp / "terrang.tif", terr_f32, x_min=x_min, y_max=y_max, pixelstorlek=dx)
    skriv_geotiff(ruta_mapp / "mark.tif", mark_z, x_min=x_min, y_max=y_max, pixelstorlek=dx)
    skriv_geotiff(ruta_mapp / "markslag.tif", mark_slag, x_min=x_min, y_max=y_max, pixelstorlek=dx)
    skriv_geotiff(ruta_mapp / "osakerhet.tif", osak, x_min=x_min, y_max=y_max, pixelstorlek=dx)
    skriv_byggnader_gpkg(
        ruta_mapp / "byggnader.gpkg",
        byggnader,
        bbox_fallback=(x_min, y_max - h * dx, x_min + b * dx, y_max),
    )
    (ruta_mapp / "recept.json").write_text(
        json.dumps({"ruta_id": ruta_mapp.name, "overlapp_m": 0.0}, indent=2) + "\n",
        encoding="utf-8",
    )
    return ruta_mapp


def _skapa_app(tmp_path: Path, demomapp: Path | None = None) -> FlodenApiApp:
    app = FlodenApiApp(
        testsvit_rot=_REPO_ROT / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    if demomapp is not None:
        app.fragor.demomapp = demomapp
    return app


def _spara_scenario(
    app: FlodenApiApp,
    slug: str,
    *,
    andringar: list[dict[str, Any]] | None = None,
    ritlager: dict[str, Any] | None = None,
) -> Path:
    fil = app.kartverktyg._fil(PROJEKT_ID, slug)  # noqa: SLF001 - testfixtur
    fil.parent.mkdir(parents=True, exist_ok=True)
    dok: dict[str, Any] = {
        "format": KARTVERKTYG_FORMAT,
        "projekt": PROJEKT_ID,
        "namn": slug,
        "slug": slug,
        "andringar": andringar or [],
    }
    if ritlager is not None:
        dok["ritlager"] = ritlager
    fil.write_text(json.dumps(dok, indent=2, ensure_ascii=False), encoding="utf-8")
    return fil


def _post(
    app: FlodenApiApp, sokvag: str, payload: dict[str, Any]
) -> tuple[int, bytes, dict[str, Any]]:
    status, _, kropp = app.hantera_forfragan(
        "POST", sokvag, json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )
    return status, kropp, json.loads(kropp.decode("utf-8"))


def test_scenario_none_ger_bitidentiskt_svar(tmp_path: Path) -> None:
    """`scenario` utelämnad eller `null` ger bitidentiskt samma svar som baslinjen."""
    app = _skapa_app(tmp_path)

    st0, b0, d0 = _post(app, "/api/analys/svf-intervall", {"omrade_id": "A8_port_byggnad"})
    st1, b1, d1 = _post(
        app, "/api/analys/svf-intervall", {"omrade_id": "A8_port_byggnad", "scenario": None}
    )
    assert st0 == st1 == 200
    assert b0 == b1
    assert "scenario" not in d0 and "lage" not in d0 and "yttre_minkowski_skillnad" not in d0
    assert d0 == d1

    ws0, _, wd0 = _post(app, "/api/analys/intervall", {"omrade_id": "A1_enkel_sanka"})
    ws1, _, wd1 = _post(
        app, "/api/analys/intervall", {"omrade_id": "A1_enkel_sanka", "scenario": None}
    )
    assert ws0 == ws1 == 200
    assert "scenario" not in wd0 and "lage" not in wd0 and "yttre_minkowski_skillnad" not in wd0
    assert set(wd0) == set(wd1)
    for k in (
        "format",
        "omrade_id",
        "klimatfaktor_intervall",
        "initial_forlust_mm_intervall",
        "avtappning_mm_h_intervall",
        "antal_korningar",
        "antal_bifurkationsgrenar",
        "max_volymfel_rel",
        "sammanfattning",
        "noder",
    ):
        assert wd0[k] == wd1[k]


def test_byggnad_ny_sanker_svf_och_uppdaterar_vatten_och_entreer(tmp_path: Path) -> None:
    """Nytt ritat hus (`byggnad_ny`) i K9 sänker `svf_max_medel` och ändrar vatten + entréstatus."""
    terr = np.full((30, 30), 10.5, dtype=np.float32)
    terr[10:20, 10:20] = 9.0  # tydlig sänka i mitten
    terr[0, :] = 10.2  # lägre rand norrut så utlopp finns vid fyllning
    hus_bas = ByggnadsPost(
        byggnad_id="hus_bas",
        polygon=(
            (150004.0, 6580004.0),
            (150012.0, 6580004.0),
            (150012.0, 6580012.0),
            (150004.0, 6580012.0),
        ),
        markhojd_rh2000=10.5,
        takhojd_rh2000=18.5,
        hojd_m=8.0,
        kalla="bas",
    )
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=terr, byggnader=[hus_bas])
    app = _skapa_app(tmp_path, demomapp=demo)
    _spara_scenario(
        app,
        "nytt-hus",
        andringar=[
            {
                "typ": "byggnad_ny",
                "andring_id": "hus_ny_1",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [150022.0, 6580022.0],
                            [150036.0, 6580022.0],
                            [150036.0, 6580036.0],
                            [150022.0, 6580036.0],
                            [150022.0, 6580022.0],
                        ]
                    ],
                },
                "egenskaper": {
                    "hojd_m": 16.0,
                    "entre_punkt": [150021.0, 6580025.0],
                    "entre_rh2000": 9.05,
                },
            }
        ],
    )

    st_svf, _, svf = _post(
        app,
        "/api/analys/svf-intervall",
        {
            "omrade_id": PROJEKT_ID,
            "scenario": "nytt-hus",
            "osakerhet_byggnad_m": 1.0,
            "osakerhet_ny_byggnad_m": 0.25,
            "antal_riktningar": 8,
        },
    )
    assert st_svf == 200
    assert svf["scenario"] == "nytt-hus"
    assert svf["lage"] == "efter"
    assert svf["osakerhet_ny_byggnad_m"] == pytest.approx(0.25)
    assert svf["efter"]["svf_max_medel"] < svf["fore"]["svf_max_medel"]
    gem = svf["gemensam_oppen_mark"]
    assert gem["antal_nya_byggceller"] > 0
    assert gem["antal_rivna_byggceller"] == 0
    assert gem["efter_svf_max_medel"] < gem["fore_svf_max_medel"]
    ym_svf = svf["yttre_minkowski_skillnad"]
    assert ym_svf["ar_yttre_minkowski_grans"] is True
    assert ym_svf["garanterad_snave_monoton"] is False
    assert ym_svf["mask"] == "gemensam_oppen_mark"
    assert ym_svf["svf_medel_diff_min"] == pytest.approx(
        gem["efter_svf_min_medel"] - gem["fore_svf_max_medel"]
    )
    assert ym_svf["svf_medel_diff_max"] == pytest.approx(
        gem["efter_svf_max_medel"] - gem["fore_svf_min_medel"]
    )

    st_v, _, vat = _post(
        app,
        "/api/analys/intervall",
        {"omrade_id": PROJEKT_ID, "scenario": "nytt-hus", "referensregn_mm": 120.0},
    )
    assert st_v == 200
    assert vat["scenario"] == "nytt-hus"
    assert vat["lage"] == "efter"
    ym_v = vat["yttre_minkowski_skillnad"]
    assert ym_v["ar_yttre_minkowski_grans"] is True
    assert ym_v["garanterad_snave_monoton"] is False
    assert ym_v["storsta_djup_diff_min_m"] == pytest.approx(
        vat["efter"]["sammanfattning"]["storsta_min_djup_m"]
        - vat["fore"]["sammanfattning"]["storsta_max_djup_m"]
    )
    assert ym_v["storsta_djup_diff_max_m"] == pytest.approx(
        vat["efter"]["sammanfattning"]["storsta_max_djup_m"]
        - vat["fore"]["sammanfattning"]["storsta_min_djup_m"]
    )
    assert "entreer" in vat and len(vat["entreer"]) == 1
    ep = vat["entreer"][0]
    assert ep["entre_id"] == "hus_ny_1"
    assert ep["max_maxdjup_m"] > 0.0
    assert ep["kan_overstiga_grans"] is True
    assert ep["yttre_minkowski_skillnad"]["ar_yttre_minkowski_grans"] is True
    assert ep["yttre_minkowski_skillnad"]["garanterad_snave_monoton"] is False


def test_byggnad_bort_hojer_svf_min_medel_pa_gemensam_oppen_mark(tmp_path: Path) -> None:
    """Rivet hus (`byggnad_bort`) i K9 höjer `svf_min_medel` på öppen mark och bevarar NaN."""
    terr = np.full((24, 24), 10.0, dtype=np.float32)
    terr[0:2, 0:2] = np.nan
    hus_bas = ByggnadsPost(
        byggnad_id="hus_riv",
        polygon=(
            (150016.0, 6580024.0),
            (150032.0, 6580024.0),
            (150032.0, 6580040.0),
            (150016.0, 6580040.0),
        ),
        markhojd_rh2000=10.0,
        takhojd_rh2000=24.0,
        hojd_m=14.0,
        kalla="bas",
    )
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=terr, byggnader=[hus_bas])
    app = _skapa_app(tmp_path, demomapp=demo)
    _spara_scenario(
        app,
        "riv-hus",
        andringar=[
            {
                "typ": "byggnad_bort",
                "andring_id": "riv_1",
                "geometri": None,
                "egenskaper": {"byggnads_id": "hus_riv"},
            }
        ],
    )

    st, _, data = _post(
        app,
        "/api/analys/svf-intervall",
        {"omrade_id": PROJEKT_ID, "scenario": "riv-hus", "antal_riktningar": 8},
    )
    assert st == 200
    assert data["lage"] == "efter"
    assert data["osaker_data"]["saknar_hojd_celler"] == 4
    gem = data["gemensam_oppen_mark"]
    assert gem["antal_rivna_byggceller"] > 0
    assert gem["antal_nya_byggceller"] == 0
    assert gem["efter_svf_min_medel"] > gem["fore_svf_min_medel"]
    assert data["svf_min_medel"] > data["fore"]["svf_min_medel"]


def test_k9_lag_troskel_uppdaterar_bifurkationsflaggor_pa_efter_graf(tmp_path: Path) -> None:
    """K9-ändring med låg sadeltröskel sätter `monoton_garanterad=False` på `efter_graf`."""
    # Två sänkor åtskilda av en hög rygg (11,5 m); lågt utlopp vid rad 0 (10,2 m)
    terr = np.full((24, 24), 11.5, dtype=np.float32)
    terr[4:10, 4:10] = 9.8
    terr[14:20, 4:10] = 9.7
    terr[0:4, 6:8] = 10.20  # norra sänkans primära utlopp till norra randen
    terr[20:24, 6:8] = 10.18  # södra sänkans eget randutlopp (oberoende väg till HAV)
    osak = np.full((24, 24), 0.15, dtype=np.float32)
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=terr, byggnader=[], osakerhet=osak, dx=2.0)
    app = _skapa_app(tmp_path, demomapp=demo)

    # Sänk sadeln mellan sänkorna (rad 10..14, kol 6..8 -> E=[150012,150016], N=[6580032,6580040])
    # från 11,5 m till 10,22 m — nästan lika högt som utloppet 10,20 m (instabil bifurkation!).
    _spara_scenario(
        app,
        "lag-troskel",
        andringar=[
            {
                "typ": "markhojd",
                "andring_id": "sank_sadel",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [150011.5, 6580031.5],
                            [150016.5, 6580031.5],
                            [150016.5, 6580040.5],
                            [150011.5, 6580040.5],
                            [150011.5, 6580031.5],
                        ]
                    ],
                },
                "egenskaper": {"niva_rh2000": 10.22},
            }
        ],
    )

    st, _, vat = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": PROJEKT_ID,
            "scenario": "lag-troskel",
            "k_sigma": 2.0,
            "referensregn_mm": 100.0,
        },
    )
    assert st == 200
    assert vat["fore"]["sammanfattning"]["antal_bifurkationspaverkade"] == 0
    assert vat["efter"]["sammanfattning"]["antal_bifurkationspaverkade"] > 0
    assert vat["antal_bifurkationsgrenar"] > vat["fore"]["antal_bifurkationsgrenar"]
    assert any(n["monoton_garanterad"] is False and n["bifurkationspaverkad"] for n in vat["noder"])


def test_okant_scenario_404_och_ogiltig_begaran_400_utan_tyst_fallback(tmp_path: Path) -> None:
    """Okänt scenario ger 404 och ogiltig indata/byggnads-id ger 400 (aldrig tyst fallback)."""
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=np.full((16, 16), 10.0, dtype=np.float32), byggnader=[])
    app = _skapa_app(tmp_path, demomapp=demo)

    for ep in ("/api/analys/intervall", "/api/analys/svf-intervall"):
        st_404, _, d_404 = _post(app, ep, {"omrade_id": PROJEKT_ID, "scenario": "finns-inte"})
        assert st_404 == 404, d_404

        st_tom, _, _ = _post(app, ep, {"omrade_id": PROJEKT_ID, "scenario": "  "})
        assert st_tom == 400

        st_typ, _, _ = _post(app, ep, {"omrade_id": PROJEKT_ID, "scenario": 123})
        assert st_typ == 400

        st_bort, _, _ = _post(
            app,
            ep,
            {
                "omrade_id": PROJEKT_ID,
                "andringar": [
                    {
                        "typ": "byggnad_bort",
                        "andring_id": "x1",
                        "geometri": None,
                        "egenskaper": {"byggnads_id": "okand_byggnad"},
                    }
                ],
            },
        )
        assert st_bort == 400

        # K1 v1 testsvitsområde ska ge 400 på K1 v2-geometrityper
        st_v1, _, _ = _post(
            app,
            ep,
            {
                "omrade_id": "A1_enkel_sanka",
                "andringar": [
                    {
                        "typ": "byggnad_bort",
                        "andring_id": "x2",
                        "geometri": None,
                        "egenskaper": {"byggnads_id": "nagon"},
                    }
                ],
            },
        )
        assert st_v1 == 400

    st_neg, _, _ = _post(
        app,
        "/api/analys/svf-intervall",
        {"omrade_id": PROJEKT_ID, "osakerhet_ny_byggnad_m": -0.5},
    )
    assert st_neg == 400


def test_inline_ritlager_skrivskyddat_och_cx23_prestanda(tmp_path: Path) -> None:
    """Inline `ritlager` körs rent i minnet (0 diskskrivningar) inom CX23-budget."""
    terr = np.full((30, 30), 10.0, dtype=np.float32)
    terr[12:18, 12:18] = 9.2
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=terr, byggnader=[])
    app = _skapa_app(tmp_path, demomapp=demo)
    kv_rot = tmp_path / "kartverktyg"
    filer_fore = sorted(p.relative_to(tmp_path).as_posix() for p in demo.rglob("*") if p.is_file())
    kv_fore = (
        sorted(p.relative_to(tmp_path).as_posix() for p in kv_rot.rglob("*") if p.is_file())
        if kv_rot.exists()
        else []
    )

    ritlager = {
        "kontrakt": "floden-ritlager/v1",
        "lager": [
            {
                "lager_id": "byggnad",
                "namn": "Byggnad",
                "roll": "byggnad",
                "geometri": "polygon",
                "kalla": "ritat",
                "dataklass": "oppen",
            }
        ],
        "objekt": [
            {
                "objekt_id": "inline_hus_1",
                "lager_id": "byggnad",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [150010.0, 6580010.0],
                            [150020.0, 6580010.0],
                            [150020.0, 6580020.0],
                            [150010.0, 6580020.0],
                            [150010.0, 6580010.0],
                        ]
                    ],
                },
                "egenskaper": {"hojd_m": 12.0},
            }
        ],
    }

    rss_fore = _rss_mb()
    var_tracemalloc = tracemalloc.is_tracing()
    if not var_tracemalloc:
        tracemalloc.start()
    else:
        tracemalloc.reset_peak()
    try:
        t0 = time.perf_counter()
        st_v, _, d_v = _post(
            app, "/api/analys/intervall", {"omrade_id": PROJEKT_ID, "ritlager": ritlager}
        )
        st_s, _, d_s = _post(
            app,
            "/api/analys/svf-intervall",
            {"omrade_id": PROJEKT_ID, "ritlager": ritlager, "antal_riktningar": 8},
        )
        tid_s = time.perf_counter() - t0
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        if not var_tracemalloc:
            tracemalloc.stop()
    rss_delta = _rss_mb() - rss_fore
    peak_mb = peak_bytes / (1024.0 * 1024.0)

    assert st_v == 200 and d_v["lage"] == "efter" and d_v["scenario"] is None
    assert (
        st_s == 200
        and d_s["lage"] == "efter"
        and d_s["gemensam_oppen_mark"]["antal_nya_byggceller"] > 0
    )
    assert tid_s < 5.0
    assert rss_delta < 2200.0
    assert peak_mb < 2200.0
    filer_efter = sorted(p.relative_to(tmp_path).as_posix() for p in demo.rglob("*") if p.is_file())
    kv_efter = (
        sorted(p.relative_to(tmp_path).as_posix() for p in kv_rot.rglob("*") if p.is_file())
        if kv_rot.exists()
        else []
    )
    assert filer_fore == filer_efter
    assert kv_fore == kv_efter


def test_ogiltig_byggnad_ny_payload_ger_400_inte_500(tmp_path: Path) -> None:
    """Gap 3: felaktiga `vaningar`/koordinater/`entre_punkt` i `byggnad_ny` ger HTTP 400."""
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=np.full((16, 16), 10.0, dtype=np.float32), byggnader=[])
    app = _skapa_app(tmp_path, demomapp=demo)

    giltig_poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [150008.0, 6580008.0],
                [150016.0, 6580008.0],
                [150016.0, 6580016.0],
                [150008.0, 6580016.0],
                [150008.0, 6580008.0],
            ]
        ],
    }
    ogiltiga_fall = [
        {
            "typ": "byggnad_ny",
            "andring_id": "bad_van_str",
            "geometri": giltig_poly,
            "egenskaper": {"hojd_m": 10.0, "vaningar": "tre"},
        },
        {
            "typ": "byggnad_ny",
            "andring_id": "bad_van_bool",
            "geometri": giltig_poly,
            "egenskaper": {"hojd_m": 10.0, "vaningar": True},
        },
        {
            "typ": "byggnad_ny",
            "andring_id": "bad_van_noll",
            "geometri": giltig_poly,
            "egenskaper": {"hojd_m": 10.0, "vaningar": 0},
        },
        {
            "typ": "byggnad_ny",
            "andring_id": "bad_coord_str",
            "geometri": {
                "type": "Polygon",
                "coordinates": [
                    [
                        ["x", 6580010.0],
                        [150020.0, 6580010.0],
                        [150020.0, 6580020.0],
                        [150010.0, 6580020.0],
                    ]
                ],
            },
            "egenskaper": {"hojd_m": 10.0},
        },
        {
            "typ": "byggnad_ny",
            "andring_id": "bad_coord_kort",
            "geometri": {
                "type": "Polygon",
                "coordinates": [[[150010.0], [150020.0, 6580010.0], [150020.0, 6580020.0]]],
            },
            "egenskaper": {"hojd_m": 10.0},
        },
        {
            "typ": "byggnad_ny",
            "andring_id": "bad_entre",
            "geometri": giltig_poly,
            "egenskaper": {"hojd_m": 10.0, "entre_punkt": "inte-en-punkt"},
        },
    ]

    for ep in ("/api/analys/svf-intervall", "/api/analys/intervall"):
        for andr in ogiltiga_fall:
            st, _, svar = _post(app, ep, {"omrade_id": PROJEKT_ID, "andringar": [andr]})
            assert st == 400, (ep, andr["andring_id"], st, svar)


def test_sparat_scenario_med_tom_andringar_och_ritlager_anvander_ritlager(tmp_path: Path) -> None:
    """Gap 4: sparat scenario med `andringar: []` och `ritlager` använder `ritlager`."""
    terr = np.full((24, 24), 10.0, dtype=np.float32)
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=terr, byggnader=[])
    app = _skapa_app(tmp_path, demomapp=demo)

    ritlager = {
        "kontrakt": "floden-ritlager/v1",
        "lager": [
            {
                "lager_id": "byggnad",
                "namn": "Byggnad",
                "roll": "byggnad",
                "geometri": "polygon",
                "kalla": "ritat",
                "dataklass": "oppen",
            }
        ],
        "objekt": [
            {
                "objekt_id": "rit_hus_tom_andr",
                "lager_id": "byggnad",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [150016.0, 6580016.0],
                            [150032.0, 6580016.0],
                            [150032.0, 6580032.0],
                            [150016.0, 6580032.0],
                            [150016.0, 6580016.0],
                        ]
                    ],
                },
                "egenskaper": {"hojd_m": 15.0},
            }
        ],
    }
    _spara_scenario(app, "rit-tom-andr", andringar=[], ritlager=ritlager)

    st_s, _, d_s = _post(
        app,
        "/api/analys/svf-intervall",
        {"omrade_id": PROJEKT_ID, "scenario": "rit-tom-andr", "antal_riktningar": 8},
    )
    assert st_s == 200
    assert d_s["gemensam_oppen_mark"]["antal_nya_byggceller"] > 0
    assert (
        d_s["gemensam_oppen_mark"]["efter_svf_max_medel"]
        < d_s["gemensam_oppen_mark"]["fore_svf_max_medel"]
    )


def test_dubbelt_entre_id_avvisas_med_400(tmp_path: Path) -> None:
    """Gap 5: dubbla `entre_id` i `POST /api/analys/intervall` ger HTTP 400."""
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=np.full((24, 24), 10.0, dtype=np.float32), byggnader=[])
    app = _skapa_app(tmp_path, demomapp=demo)

    st, _, d = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": PROJEKT_ID,
            "entreer": [
                {"entre_id": "dup", "e_m": 150018.0, "n_m": 6580020.0},
                {"entre_id": "dup", "e_m": 150030.0, "n_m": 6580010.0},
            ],
        },
    )
    assert st == 400
    assert "dup" in d.get("fel", "")

    st_koll, _, d_koll = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": PROJEKT_ID,
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "hus_e",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [150008.0, 6580008.0],
                                [150016.0, 6580008.0],
                                [150016.0, 6580016.0],
                                [150008.0, 6580016.0],
                                [150008.0, 6580008.0],
                            ]
                        ],
                    },
                    "egenskaper": {"hojd_m": 10.0, "entre_punkt": [150007.0, 6580012.0]},
                }
            ],
            "entreer": [{"entre_id": "hus_e", "e_m": 150020.0, "n_m": 6580020.0}],
        },
    )
    assert st_koll == 400
    assert "hus_e" in d_koll.get("fel", "")


def test_byggnad_bort_ogiltigt_markslag_ger_http_400(tmp_path: Path) -> None:
    """Gap 1: `byggnad_bort` med ogiltigt `markslag` ger HTTP 400 (ej `OverflowError` 500)."""
    hus = ByggnadsPost(
        byggnad_id="hus_bas",
        polygon=(
            (150012.0, 6580012.0),
            (150022.0, 6580012.0),
            (150022.0, 6580022.0),
            (150012.0, 6580022.0),
        ),
        hal=(),
        takhojd_rh2000=18.0,
        markhojd_rh2000=10.0,
        hojd_m=8.0,
        kalla="test",
    )
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(
        demo, terrang=np.full((24, 24), 10.0, dtype=np.float32), byggnader=[hus]
    )
    app = _skapa_app(tmp_path, demomapp=demo)

    ogiltiga = (999, -1, 256, 9, 1e30, float("nan"), float("inf"), True, False, 1.5, "x", "1")
    for ep in ("/api/analys/intervall", "/api/analys/svf-intervall"):
        for ogiltig in ogiltiga:
            st, _, svar = _post(
                app,
                ep,
                {
                    "omrade_id": PROJEKT_ID,
                    "andringar": [
                        {
                            "typ": "byggnad_bort",
                            "andring_id": "riv1",
                            "egenskaper": {"byggnads_id": "hus_bas", "markslag": ogiltig},
                        }
                    ],
                },
            )
            assert st == 400, (ep, ogiltig, st, svar)

    st_ok, _, _ = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": PROJEKT_ID,
            "andringar": [
                {
                    "typ": "byggnad_bort",
                    "andring_id": "riv_ok",
                    "egenskaper": {"byggnads_id": "hus_bas", "markslag": 4},
                }
            ],
        },
    )
    assert st_ok == 200


def test_inline_lapp_byggnader_ogiltiga_polygonkoordinater_ger_http_400(tmp_path: Path) -> None:
    """Gap 2: trasiga koordinater i inline `lapp.byggnader` ger HTTP 400 (aldrig HTTP 500)."""
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=np.full((24, 24), 10.0, dtype=np.float32), byggnader=[])
    app = _skapa_app(tmp_path, demomapp=demo)

    trasiga_byggnader: list[dict[str, Any]] = [
        {
            "polygon": [["x", 1], [150010.0, 6580010.0], [150010.0, 6580020.0]],
            "entre_rh2000": 10.0,
            "hinderhojd_m": 10.0,
        },
        {"polygon": [[]], "entre_rh2000": 10.0, "hinderhojd_m": 10.0},
        {"polygon": [[150000.0]], "entre_rh2000": 10.0, "hinderhojd_m": 10.0},
        {
            "polygon": [[True, 6580000.0], [150010.0, 6580010.0], [150010.0, 6580020.0]],
            "entre_rh2000": 10.0,
            "hinderhojd_m": 10.0,
        },
        {
            "polygon": [[150000.0, float("nan")], [150010.0, 6580010.0], [150010.0, 6580020.0]],
            "entre_rh2000": 10.0,
            "hinderhojd_m": 10.0,
        },
        {
            "polygon": [[150000.0, float("inf")], [150010.0, 6580010.0], [150010.0, 6580020.0]],
            "entre_rh2000": 10.0,
            "hinderhojd_m": 10.0,
        },
        {"polygon": [123, "xy"], "entre_rh2000": 10.0, "hinderhojd_m": 10.0},
        {
            "polygon": [
                [150000.0, 6580000.0, 5.0],
                [150010.0, 6580010.0, 5.0],
                [150010.0, 6580020.0, 5.0],
            ],
            "entre_rh2000": 10.0,
            "hinderhojd_m": 10.0,
        },
    ]

    for byggnad in trasiga_byggnader:
        st, _, svar = _post(
            app,
            "/api/analys/intervall",
            {"omrade_id": PROJEKT_ID, "lapp": {"byggnader": [byggnad]}},
        )
        assert st == 400, (byggnad, st, svar)


def test_tier5_inline_lapp_och_grann_entreer_ogiltiga_payloads_ger_400(tmp_path: Path) -> None:
    """Gap 3: ogiltiga HojdYta/LappGata/LappMagasin/LappMarkslag och grann_entreer ger HTTP 400."""
    demo = tmp_path / "varld"
    _skriv_k1_v2_demokvarter(demo, terrang=np.full((24, 24), 10.0, dtype=np.float32), byggnader=[])
    app = _skapa_app(tmp_path, demomapp=demo)

    tri = [[150004.0, 6580004.0], [150016.0, 6580004.0], [150004.0, 6580016.0]]
    lin = [[150004.0, 6580004.0], [150016.0, 6580016.0]]
    ogiltiga_lappar: list[dict[str, Any]] = [
        {"hojdytor": [{"polygon": [["x", 1], [1, 0], [0, 1]], "hojd_rh2000": 10.0}]},
        {"hojdytor": [{"polygon": [[None, 1], [1, 0], [0, 1]], "hojd_rh2000": 10.0}]},
        {"hojdytor": [{"polygon": [[True, 1], [1, 0], [0, 1]], "hojd_rh2000": 10.0}]},
        {"hojdytor": [{"polygon": [[float("nan"), 1], [1, 0], [0, 1]], "hojd_rh2000": 10.0}]},
        {"hojdytor": [{"polygon": tri, "hojd_rh2000": "abc"}]},
        {"hojdytor": [{"polygon": tri, "hojd_rh2000": True}]},
        {"hojdytor": [{"polygon": tri, "hojd_rh2000": 10.0, "markslag": "abc"}]},
        {"hojdytor": [{"polygon": tri, "hojd_rh2000": 10.0, "markslag": 1.5}]},
        {"hojdytor": [{"polygon": tri, "delta_m": "abc"}]},
        {"gator": [{"mittlinje": None}]},
        {"gator": [{"mittlinje": [["x", 1], [1, 1]]}]},
        {"gator": [{"mittlinje": lin, "profil_rh2000": ["x", 1]}]},
        {"gator": [{"mittlinje": lin, "profil_rh2000": 123}]},
        {"gator": [{"mittlinje": lin, "markslag_korbana": "abc"}]},
        {"magasin": [{"polygon": [["x", 1], [1, 0], [0, 1]], "volym_m3": 10.0}]},
        {"magasin": [{"polygon": tri, "volym_m3": "abc"}]},
        {"magasin": [{"polygon": tri, "volym_m3": True}]},
        {"magasin": [{"polygon": tri, "volym_m3": 10.0, "botten_rh2000": "abc"}]},
        {"markslag": [{"polygon": [["x", 1], [1, 0], [0, 1]], "markslag": 4}]},
        {"markslag": [{"polygon": tri, "markslag": "abc"}]},
        {"markslag": [{"polygon": tri, "markslag": True}]},
        {"markslag": [{"polygon": tri, "markslag": 4.5}]},
        {"hojdytor": "inte-en-lista"},
    ]

    for lapp_obj in ogiltiga_lappar:
        st_iv, _, sv_iv = _post(
            app, "/api/analys/intervall", {"omrade_id": PROJEKT_ID, "lapp": lapp_obj}
        )
        assert st_iv == 400, (lapp_obj, st_iv, sv_iv)

        st_kor, _, sv_kor = _post(
            app, "/api/kor", {"omrade_id": "A1_enkel_sanka", "lapp": lapp_obj}
        )
        assert st_kor == 400, (lapp_obj, st_kor, sv_kor)

    for bad_entreer in (
        [{"e_m": None, "n_m": 1.0}],
        [{"e_m": True, "n_m": 1.0}],
        [{"e_m": float("nan"), "n_m": 1.0}],
        [{"e_m": 150010.0, "n_m": 6580010.0, "gransdjup_m": "abc"}],
        [{"e_m": 150010.0, "n_m": 6580010.0, "gransdjup_m": -0.1}],
        "inte-en-lista",
    ):
        st_e, _, sv_e = _post(
            app,
            "/api/kor",
            {"omrade_id": "A1_enkel_sanka", "grann_entreer": bad_entreer},
        )
        assert st_e == 400, (bad_entreer, st_e, sv_e)
