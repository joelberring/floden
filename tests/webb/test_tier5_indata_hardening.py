"""Permanenta regressionstester för Tier 5 iteration 4 (Gaps 1–3: indata- och JSON-härdning)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from demovarld.varld import DemoVarld, bygg_ruta_vatten
from luft.kanslighet import kor_monoton_mkn_intervall
from luft.typer import LuftFel
from webb.api import FlodenApiApp
from webb.api_gemensamt import _json_svar
from webb.fel import FlodenWebbFel

REPO = Path(__file__).resolve().parents[2]
E0 = 150000.0
N0 = 6580000.0


def _strict_json_loads(raw_bytes: bytes) -> dict[str, Any]:
    """Tolkar JSON strikt enligt RFC 8259 (avvisar `NaN`, `Infinity`, `-Infinity`)."""

    def _forbjud_konstant(konstant: str) -> Any:
        raise AssertionError(f"Ogiltig RFC 8259 JSON-konstant i svar: {konstant!r}")

    parsed = json.loads(raw_bytes.decode("utf-8"), parse_constant=_forbjud_konstant)
    assert isinstance(parsed, dict)
    return parsed


def _skapa_app(tmp_path: Path) -> FlodenApiApp:
    return FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=tmp_path / "saknas.toml",
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )


def _skapa_demo_app(rot: Path) -> FlodenApiApp:
    varld = DemoVarld()
    bygg_ruta_vatten(varld, rot / "varld" / "vatten" / "bas")
    tom_testsvit = rot / "tom-testsvit"
    tom_testsvit.mkdir(exist_ok=True)
    app = FlodenApiApp(
        testsvit_rot=tom_testsvit,
        konfig_fil=REPO / "config.toml",
        fragemappar=[rot / "fragor"],
        cachemapp=rot / "cache",
        korningsmapp=rot / "korningar",
        kartverktygsmapp=rot / "kartverktyg",
        rapportmapp=rot / "rapporter",
    )
    app.fragor.demomapp = rot / "varld"
    return app


def _post(
    app: FlodenApiApp, sokvag: str, payload: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    status, _, raw = app.hantera_forfragan(
        "POST", sokvag, json.dumps(payload).encode("utf-8")
    )
    return status, _strict_json_loads(raw)


# --- Gap 1: _tolka_regnserie & _tolka_forluster ---


@pytest.mark.parametrize("endpoint", ["/api/kor", "/api/rapport"])
@pytest.mark.parametrize(
    "ogiltig_regn_eller_forlust",
    [
        {"aterkomsttid_ar": "abc"},
        {"aterkomsttid_ar": []},
        {"aterkomsttid_ar": True},
        {"aterkomsttid_ar": 10**400},
        {"aterkomsttid_ar": 100, "klimatfaktor": "abc"},
        {"aterkomsttid_ar": 100, "varaktighet_min": []},
        {"aterkomsttid_ar": 100, "regntyp": 123},
        {"intensitet_mm_h": "abc"},
        {"intensitet_mm_h": True},
        {"intensitet_mm_h": 10**400},
        {"varaktighet_s": "abc"},
        {"varaktighet_s": 10**400},
        {"regn_tid_s": ["a", "b"], "regn_intensitet_mm_h": [1, 2]},
        {"regn_tid_s": [0, 60], "regn_intensitet_mm_h": ["x", 2]},
        {"regn_tid_s": [0, 60], "regn_intensitet_mm_h": [True, 2]},
        {"regn_tid_s": [0, 10**400], "regn_intensitet_mm_h": [10, 10]},
        {"regn_tid_s": [60, 0], "regn_intensitet_mm_h": [10, 10]},
        {"regn_tid_s": [0, 60], "regn_intensitet_mm_h": [-5, 10]},
        {"jordart": "lera", "initial_mm": "abc"},
        {"jordart": "lera", "initial_mm": []},
        {"jordart": "lera", "initial_mm": True},
        {"jordart": "lera", "initial_mm": 10**400},
        {"jordart": "lera", "grundvatten": 123},
        {"jordart": "lera", "tjale": "ja"},
        {"forluster": {"jordart": "lera", "initial_mm": "abc"}},
        {"forluster": {"jordart": "lera", "initial_mm": []}},
        {"forluster": {"jordart": "lera", "initial_mm": 10**400}},
        {"forluster": {"jordart": "lera", "grundvatten": []}},
        {"forluster": {"jordart": "lera", "tjale": "sant"}},
    ],
)
def test_gap1_kor_och_rapport_avvisar_ogiltig_regn_och_forluster_med_400(
    tmp_path: Path,
    endpoint: str,
    ogiltig_regn_eller_forlust: dict[str, Any],
) -> None:
    app = _skapa_app(tmp_path)
    status, svar = _post(
        app,
        endpoint,
        {"omrade_id": "A1_enkel_sanka", **ogiltig_regn_eller_forlust},
    )
    assert status == 400, (endpoint, ogiltig_regn_eller_forlust, status, svar)
    assert isinstance(svar.get("fel"), str) and svar["fel"]


def test_gap1_rapport_avvisar_overflow_skyfall_troskel(tmp_path: Path) -> None:
    app = _skapa_app(tmp_path)
    status, svar = _post(
        app,
        "/api/rapport",
        {"omrade_id": "A1_enkel_sanka", "skyfall_troskel_m": 10**400},
    )
    assert status == 400, (status, svar)


# --- Gap 2: Strikta RFC 8259 JSON-svar & overflow-vakter ---


def test_gap2_json_svar_avvisar_nan_och_infinity() -> None:
    with pytest.raises(FlodenWebbFel) as exc_inf:
        _json_svar(200, {"x": float("inf")})
    assert exc_inf.value.status_kod == 422

    with pytest.raises(FlodenWebbFel) as exc_nan:
        _json_svar(200, {"x": float("nan")})
    assert exc_nan.value.status_kod == 422


def test_gap2_kor_monoton_mkn_intervall_avvisar_overflow() -> None:
    with pytest.raises(LuftFel):
        kor_monoton_mkn_intervall(np.full(24, 1e308, dtype=np.float64), 10.0)


@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        ("/api/analys/ekologi-atgarder", {"k": 1, "kandidater": {"a": [1e308, 1e308]}}),
        ("/api/analys/luft-atgarder", {"k": 1, "kandidater": {"a": [1e308, 1e308]}}),
        (
            "/api/analys/buller-skarmar",
            {"bas_niva_db": [1e308, 1e308], "skarm_reduktion_db": {"s1": [1e308, 1e308]}},
        ),
        (
            "/api/analys/luft-mkn",
            {"timvis_lokal_ug_m3": [1e308] * 24, "bakgrund_ug_m3": 10.0},
        ),
    ],
)
def test_gap2_analys_overflow_avvisas_utan_ogiltig_json(
    tmp_path: Path,
    endpoint: str,
    payload: dict[str, Any],
) -> None:
    app = _skapa_app(tmp_path)
    status, svar = _post(app, endpoint, payload)
    assert status == 400, (endpoint, status, svar)
    assert isinstance(svar.get("fel"), str) and svar["fel"]


# --- Gap 3: 10**400 OverflowError & bool på /api/risk ---


def test_gap3_risk_och_rutt_avvisar_bool_och_stora_heltal(tmp_path: Path) -> None:
    app = _skapa_app(tmp_path)
    for bad_risk in (
        {"omrade_id": "A1_enkel_sanka", "gransdjup_m": True},
        {"omrade_id": "A1_enkel_sanka", "gransdjup_m": 10**400},
        {"omrade_id": "A1_enkel_sanka", "gransdjup_m": 0.2, "max_aterkomsttid_ar": 10**400},
        {"omrade_id": "A1_enkel_sanka", "gransdjup_m": 0.2, "klimatfaktor": True},
        {"omrade_id": "A1_enkel_sanka", "gransdjup_m": 0.2, "aterkomsttider_ar": [10**400]},
    ):
        st, sv = _post(app, "/api/risk", bad_risk)
        assert st == 400, (bad_risk, st, sv)

    for bad_rutt in (
        {"omrade_id": "A1_enkel_sanka", "tillat_testvarden": True, "gransdjup_m": True},
        {"omrade_id": "A1_enkel_sanka", "tillat_testvarden": True, "gransdjup_m": 10**400},
        {
            "omrade_id": "A1_enkel_sanka",
            "tillat_testvarden": True,
            "gransdjup_m": 0.2,
            "tidshorisont_ar": 10**400,
        },
    ):
        st, sv = _post(app, "/api/rutt", bad_rutt)
        assert st == 400, (bad_rutt, st, sv)


@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        (
            "/api/analys/buller-skarmar",
            {"bas_niva_db": [10**400], "skarm_reduktion_db": {"s1": [5.0]}},
        ),
        (
            "/api/analys/buller-skarmar",
            {
                "bas_niva_db": [60.0],
                "skarm_reduktion_db": {"s1": [5.0]},
                "avstand_m": [10**400],
            },
        ),
        (
            "/api/analys/buller-skarmar",
            {
                "bas_niva_db": [60.0],
                "skarm_reduktion_db": {"s1": [5.0]},
                "avstand_m": [100.0],
                "dc_dz_intervall": [10**400, 0.05],
            },
        ),
        (
            "/api/analys/luft-mkn",
            {"timvis_lokal_ug_m3": [10**400] * 24, "bakgrund_ug_m3": 10.0},
        ),
        (
            "/api/analys/ekologi-atgarder",
            {"k": 1, "kandidater": {"a": [10**400]}},
        ),
        (
            "/api/analys/luft-atgarder",
            {"k": 1, "kandidater": {"a": [10**400]}},
        ),
        (
            "/api/analys/intervall",
            {
                "omrade_id": "A1_enkel_sanka",
                "klimatfaktor_intervall": [10**400, 10**400],
            },
        ),
        (
            "/api/analys/intervall",
            {
                "omrade_id": "A1_enkel_sanka",
                "entreer": [{"e_m": 10**400, "n_m": 1.0}],
            },
        ),
        (
            "/api/analys/intervall",
            {
                "omrade_id": "A1_enkel_sanka",
                "lapp": {
                    "hojdytor": [
                        {
                            "polygon": [[0, 0], [10, 0], [0, 10]],
                            "hojd_rh2000": 10**400,
                        }
                    ]
                },
            },
        ),
    ],
)
def test_gap3_analys_endpoints_avvisar_stora_json_heltal_med_400(
    tmp_path: Path,
    endpoint: str,
    payload: dict[str, Any],
) -> None:
    app = _skapa_app(tmp_path)
    status, svar = _post(app, endpoint, payload)
    assert status == 400, (endpoint, payload, status, svar)


def test_gap3_demo_projekt_endpoints_avvisar_stora_json_heltal_med_400(tmp_path: Path) -> None:
    app = _skapa_demo_app(tmp_path)

    # 1. /api/analys/intervall med byggnad_ny entre_punkt = [10**400, ...]
    st_iv, sv_iv = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": "demokvarteret",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "ny_b1",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [E0 + 20.0, N0 + 20.0],
                                [E0 + 35.0, N0 + 20.0],
                                [E0 + 35.0, N0 + 35.0],
                                [E0 + 20.0, N0 + 20.0],
                            ]
                        ],
                    },
                    "egenskaper": {
                        "hojd_m": 10.0,
                        "entre_punkt": [10**400, N0 + 25.0],
                    },
                }
            ],
        },
    )
    assert st_iv == 400, (st_iv, sv_iv)

    # 2. /api/analys/gyf med vaningar = 10**400, markslag = 10**400 och kod = 10**400
    poly_gyf = {
        "type": "Polygon",
        "coordinates": [
            [
                [E0 + 20.0, N0 + 20.0],
                [E0 + 35.0, N0 + 20.0],
                [E0 + 35.0, N0 + 35.0],
                [E0 + 20.0, N0 + 20.0],
            ]
        ],
    }
    for eg_fel in (
        {
            "typ": "byggnad_ny",
            "andring_id": "g1",
            "geometri": poly_gyf,
            "egenskaper": {"hojd_m": 8.0, "vaningar": 10**400},
        },
        {
            "typ": "markhojd",
            "andring_id": "g2",
            "geometri": poly_gyf,
            "egenskaper": {"markslag": 10**400},
        },
        {
            "typ": "markslag",
            "andring_id": "g3",
            "geometri": poly_gyf,
            "egenskaper": {"kod": 10**400},
        },
    ):
        st_gyf, sv_gyf = _post(
            app,
            "/api/analys/gyf",
            {"omrade_id": "demokvarteret", "andringar": [eg_fel]},
        )
        assert st_gyf == 400, (eg_fel, st_gyf, sv_gyf)

    # 3. /api/analys/varmestress med t_luft_c = 10**400
    st_vs, sv_vs = _post(
        app,
        "/api/analys/varmestress",
        {"omrade_id": "demokvarteret", "t_luft_c": 10**400},
    )
    assert st_vs == 400, (st_vs, sv_vs)

    # 4. /api/analys/luft_skiss med adt_fordon_dygn = 10**400
    st_ls, sv_ls = _post(
        app,
        "/api/analys/luft_skiss",
        {"omrade_id": "demokvarteret", "adt_fordon_dygn": 10**400},
    )
    assert st_ls == 400, (st_ls, sv_ls)

    # 5. /api/analys/buller med adt_fordon_dygn = 10**400
    st_bu, sv_bu = _post(
        app,
        "/api/analys/buller",
        {
            "omrade_id": "demokvarteret",
            "vagsegment": [
                {
                    "koordinater": [[E0 + 10.0, N0 + 10.0], [E0 + 40.0, N0 + 10.0]],
                    "adt_fordon_dygn": 10**400,
                    "hastighet_km_h": 50,
                    "andel_tung_pct": 5,
                }
            ],
        },
    )
    assert st_bu == 400, (st_bu, sv_bu)

    # 6. /api/projekt/demokvarteret/cad/importera med ursprung_e_m = 10**400
    st_cad, sv_cad = _post(
        app,
        "/api/projekt/demokvarteret/cad/importera",
        {"filnamn": "test.dxf", "innehall_text": "0\nEOF\n", "ursprung_e_m": 10**400},
    )
    assert st_cad == 400, (st_cad, sv_cad)

    # 7. /api/projekt/demokvarteret/rapporter med skyfall_troskel_m = 10**400
    st_rap, sv_rap = _post(
        app,
        "/api/projekt/demokvarteret/rapporter",
        {"amne": "skyfall", "skyfall_troskel_m": 10**400},
    )
    assert st_rap == 400, (st_rap, sv_rap)


# --- Reviewer 4 Findings 1–4: K9-geometri 10**400 & /api/rapport 1e308 ---


def test_finding1_gyf_och_varmestress_avvisar_stora_koordinater_med_400(tmp_path: Path) -> None:
    app = _skapa_demo_app(tmp_path)
    bad_poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [10**400, N0],
                [E0 + 10.0, N0],
                [E0 + 10.0, N0 + 10.0],
                [10**400, N0],
            ]
        ],
    }
    bad_hole_poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [E0 + 20.0, N0 + 20.0],
                [E0 + 35.0, N0 + 20.0],
                [E0 + 35.0, N0 + 35.0],
                [E0 + 20.0, N0 + 20.0],
            ],
            [
                [10**400, N0 + 22.0],
                [E0 + 28.0, N0 + 22.0],
                [E0 + 28.0, N0 + 28.0],
                [10**400, N0 + 22.0],
            ],
        ],
    }

    for andring in (
        {
            "typ": "byggnad_ny",
            "andring_id": "f1_b1",
            "geometri": bad_poly,
            "egenskaper": {"hojd_m": 9.0},
        },
        {
            "typ": "byggnad_ny",
            "andring_id": "f1_b_hole",
            "geometri": bad_hole_poly,
            "egenskaper": {"hojd_m": 9.0},
        },
        {
            "typ": "markhojd",
            "andring_id": "f1_mh",
            "geometri": bad_poly,
            "egenskaper": {"niva_rh2000": 12.0},
        },
        {
            "typ": "markslag",
            "andring_id": "f1_ms",
            "geometri": bad_poly,
            "egenskaper": {"kod": 4},
        },
        {
            "typ": "magasin",
            "andring_id": "f1_mag",
            "geometri": bad_poly,
            "egenskaper": {"volym_m3": 50.0},
        },
        {
            "typ": "vegetation",
            "andring_id": "f1_veg",
            "geometri": bad_poly,
            "egenskaper": {"hojd_m": 6.0},
        },
    ):
        st_gyf, sv_gyf = _post(
            app,
            "/api/analys/gyf",
            {"omrade_id": "demokvarteret", "andringar": [andring]},
        )
        assert st_gyf == 400, (andring["typ"], st_gyf, sv_gyf)
        assert isinstance(sv_gyf.get("fel"), str) and sv_gyf["fel"]

    for endpoint in ("/api/analys/varmestress",):
        for andring in (
            {
                "typ": "byggnad_ny",
                "andring_id": "f1_vs_b",
                "geometri": bad_poly,
                "egenskaper": {"hojd_m": 9.0},
            },
            {
                "typ": "markhojd",
                "andring_id": "f1_vs_m",
                "geometri": bad_poly,
                "egenskaper": {"niva_rh2000": 12.0},
            },
        ):
            st_vs, sv_vs = _post(
                app,
                endpoint,
                {"omrade_id": "demokvarteret", "andringar": [andring]},
            )
            assert st_vs == 400, (andring["typ"], st_vs, sv_vs)
            assert isinstance(sv_vs.get("fel"), str) and sv_vs["fel"]

    # Överlappande 1e308-polygon får aldrig ge HTTP 500 i floor/ceil-indexering
    huge_poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [-1e308, -1e308],
                [1e308, -1e308],
                [1e308, 1e308],
                [-1e308, 1e308],
                [-1e308, -1e308],
            ]
        ],
    }
    st_huge, _sv_huge = _post(
        app,
        "/api/analys/gyf",
        {
            "omrade_id": "demokvarteret",
            "andringar": [
                {
                    "typ": "markslag",
                    "andring_id": "f1_huge",
                    "geometri": huge_poly,
                    "egenskaper": {"kod": 4},
                }
            ],
        },
    )
    assert st_huge in (200, 400), st_huge

    # luft_skiss: 10**400 i koordinater även när langd_m ges -> HTTP 400
    st_ls, sv_ls = _post(
        app,
        "/api/analys/luft_skiss",
        {
            "omrade_id": "demokvarteret",
            "vagsegment": [
                {
                    "adt_fordon_dygn": 5000,
                    "hastighet_km_h": 50,
                    "andel_tung_pct": 5,
                    "langd_m": 100.0,
                    "koordinater": [[10**400, N0], [E0 + 40.0, N0]],
                }
            ],
        },
    )
    assert st_ls == 400, (st_ls, sv_ls)


def test_finding2_intervall_och_svf_intervall_avvisar_stora_koordinater_i_byggnad_ny(
    tmp_path: Path,
) -> None:
    app = _skapa_demo_app(tmp_path)
    payload = {
        "omrade_id": "demokvarteret",
        "andringar": [
            {
                "typ": "byggnad_ny",
                "andring_id": "f2_b1",
                "geometri": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [10**400, N0],
                            [E0 + 10.0, N0],
                            [E0 + 10.0, N0 + 10.0],
                            [10**400, N0],
                        ]
                    ],
                },
                "egenskaper": {"hojd_m": 9.0},
            }
        ],
    }
    for endpoint in ("/api/analys/intervall", "/api/analys/svf-intervall"):
        status, svar = _post(app, endpoint, payload)
        assert status == 400, (endpoint, status, svar)
        assert isinstance(svar.get("fel"), str) and svar["fel"]


def test_finding3_intervall_avvisar_stora_tal_i_k9_till_k1(tmp_path: Path) -> None:
    app = _skapa_demo_app(tmp_path)
    ok_poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [E0 + 20.0, N0 + 20.0],
                [E0 + 35.0, N0 + 20.0],
                [E0 + 35.0, N0 + 35.0],
                [E0 + 20.0, N0 + 20.0],
            ]
        ],
    }
    bad_poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [10**400, N0 + 20.0],
                [E0 + 35.0, N0 + 20.0],
                [E0 + 35.0, N0 + 35.0],
                [10**400, N0 + 20.0],
            ]
        ],
    }
    bad_line = {
        "type": "LineString",
        "coordinates": [[10**400, N0 + 20.0], [E0 + 35.0, N0 + 20.0]],
    }
    for andring in (
        {
            "typ": "markhojd",
            "andring_id": "f3_niva",
            "geometri": ok_poly,
            "egenskaper": {"niva_rh2000": 10**400},
        },
        {
            "typ": "markhojd",
            "andring_id": "f3_delta",
            "geometri": ok_poly,
            "egenskaper": {"delta_m": 10**400},
        },
        {
            "typ": "markhojd",
            "andring_id": "f3_ring",
            "geometri": bad_poly,
            "egenskaper": {"niva_rh2000": 12.0},
        },
        {
            "typ": "brytlinje_ny",
            "andring_id": "f3_linje",
            "geometri": bad_line,
            "egenskaper": {"typ": "mur", "hojd_m": 0.5},
        },
        {
            "typ": "magasin",
            "andring_id": "f3_mag",
            "geometri": ok_poly,
            "egenskaper": {"volym_m3": 50.0, "botten_rh2000": 10**400},
        },
        {
            "typ": "gata",
            "andring_id": "f3_gata",
            "geometri": {
                "type": "LineString",
                "coordinates": [[E0 + 10.0, N0 + 10.0], [E0 + 40.0, N0 + 10.0]],
            },
            "egenskaper": {"sektion": "standard-12m", "profil_rh2000": [10**400, 10.0]},
        },
    ):
        status, svar = _post(
            app,
            "/api/analys/intervall",
            {"omrade_id": "demokvarteret", "andringar": [andring]},
        )
        assert status == 400, (andring["andring_id"], status, svar)
        assert isinstance(svar.get("fel"), str) and svar["fel"]


def test_finding4_rapport_avvisar_1e308_regn_med_422(tmp_path: Path) -> None:
    app = _skapa_app(tmp_path)
    status, svar = _post(
        app,
        "/api/rapport",
        {"omrade_id": "A1_enkel_sanka", "intensitet_mm_h": 1e308},
    )
    assert status == 422, (status, svar)
    assert isinstance(svar.get("fel"), str) and svar["fel"]


# --- Reviewer 5 Findings 1–3: 1e308 överlappande polygoner/linjer & 0.5m-raster ---


def _skapa_halvmeter_demo_app(rot: Path) -> FlodenApiApp:
    varld = DemoVarld(upplosning_m=0.5, fokus_m=(200.0, 200.0, 260.0, 260.0))
    bygg_ruta_vatten(varld, rot / "varld" / "vatten" / "bas")
    tom_testsvit = rot / "tom-testsvit"
    tom_testsvit.mkdir(exist_ok=True)
    app = FlodenApiApp(
        testsvit_rot=tom_testsvit,
        konfig_fil=REPO / "config.toml",
        fragemappar=[rot / "fragor"],
        cachemapp=rot / "cache",
        korningsmapp=rot / "korningar",
        kartverktygsmapp=rot / "kartverktyg",
        rapportmapp=rot / "rapporter",
    )
    app.fragor.demomapp = rot / "varld"
    return app


def test_reviewer5_finding1_intervall_byggnad_ny_1e308_overlapp(tmp_path: Path) -> None:
    app = _skapa_demo_app(tmp_path)
    huge_poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [-1e308, -1e308],
                [1e308, -1e308],
                [1e308, 1e308],
                [-1e308, 1e308],
                [-1e308, -1e308],
            ]
        ],
    }
    diag_poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [-1e308, 6580250.0],
                [1e308, 6580250.0],
                [151250.0, 6580320.0],
                [-1e308, 6580250.0],
            ]
        ],
    }
    for gid, geom in (("r5_f1_rect", huge_poly), ("r5_f1_diag", diag_poly)):
        status, svar = _post(
            app,
            "/api/analys/intervall",
            {
                "omrade_id": "demokvarteret",
                "andringar": [
                    {
                        "typ": "byggnad_ny",
                        "andring_id": gid,
                        "geometri": geom,
                        "egenskaper": {"hojd_m": 9.0},
                    }
                ],
            },
        )
        assert status in (200, 400), (gid, status, svar)
        if status == 400:
            assert isinstance(svar.get("fel"), str) and svar["fel"]


def test_reviewer5_finding2_intervall_brytlinje_och_oppning_1e308(tmp_path: Path) -> None:
    app = _skapa_demo_app(tmp_path)
    linje_diag = {
        "type": "LineString",
        "coordinates": [[-1e308, -1e308], [1e308, 1e308]],
    }
    linje_kors = {
        "type": "LineString",
        "coordinates": [[-1e308, 6580250.0], [1e308, 6580250.0]],
    }
    linje_lokal = {
        "type": "LineString",
        "coordinates": [[151220.0, 6580220.0], [151260.0, 6580220.0]],
    }
    for andring in (
        {
            "typ": "brytlinje_ny",
            "andring_id": "r5_f2_bryt_diag",
            "geometri": linje_diag,
            "egenskaper": {"typ": "mur", "hojd_m": 0.5},
        },
        {
            "typ": "brytlinje_ny",
            "andring_id": "r5_f2_bryt_kors",
            "geometri": linje_kors,
            "egenskaper": {"typ": "mur", "hojd_m": 0.5},
        },
        {
            "typ": "oppning_ny",
            "andring_id": "r5_f2_opp_diag",
            "geometri": linje_diag,
            "egenskaper": {"typ": "trumma", "bredd_m": 1.0, "botten_rh2000": 10.0},
        },
        {
            "typ": "oppning_ny",
            "andring_id": "r5_f2_opp_kors",
            "geometri": linje_kors,
            "egenskaper": {"typ": "trumma", "bredd_m": 1.0, "botten_rh2000": 10.0},
        },
        {
            "typ": "oppning_ny",
            "andring_id": "r5_f2_opp_bredd_1e308",
            "geometri": linje_lokal,
            "egenskaper": {"typ": "trumma", "bredd_m": 1e308, "botten_rh2000": 10.0},
        },
        {
            "typ": "oppning_ny",
            "andring_id": "r5_f2_opp_kors_bredd_1e308",
            "geometri": linje_kors,
            "egenskaper": {"typ": "trumma", "bredd_m": 1e308, "botten_rh2000": 10.0},
        },
    ):
        status, svar = _post(
            app,
            "/api/analys/intervall",
            {"omrade_id": "demokvarteret", "andringar": [andring]},
        )
        assert status in (200, 400), (andring["andring_id"], status, svar)
        if status == 400:
            assert isinstance(svar.get("fel"), str) and svar["fel"]


def test_reviewer5_finding3_halvmeter_raster_1e308_och_api_intervall(tmp_path: Path) -> None:
    import math

    from lapp.tillampa import _linje_mask, _polygon_mask
    from markmodell.byggnadsregister import markhojd_under_byggnad
    from markmodell.hinder_oppningar import (
        Byggnad,
        Oppning,
        byggnad_maske,
        oppning_mask_i_ruta,
    )
    from markmodell.rutnat import Ruta
    from testsvit.k1_io import GeoTransformInfo

    ruta_05 = Ruta(
        e_min_m=151200.0,
        n_min_m=6580200.0,
        storlek_m=20.0,
        overlapp_m=0.0,
        upplosning_m=0.5,
    )
    geo_05 = GeoTransformInfo(
        bredd=40,
        hojd=40,
        x_min=151200.0,
        y_max=6580220.0,
        pixelstorlek_x=0.5,
        pixelstorlek_y=0.5,
        epsg=3011,
        dtype="float32",
    )
    huge_ring = ((-1e308, -1e308), (1e308, -1e308), (1e308, 1e308), (-1e308, 1e308))
    bm = byggnad_maske(Byggnad(polygon=huge_ring), ruta_05)
    assert bm is not None and bm[1] == (0, 40, 0, 40) and bool(bm[0].all())

    om_diag = oppning_mask_i_ruta(
        Oppning("trumma", 1.0, 10.0, "test", ((-1e308, -1e308), (1e308, 1e308))),
        ruta_05,
    )
    assert om_diag is None
    om_kors = oppning_mask_i_ruta(
        Oppning("trumma", 1.0, 10.0, "test", ((-1e308, 6580210.0), (1e308, 6580210.0))),
        ruta_05,
    )
    assert om_kors is not None and bool(om_kors[0].any())

    pm = _polygon_mask(huge_ring, geo_05)
    assert pm.shape == (40, 40) and bool(pm.all())
    lm = _linje_mask(((-1e308, 6580210.0), (1e308, 6580210.0)), geo_05, 1e308)
    assert lm.shape == (40, 40) and bool(lm.all())

    tz = np.full(ruta_05.form_rc, 13.25, dtype=np.float32)
    mh = markhojd_under_byggnad(tz, ruta_05, ((1e308, 0.0), (1e308, 1.0), (-1e308, 2.0)))
    assert math.isfinite(mh) and mh == pytest.approx(13.25)

    # Fullständig 0.5m K1 v2-app: intervall och svf-intervall får aldrig krascha med 500
    app = _skapa_halvmeter_demo_app(tmp_path)
    huge_poly_geo = {
        "type": "Polygon",
        "coordinates": [
            [
                [-1e308, -1e308],
                [1e308, -1e308],
                [1e308, 1e308],
                [-1e308, 1e308],
                [-1e308, -1e308],
            ]
        ],
    }
    linje_kors_geo = {
        "type": "LineString",
        "coordinates": [[-1e308, 6580230.0], [1e308, 6580230.0]],
    }
    for endpoint in ("/api/analys/intervall", "/api/analys/svf-intervall"):
        for andring in (
            {
                "typ": "byggnad_ny",
                "andring_id": "r5_05_bygg",
                "geometri": huge_poly_geo,
                "egenskaper": {"hojd_m": 8.0},
            },
            {
                "typ": "markslag",
                "andring_id": "r5_05_ms",
                "geometri": huge_poly_geo,
                "egenskaper": {"kod": 4},
            },
            {
                "typ": "markhojd",
                "andring_id": "r5_05_mh",
                "geometri": huge_poly_geo,
                "egenskaper": {"niva_rh2000": 12.0},
            },
        ):
            st, sv = _post(app, endpoint, {"omrade_id": "demokvarteret", "andringar": [andring]})
            assert st in (200, 400), (endpoint, andring["andring_id"], st, sv)

    for andring in (
        {
            "typ": "brytlinje_ny",
            "andring_id": "r5_05_bryt",
            "geometri": linje_kors_geo,
            "egenskaper": {"typ": "mur", "hojd_m": 0.5},
        },
        {
            "typ": "oppning_ny",
            "andring_id": "r5_05_opp",
            "geometri": linje_kors_geo,
            "egenskaper": {"typ": "trumma", "bredd_m": 1e308, "botten_rh2000": 10.0},
        },
    ):
        st, sv = _post(
            app,
            "/api/analys/intervall",
            {"omrade_id": "demokvarteret", "andringar": [andring]},
        )
        assert st in (200, 400), (andring["andring_id"], st, sv)


# --- Reviewer 6 Findings 1–2: markniva slant/overflow & gata 1e308 ---


@pytest.mark.parametrize("halvmeter", [False, True])
def test_reviewer6_finding1_markhojd_slant_och_overflow_2m_och_05m(
    tmp_path: Path, halvmeter: bool
) -> None:
    import warnings

    app = _skapa_halvmeter_demo_app(tmp_path) if halvmeter else _skapa_demo_app(tmp_path)
    poly = {
        "type": "Polygon",
        "coordinates": [
            [
                [151210.0, 6580210.0],
                [151225.0, 6580210.0],
                [151225.0, 6580225.0],
                [151210.0, 6580210.0],
            ]
        ],
    }

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)

        for aid, eg in (
            ("r6_f1_slant_forh", {"niva_rh2000": 15.0, "slant": {"forhallande": 1e308}}),
            ("r6_f1_slant_bredd", {"niva_rh2000": 15.0, "slant": {"bredd_m": 1e308}}),
        ):
            st, sv = _post(
                app,
                "/api/analys/intervall",
                {
                    "omrade_id": "demokvarteret",
                    "andringar": [
                        {
                            "typ": "markhojd",
                            "andring_id": aid,
                            "geometri": poly,
                            "egenskaper": eg,
                        }
                    ],
                },
            )
            assert st == 200, (halvmeter, aid, st, sv)

        for aid, eg in (
            ("r6_f1_niva_1e308_slant", {"niva_rh2000": 1e308, "slant": {"forhallande": 3.0}}),
            ("r6_f1_niva_1e308", {"niva_rh2000": 1e308}),
            ("r6_f1_delta_1e308_slant", {"delta_m": 1e308, "slant": {"forhallande": 3.0}}),
            (
                "r6_f1_lutning_overflow",
                {"lutning": {"punkt": [151215.0, 6580215.0, 15.0], "fall": 1e308}},
            ),
        ):
            st, sv = _post(
                app,
                "/api/analys/intervall",
                {
                    "omrade_id": "demokvarteret",
                    "andringar": [
                        {
                            "typ": "markhojd",
                            "andring_id": aid,
                            "geometri": poly,
                            "egenskaper": eg,
                        }
                    ],
                },
            )
            assert st == 400, (halvmeter, aid, st, sv)
            assert isinstance(sv.get("fel"), str) and sv["fel"]


@pytest.mark.parametrize("halvmeter", [False, True])
def test_reviewer6_finding2_gata_1e308_pa_intervall_2m_och_05m(
    tmp_path: Path, halvmeter: bool
) -> None:
    import warnings

    app = _skapa_halvmeter_demo_app(tmp_path) if halvmeter else _skapa_demo_app(tmp_path)
    gata_1e308 = {
        "typ": "gata",
        "andring_id": "r6_f2_gata_1e308",
        "geometri": {
            "type": "LineString",
            "coordinates": [[-1e308, 6580230.0], [1e308, 6580230.0]],
        },
        "egenskaper": {"sektion": "standard-12m"},
    }
    gata_1e308_prof = {
        "typ": "gata",
        "andring_id": "r6_f2_gata_1e308_prof",
        "geometri": {
            "type": "LineString",
            "coordinates": [[-1e308, 6580230.0], [1e308, 6580230.0]],
        },
        "egenskaper": {"sektion": "standard-12m", "profil_rh2000": [12.0, 12.0]},
    }
    gata_norm_prof = {
        "typ": "gata",
        "andring_id": "r6_f2_gata_norm_prof",
        "geometri": {
            "type": "LineString",
            "coordinates": [[150000.0, 6580230.0], [153000.0, 6580230.0]],
        },
        "egenskaper": {"sektion": "standard-12m", "profil_rh2000": [12.0, 12.0]},
    }

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        st_auto, sv_auto = _post(
            app,
            "/api/analys/intervall",
            {"omrade_id": "demokvarteret", "andringar": [gata_1e308]},
        )
        st_huge, sv_huge = _post(
            app,
            "/api/analys/intervall",
            {"omrade_id": "demokvarteret", "andringar": [gata_1e308_prof]},
        )
        st_norm, sv_norm = _post(
            app,
            "/api/analys/intervall",
            {"omrade_id": "demokvarteret", "andringar": [gata_norm_prof]},
        )

    assert st_auto == 200, (halvmeter, st_auto, sv_auto)
    assert sv_auto["efter"]["sammanfattning"] != sv_auto["fore"]["sammanfattning"]
    assert st_huge == 200, (halvmeter, st_huge, sv_huge)
    assert st_norm == 200, (halvmeter, st_norm, sv_norm)
    assert sv_huge["efter"]["sammanfattning"] == sv_norm["efter"]["sammanfattning"]
    assert sv_huge["efter"]["sammanfattning"] != sv_huge["fore"]["sammanfattning"]


# --- Challenger 5 Gaps 1–3: buller 1e308/10**400, luft_skiss vindros, plan & sektion ---


def test_challenger5_gap1_buller_1e308_vagsegment_och_overflow_utsnitt(tmp_path: Path) -> None:
    import warnings

    app = _skapa_demo_app(tmp_path)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        st_vag, sv_vag = _post(
            app,
            "/api/analys/buller",
            {
                "omrade_id": "demokvarteret",
                "vagsegment": [
                    {
                        "id": "v1",
                        "koordinater": [[-1e308, N0 + 20.0], [1e308, N0 + 20.0]],
                        "adt_fordon_dygn": 5000,
                        "hastighet_km_h": 50,
                        "andel_tung_pct": 5,
                    }
                ],
            },
        )
    assert st_vag in (200, 400), (st_vag, sv_vag)
    if st_vag == 400:
        assert isinstance(sv_vag.get("fel"), str) and sv_vag["fel"]

    for bad_buller in (
        {
            "omrade_id": "demokvarteret",
            "vagsegment": [
                {
                    "id": "v1",
                    "koordinater": [[E0 + 10.0, N0 + 20.0], [E0 + 40.0, N0 + 20.0]],
                    "adt_fordon_dygn": 5000,
                    "hastighet_km_h": 50,
                    "andel_tung_pct": 5,
                }
            ],
            "utsnitt_3011": [10**400, N0, E0 + 40.0, N0 + 40.0],
        },
        {
            "omrade_id": "demokvarteret",
            "vagsegment": [
                {
                    "id": "v1",
                    "koordinater": [[E0 + 10.0, N0 + 20.0], [E0 + 40.0, N0 + 20.0]],
                    "adt_fordon_dygn": 5000,
                    "hastighet_km_h": 50,
                    "andel_tung_pct": 5,
                }
            ],
            "fasad_utsnitt_3011": [E0, 10**400, E0 + 40.0, N0 + 40.0],
        },
        {
            "omrade_id": "demokvarteret",
            "vagsegment": [
                {
                    "id": "v1",
                    "koordinater": [[E0 + 10.0, N0 + 20.0], [E0 + 40.0, N0 + 20.0]],
                    "adt_fordon_dygn": 5000,
                    "hastighet_km_h": 50,
                    "andel_tung_pct": 5,
                }
            ],
            "raster_cell_m": 1e-308,
        },
    ):
        st_ut, sv_ut = _post(app, "/api/analys/buller", bad_buller)
        assert st_ut == 400, (bad_buller, st_ut, sv_ut)
        assert isinstance(sv_ut.get("fel"), str) and sv_ut["fel"]


def test_challenger5_gap2_luft_skiss_vindros_overflow_och_typfel(tmp_path: Path) -> None:
    app = _skapa_demo_app(tmp_path)
    vindros_ok: dict[str, Any] = {
        "medelvind_m_s": 3.5,
        "sektorer": [
            {"namn": f"S{i}", "andel_pct": 100.0 / 16.0, "medelvind_m_s": 3.5}
            for i in range(16)
        ],
    }
    vag_ok = [
        {
            "id": "v1",
            "langd_m": 100.0,
            "adt_fordon_dygn": 5000,
            "hastighet_km_h": 50,
            "andel_tung_pct": 5,
        }
    ]

    for bad_vindros in (
        {**vindros_ok, "medelvind_m_s": 10**400},
        {**vindros_ok, "medelvind_m_s": "abc"},
        {**vindros_ok, "medelvind_m_s": True},
        {**vindros_ok, "p95_vind_m_s": 10**400},
        {**vindros_ok, "p95_vind_m_s": "abc"},
        {**vindros_ok, "andel_svag_vind_pct": 10**400},
        {**vindros_ok, "andel_svag_vind_pct": True},
        {
            **vindros_ok,
            "sektorer": [
                {**vindros_ok["sektorer"][0], "andel_pct": 10**400},
                *vindros_ok["sektorer"][1:],
            ],
        },
        {
            **vindros_ok,
            "sektorer": [
                {**vindros_ok["sektorer"][0], "andel_pct": "abc"},
                *vindros_ok["sektorer"][1:],
            ],
        },
        {
            **vindros_ok,
            "sektorer": [
                {**vindros_ok["sektorer"][0], "andel_pct": True},
                *vindros_ok["sektorer"][1:],
            ],
        },
        {
            **vindros_ok,
            "sektorer": [
                {**vindros_ok["sektorer"][0], "medelvind_m_s": 10**400},
                *vindros_ok["sektorer"][1:],
            ],
        },
        {
            **vindros_ok,
            "sektorer": [
                {**vindros_ok["sektorer"][0], "medelvind_m_s": "abc"},
                *vindros_ok["sektorer"][1:],
            ],
        },
        "ogiltig_vindros_text",
    ):
        st, sv = _post(
            app,
            "/api/analys/luft_skiss",
            {
                "omrade_id": "demokvarteret",
                "vagsegment": vag_ok,
                "anvand_skiss_schablon": True,
                "vindros": bad_vindros,
            },
        )
        assert st == 400, (bad_vindros, st, sv)
        assert isinstance(sv.get("fel"), str) and sv["fel"]

    # Även extrem vägkoordinat utan langd_m får aldrig läcka inf/500
    st_k, sv_k = _post(
        app,
        "/api/analys/luft_skiss",
        {
            "omrade_id": "demokvarteret",
            "vagsegment": [
                {
                    "id": "v_inf",
                    "koordinater": [[-1e308, N0], [1e308, N0]],
                    "adt_fordon_dygn": 5000,
                    "hastighet_km_h": 50,
                    "andel_tung_pct": 5,
                }
            ],
            "anvand_skiss_schablon": True,
            "vindros": vindros_ok,
        },
    )
    assert st_k == 400, (st_k, sv_k)


def test_challenger5_gap3_kartverktyg_plan_sektion_validera_och_sektion_modul(
    tmp_path: Path, demo: Any
) -> None:
    from webb.sektion import sampla_polylinje, validera_sektion_punkter

    with pytest.raises(ValueError):
        validera_sektion_punkter([[10**400, N0 + 20.0], [E0 + 10.0, N0 + 20.0]])
    with pytest.raises(ValueError):
        sampla_polylinje([[E0, N0], [E0 + 10.0, N0]], steg_m=10**400)
    with pytest.raises(ValueError):
        sampla_polylinje([[E0, N0], [E0 + 10.0, N0]], pixelstorlek_m=10**400)

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=demo.rot / "cache",
        korningsmapp=demo.rot / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.demomapp = demo.varld

    # Hämta giltig punkt inom demokvarterets utbredning
    st_info, info = _post(app, "/api/kartverktyg/demokvarteret/validera", {"andringar": []})
    assert st_info == 200, info
    cx, cy = E0 + 20.0, N0 + 20.0

    for bad_plan in (
        {"analyser": ["vatten.skyfall"], "avtappning_mm_h": 10**400},
        {"analyser": ["vatten.skyfall"], "avtappning_mm_h": -10**400},
        {"analyser": ["vatten.skyfall"], "regn": {"regn_mm": 10**400}},
        {
            "analyser": ["vatten.skyfall"],
            "infiltration": {"jordart": "lera", "initial_mm": 10**400},
        },
        {"analyser": ["dagsljus.sol"], "sol": {"start_timme": 10**400}},
        {"analyser": ["dagsljus.sol"], "sol": {"slut_timme": 10**400}},
        {"analyser": ["dagsljus.sol"], "sol": {"klockslag_utc": 10**400}},
        {"analyser": None},
        {"analyser": 123},
    ):
        st_p, sv_p = _post(app, "/api/kartverktyg/demokvarteret/lage-idag/plan", bad_plan)
        assert st_p == 400, (bad_plan, st_p, sv_p)
        assert isinstance(sv_p.get("fel"), str) and sv_p["fel"]

    for bad_sek in (
        {"punkter": [[10**400, cy], [cx + 10.0, cy]]},
        {"punkter": [[-10**400, cy], [cx + 10.0, cy]]},
        {"punkter": [[cx - 10.0, cy], [cx + 10.0, cy]], "steg_m": 10**400},
        {"punkter": [[cx - 10.0, cy], [cx + 10.0, cy]], "steg_m": -10**400},
    ):
        st_s, sv_s = _post(app, "/api/kartverktyg/demokvarteret/sektion", bad_sek)
        assert st_s == 400, (bad_sek, st_s, sv_s)
        assert isinstance(sv_s.get("fel"), str) and sv_s["fel"]

    for bad_val in (
        {
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_hojd",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [[cx, cy], [cx + 10.0, cy], [cx + 10.0, cy + 10.0], [cx, cy]]
                        ],
                    },
                    "egenskaper": {"hojd_m": 10**400},
                }
            ]
        },
        {
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_ring",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [[10**400, cy], [cx + 10.0, cy], [cx + 10.0, cy + 10.0], [10**400, cy]]
                        ],
                    },
                    "egenskaper": {"hojd_m": 9.0},
                }
            ]
        },
    ):
        st_v, sv_v = _post(app, "/api/kartverktyg/demokvarteret/validera", bad_val)
        assert st_v == 400, (bad_val, st_v, sv_v)
        assert isinstance(sv_v.get("fel"), str) and sv_v["fel"]


# --- Reviewer 8 Findings 1–3: buller huge raster_cell_m, kartverktyg _normalisera, wms_bild ---


def test_reviewer8_finding1_buller_stor_och_ogiltig_raster_cell_m(tmp_path: Path) -> None:
    app = _skapa_demo_app(tmp_path)
    vag_ok = [
        {
            "id": "v1",
            "koordinater": [[E0 + 10.0, N0 + 20.0], [E0 + 40.0, N0 + 20.0]],
            "adt_fordon_dygn": 5000,
            "hastighet_km_h": 50,
            "andel_tung_pct": 5,
        }
    ]
    for bad_cell in (0, -1, float("nan"), float("inf"), 1e-308, 1e6, 1e14, 1e300, 1e308, 10**400):
        st, sv = _post(
            app,
            "/api/analys/buller",
            {
                "omrade_id": "demokvarteret",
                "vagsegment": vag_ok,
                "raster_cell_m": bad_cell,
            },
        )
        assert st == 400, (bad_cell, st, sv)
        assert isinstance(sv.get("fel"), str) and sv["fel"]


def test_reviewer8_finding2_kartverktyg_validera_malformed_coords_och_egenskaper(
    tmp_path: Path, demo: Any
) -> None:
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=demo.rot / "cache",
        korningsmapp=demo.rot / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.demomapp = demo.varld
    cx, cy = E0 + 20.0, N0 + 20.0
    giltig_poly = {
        "type": "Polygon",
        "coordinates": [[[cx, cy], [cx + 10.0, cy], [cx + 10.0, cy + 10.0], [cx, cy]]],
    }

    for bad_val in (
        {
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_dict_coords",
                    "geometri": {"type": "Polygon", "coordinates": {"a": 1}},
                    "egenskaper": {"hojd_m": 9.0},
                }
            ]
        },
        {
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_str_coords",
                    "geometri": {"type": "Polygon", "coordinates": "abc"},
                    "egenskaper": {"hojd_m": 9.0},
                }
            ]
        },
        {
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_dict_ring",
                    "geometri": {"type": "Polygon", "coordinates": [{"a": 1}]},
                    "egenskaper": {"hojd_m": 9.0},
                }
            ]
        },
        {
            "andringar": [
                {
                    "typ": "brytlinje_ny",
                    "andring_id": "m_dict_coords",
                    "geometri": {"type": "LineString", "coordinates": {"a": 1}},
                    "egenskaper": {"typ": "mur", "hojd_m": 1.0},
                }
            ]
        },
        {
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_str_eg",
                    "geometri": giltig_poly,
                    "egenskaper": "abc",
                }
            ]
        },
        {
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_int_eg",
                    "geometri": giltig_poly,
                    "egenskaper": 123,
                }
            ]
        },
    ):
        for endpoint in (
            "/api/kartverktyg/demokvarteret/validera",
            "/api/kartverktyg/demokvarteret/skarvatgard",
        ):
            st, sv = _post(app, endpoint, bad_val)
            assert st == 400, (endpoint, bad_val, st, sv)
            assert isinstance(sv.get("fel"), str) and sv["fel"]
        st_sp, sv_sp = _post(
            app,
            "/api/kartverktyg/demokvarteret/scenarier",
            {"namn": "Ogiltigt", **bad_val},
        )
        assert st_sp == 400, (bad_val, st_sp, sv_sp)
        assert isinstance(sv_sp.get("fel"), str) and sv_sp["fel"]

    # Ritlager med 10**400-koordinat får aldrig ge OverflowError / HTTP 500
    st_rl, sv_rl = _post(
        app,
        "/api/kartverktyg/demokvarteret/validera",
        {
            "andringar": [],
            "ritlager": {
                "objekt": [
                    {
                        "objekt_id": "h_ovf",
                        "lager_id": "hus",
                        "geometri": {
                            "type": "Polygon",
                            "coordinates": [
                                [[10**400, cy], [cx + 10.0, cy], [cx + 10.0, cy + 10.0], [cx, cy]]
                            ],
                        },
                        "egenskaper": {"hojd_m": 10.0},
                    }
                ]
            },
        },
    )
    assert st_rl == 200, (st_rl, sv_rl)
    assert sv_rl["giltig"] is False and sv_rl["fel"]

    # Syskon: intervall med ogiltig andringar-lista/egenskaper ger HTTP 400
    st_iv, sv_iv = _post(
        app,
        "/api/analys/intervall",
        {"omrade_id": "demokvarteret", "andringar": ["inte-ett-objekt"]},
    )
    assert st_iv == 400, (st_iv, sv_iv)
    assert isinstance(sv_iv.get("fel"), str) and sv_iv["fel"]


def test_reviewer8_finding3_wms_bild_tom_parameterlista(tmp_path: Path) -> None:
    app = _skapa_demo_app(tmp_path)
    with pytest.raises(FlodenWebbFel) as exc_info:
        app.kartverktyg.wms_bild({"url": ["https://example.com/wms"], "lager": []})
    assert exc_info.value.status_kod == 400

    with pytest.raises(FlodenWebbFel) as exc_url:
        app.kartverktyg.wms_bild({"url": [], "lager": []})
    assert exc_url.value.status_kod == 400


# --- Reviewer 9 Findings 1–2: ohashbara dict/list i typ & ritlager.egenskaper_mall ---


def test_reviewer9_finding1_ohashbar_typ_avvisas_utan_500(
    tmp_path: Path, demo: Any
) -> None:
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=demo.rot / "cache",
        korningsmapp=demo.rot / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.demomapp = demo.varld
    cx, cy = E0 + 20.0, N0 + 20.0
    giltig_poly = {
        "type": "Polygon",
        "coordinates": [[[cx, cy], [cx + 10.0, cy], [cx + 10.0, cy + 10.0], [cx, cy]]],
    }

    for bad_typ in ({"a": 1}, ["byggnad_ny"], 123, None, True):
        payload = {
            "andringar": [
                {
                    "typ": bad_typ,
                    "andring_id": "bad_typ_1",
                    "geometri": giltig_poly,
                    "egenskaper": {"hojd_m": 9.0},
                }
            ]
        }
        for endpoint in (
            "/api/kartverktyg/demokvarteret/validera",
            "/api/kartverktyg/demokvarteret/skarvatgard",
        ):
            st, sv = _post(app, endpoint, payload)
            assert st == 400, (endpoint, bad_typ, st, sv)
            assert isinstance(sv.get("fel"), str) and sv["fel"]
        st_sp, sv_sp = _post(
            app,
            "/api/kartverktyg/demokvarteret/scenarier",
            {"namn": "OgiltigTyp", **payload},
        )
        assert st_sp == 400, (bad_typ, st_sp, sv_sp)
        assert isinstance(sv_sp.get("fel"), str) and sv_sp["fel"]

    # Syskonendpoints för analys med inline andringar
    for bad_typ in ({"a": 1}, ["byggnad_ny"]):
        for ep in (
            "/api/analys/intervall",
            "/api/analys/svf-intervall",
            "/api/analys/gyf",
            "/api/analys/varmestress",
        ):
            st_a, sv_a = _post(
                app,
                ep,
                {
                    "omrade_id": "demokvarteret",
                    "andringar": [
                        {
                            "typ": bad_typ,
                            "andring_id": "syskon_bad_typ",
                            "geometri": giltig_poly,
                            "egenskaper": {"hojd_m": 9.0},
                        }
                    ],
                },
            )
            assert st_a == 400, (ep, bad_typ, st_a, sv_a)
            assert isinstance(sv_a.get("fel"), str) and sv_a["fel"]


def test_reviewer9_finding2_ritlager_ohashbar_egenskaper_mall_alla_endpoints(
    tmp_path: Path, demo: Any
) -> None:
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=demo.rot / "cache",
        korningsmapp=demo.rot / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.demomapp = demo.varld
    vag_ok = [
        {
            "id": "v1",
            "koordinater": [[E0 + 10.0, N0 + 20.0], [E0 + 40.0, N0 + 20.0]],
            "adt_fordon_dygn": 5000,
            "hastighet_km_h": 50,
            "andel_tung_pct": 5,
        }
    ]

    for bad_lager in (
        {
            "lager_id": "hus",
            "namn": "Hus",
            "roll": "byggnad",
            "egenskaper_mall": {"hojd_m": {"a": 1}},
        },
        {
            "lager_id": "hus",
            "namn": "Hus",
            "roll": "byggnad",
            "egenskaper_mall": {"hojd_m": ["tal"]},
        },
        {
            "lager_id": "hus",
            "namn": "Hus",
            "roll": {"a": 1},
            "egenskaper_mall": {},
        },
    ):
        ritlager = {"lager": [bad_lager], "objekt": []}

        # 1. /validera: returnerar 200 giltig=False (eller 400/422), aldrig 500
        st_v, sv_v = _post(
            app,
            "/api/kartverktyg/demokvarteret/validera",
            {"andringar": [], "ritlager": ritlager},
        )
        assert st_v in (200, 400, 422), (bad_lager, st_v, sv_v)
        if st_v == 200:
            assert sv_v["giltig"] is False and sv_v["fel"]
        else:
            assert isinstance(sv_v.get("fel"), str) and sv_v["fel"]

        # 2. /skarvatgard och 3. /scenarier: returnerar 400/422, aldrig 500
        st_sk, sv_sk = _post(
            app,
            "/api/kartverktyg/demokvarteret/skarvatgard",
            {"andringar": [], "ritlager": ritlager},
        )
        assert st_sk in (400, 422), (bad_lager, st_sk, sv_sk)
        assert isinstance(sv_sk.get("fel"), str) and sv_sk["fel"]

        st_sp, sv_sp = _post(
            app,
            "/api/kartverktyg/demokvarteret/scenarier",
            {"namn": "OgiltigtLager", "andringar": [], "ritlager": ritlager},
        )
        assert st_sp in (400, 422), (bad_lager, st_sp, sv_sp)
        assert isinstance(sv_sp.get("fel"), str) and sv_sp["fel"]

        # 4-7. /api/analys/{gyf,varmestress,intervall,svf-intervall} + syskon /buller
        for ep in (
            "/api/analys/gyf",
            "/api/analys/varmestress",
            "/api/analys/intervall",
            "/api/analys/svf-intervall",
        ):
            st_a, sv_a = _post(
                app,
                ep,
                {"omrade_id": "demokvarteret", "ritlager": ritlager},
            )
            assert st_a == 400, (ep, bad_lager, st_a, sv_a)
            assert isinstance(sv_a.get("fel"), str) and sv_a["fel"]

        st_bu, sv_bu = _post(
            app,
            "/api/analys/buller",
            {"omrade_id": "demokvarteret", "vagsegment": vag_ok, "ritlager": ritlager},
        )
        assert st_bu == 400, (bad_lager, st_bu, sv_bu)
        assert isinstance(sv_bu.get("fel"), str) and sv_bu["fel"]


def test_reviewer10_finding1_och_2_ritlager_mark_lutning_alla_endpoints(
    tmp_path: Path, demo: Any
) -> None:
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=demo.rot / "cache",
        korningsmapp=demo.rot / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.demomapp = demo.varld
    cx, cy = 151210.0, 6580210.0
    giltig_poly = {
        "type": "Polygon",
        "coordinates": [[[cx, cy], [cx + 15.0, cy], [cx + 15.0, cy + 15.0], [cx, cy]]],
    }
    vag_ok = [
        {
            "id": "v1",
            "koordinater": [[cx, cy + 5.0], [cx + 30.0, cy + 5.0]],
            "adt_fordon_dygn": 5000,
            "hastighet_km_h": 50,
            "andel_tung_pct": 5,
        }
    ]

    ogiltiga_lutningar: list[dict[str, Any]] = [
        {"punkter": [[cx, cy, 10**400], [cx + 5.0, cy, 1.0], [cx, cy + 5.0, 2.0]]},
        {"punkter": [[cx, cy, "abc"], [cx + 5.0, cy, 1.0], [cx, cy + 5.0, 2.0]]},
        {"punkter": [[cx, cy, {"a": 1}], [cx + 5.0, cy, 1.0], [cx, cy + 5.0, 2.0]]},
        {"punkter": [[cx, cy, True], [cx + 5.0, cy, 1.0], [cx, cy + 5.0, 2.0]]},
        {"punkter": [[1e308, 0.0, 1.0], [1e308, 1.0, 2.0], [1e308, 2.0, 3.0]]},
        {"a": [cx, cy, 10**400], "b": [cx + 5.0, cy, 1.0]},
        {"punkt": [cx, cy, "abc"], "fall": 0.02},
        {
            "hojdlinje_a": [[cx, cy, {"a": 1}], [cx, cy + 5.0, 1.0]],
            "hojdlinje_b": [[cx + 5.0, cy, 2.0], [cx + 5.0, cy + 5.0, 2.0]],
        },
    ]

    for bad_lut in ogiltiga_lutningar:
        ritlager = {
            "lager": [{"lager_id": "mark", "namn": "Mark", "roll": "mark"}],
            "objekt": [
                {
                    "objekt_id": "m_bad",
                    "lager_id": "mark",
                    "geometri": giltig_poly,
                    "egenskaper": {"lutning": bad_lut},
                }
            ],
        }

        # 1. /validera: returnerar 200 giltig=False (eller 400/422), aldrig 500
        st_v, sv_v = _post(
            app,
            "/api/kartverktyg/demokvarteret/validera",
            {"andringar": [], "ritlager": ritlager},
        )
        assert st_v in (200, 400, 422), (bad_lut, st_v, sv_v)
        if st_v == 200:
            assert sv_v["giltig"] is False and sv_v["fel"]
        else:
            assert isinstance(sv_v.get("fel"), str) and sv_v["fel"]

        # 2-3. /skarvatgard och /scenarier: returnerar 400/422, aldrig 500
        st_sk, sv_sk = _post(
            app,
            "/api/kartverktyg/demokvarteret/skarvatgard",
            {"andringar": [], "ritlager": ritlager},
        )
        assert st_sk in (400, 422), (bad_lut, st_sk, sv_sk)
        assert isinstance(sv_sk.get("fel"), str) and sv_sk["fel"]

        st_sp, sv_sp = _post(
            app,
            "/api/kartverktyg/demokvarteret/scenarier",
            {"namn": "OgiltigLutning", "andringar": [], "ritlager": ritlager},
        )
        assert st_sp in (400, 422), (bad_lut, st_sp, sv_sp)
        assert isinstance(sv_sp.get("fel"), str) and sv_sp["fel"]

        # 4-7. /api/analys/{gyf,varmestress,intervall,svf-intervall}
        for ep in (
            "/api/analys/gyf",
            "/api/analys/varmestress",
            "/api/analys/intervall",
            "/api/analys/svf-intervall",
        ):
            st_a, sv_a = _post(
                app,
                ep,
                {"omrade_id": "demokvarteret", "ritlager": ritlager},
            )
            assert st_a in (400, 422), (ep, bad_lut, st_a, sv_a)
            assert isinstance(sv_a.get("fel"), str) and sv_a["fel"]

        # 8. /api/analys/buller
        st_bu, sv_bu = _post(
            app,
            "/api/analys/buller",
            {"omrade_id": "demokvarteret", "vagsegment": vag_ok, "ritlager": ritlager},
        )
        assert st_bu in (400, 422), (bad_lut, st_bu, sv_bu)
        assert isinstance(sv_bu.get("fel"), str) and sv_bu["fel"]

    # Även icke-kolinjär 1e308 och z=1e308 i ritlager.lutning får aldrig krascha med 500
    for huge_lut in (
        {"punkter": [[-1e308, 0.0, 1.0], [1e308, 0.0, 2.0], [0.0, 1e308, 3.0]]},
        {"punkter": [[cx, cy, 1e308], [cx + 5.0, cy, 1.0], [cx, cy + 5.0, 2.0]]},
    ):
        rit_huge = {
            "lager": [{"lager_id": "mark", "namn": "Mark", "roll": "mark"}],
            "objekt": [
                {
                    "objekt_id": "m_huge",
                    "lager_id": "mark",
                    "geometri": giltig_poly,
                    "egenskaper": {"lutning": huge_lut},
                }
            ],
        }
        for ep in (
            "/api/kartverktyg/demokvarteret/validera",
            "/api/kartverktyg/demokvarteret/skarvatgard",
            "/api/analys/gyf",
            "/api/analys/varmestress",
            "/api/analys/intervall",
            "/api/analys/svf-intervall",
        ):
            st_h, _sv_h = _post(
                app,
                ep,
                {"omrade_id": "demokvarteret", "andringar": [], "ritlager": rit_huge}
                if "kartverktyg" in ep
                else {"omrade_id": "demokvarteret", "ritlager": rit_huge},
            )
            assert st_h != 500, (ep, huge_lut, st_h)
        st_hs, _ = _post(
            app,
            "/api/kartverktyg/demokvarteret/scenarier",
            {"namn": "HugeLutning", "andringar": [], "ritlager": rit_huge},
        )
        assert st_hs != 500
        st_hb, _ = _post(
            app,
            "/api/analys/buller",
            {"omrade_id": "demokvarteret", "vagsegment": vag_ok, "ritlager": rit_huge},
        )
        assert st_hb != 500

    # Inline andringar markhojd.lutning på /api/analys/{intervall,svf-intervall}
    for bad_lut in (
        *ogiltiga_lutningar,
        {"punkter": [[cx, cy, 1e308], [cx + 5.0, cy, 1.0], [cx, cy + 5.0, 2.0]]},
    ):
        for ep in ("/api/analys/intervall", "/api/analys/svf-intervall"):
            st_i, sv_i = _post(
                app,
                ep,
                {
                    "omrade_id": "demokvarteret",
                    "andringar": [
                        {
                            "typ": "markhojd",
                            "andring_id": "mh_bad_lut",
                            "geometri": giltig_poly,
                            "egenskaper": {"lutning": bad_lut},
                        }
                    ],
                },
            )
            assert st_i in (400, 422), (ep, bad_lut, st_i, sv_i)
            assert isinstance(sv_i.get("fel"), str) and sv_i["fel"]

    # Inline lapp.hojdytor med lutning (10**400) + byggnad_hojd 1e308 + dubbel byggnad_bort -> 400
    st_lp, sv_lp = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": "demokvarteret",
            "lapp": {
                "hojdytor": [
                    {
                        "polygon": [[cx, cy], [cx + 15.0, cy], [cx, cy + 15.0]],
                        "lutning": {
                            "punkter": [[cx, cy, 10**400], [cx + 5.0, cy, 1.0], [cx, cy + 5.0, 2.0]]
                        },
                    }
                ]
            },
        },
    )
    assert st_lp == 400, (st_lp, sv_lp)

    st_bh, sv_bh = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": "demokvarteret",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_ny_1",
                    "geometri": giltig_poly,
                    "egenskaper": {"hojd_m": 8.0},
                },
                {
                    "typ": "byggnad_hojd",
                    "andring_id": "b_hojd_1e308",
                    "geometri": None,
                    "egenskaper": {"byggnads_id": "b_ny_1", "hojd_m": 1e308},
                },
            ],
        },
    )
    assert st_bh == 400, (st_bh, sv_bh)

    st_bb, sv_bb = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": "demokvarteret",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "b_ny_2",
                    "geometri": giltig_poly,
                    "egenskaper": {"hojd_m": 8.0},
                },
                {
                    "typ": "byggnad_bort",
                    "andring_id": "b_bort_1",
                    "geometri": None,
                    "egenskaper": {"byggnads_id": "b_ny_2"},
                },
                {
                    "typ": "byggnad_bort",
                    "andring_id": "b_bort_2",
                    "geometri": None,
                    "egenskaper": {"byggnads_id": "b_ny_2"},
                },
            ],
        },
    )
    assert st_bb == 400, (st_bb, sv_bb)


# --- Challenger 6 (Tier 5 Iteration 12) Gaps 1–5 + syskon ---


def test_challenger6_gap1_rapportjobb_avvisar_icke_itererbar_bestallning(
    tmp_path: Path, demo: Any
) -> None:
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=demo.rot / "cache",
        korningsmapp=demo.rot / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
        rapportmapp=tmp_path / "rapporter",
    )
    app.fragor.demomapp = demo.varld
    csv_24 = "tid,lokal_ug_m3\n" + "\n".join(f"{i},5.0" for i in range(24)) + "\n"
    luft = {"serie_fore_csv": csv_24, "bakgrund_ug_m3": 10.0}

    bad_payloads: list[dict[str, Any]] = [
        {"amne": "luft", "luft": luft, "bestallning": {"amnen": 123}},
        {"amne": "luft", "luft": luft, "bestallning": {"fragor": 123}},
        {"amne": "luft", "fragor": ["LU-01"], "luft": luft, "bestallning": {"fragor": 123}},
        {"amne": "luft", "luft": luft, "bestallning": {"villkor": 123}},
        {"amne": "luft", "luft": luft, "bestallning": 123},
        {"amne": "luft", "luft": luft, "bestallning": []},
        {"amne": "luft", "luft": luft, "bestallning": False},
        {"amne": "luft", "luft": luft, "bestallning": {"amnen": "luft"}},
        {"amne": "luft", "luft": luft, "bestallning": {"fragor": "LU-01"}},
        {"amne": "luft", "luft": luft, "bestallning": {"villkor": {"a": 1}}},
        {"amne": "luft", "luft": luft, "bestallning": {"amnen": [123]}},
        {"amne": "luft", "luft": luft, "bestallning": {"syfte": 123}},
        {"amne": "luft", "luft": luft, "bestallning": {"skede": 123}},
        {"amne": "luft", "luft": luft, "bestallning": {"mottagare_roll": 123}},
        {"amne": "luft", "luft": luft, "bestallning": {"bara_med_underlag": "ja"}},
    ]
    for body in bad_payloads:
        st, sv = _post(app, "/api/projekt/demokvarteret/rapporter", body)
        assert st == 400, (body, st, sv)
        assert isinstance(sv.get("fel"), str) and sv["fel"]


def test_challenger6_gap2_cad_importera_och_exportera_avvisar_ogiltig_epsg(
    tmp_path: Path, demo: Any
) -> None:
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[demo.fragor],
        cachemapp=demo.rot / "cache",
        korningsmapp=demo.rot / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.demomapp = demo.varld

    lxml_utan_crs = (
        '<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">'
        '<Surfaces><Surface name="S"><Definition surfType="TIN">'
        '<Pnts><P id="1">0 0 1</P><P id="2">10 0 1</P><P id="3">0 10 1</P></Pnts>'
        "<Faces><F>1 2 3</F></Faces></Definition></Surface></Surfaces></LandXML>"
    )
    lxml_med_999999 = (
        '<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2">'
        "<CoordinateSystem epsgCode='999999'/>"
        '<Surfaces><Surface name="S"><Definition surfType="TIN">'
        '<Pnts><P id="1">0 0 1</P><P id="2">10 0 1</P><P id="3">0 10 1</P></Pnts>'
        "<Faces><F>1 2 3</F></Faces></Definition></Surface></Surfaces></LandXML>"
    )
    dxf_ok = (
        "0\nSECTION\n2\nENTITIES\n0\nLINE\n8\nmark\n10\n0\n20\n0\n30\n0\n"
        "11\n10\n21\n0\n31\n0\n0\nENDSEC\n0\nEOF\n"
    )
    ifc_ok = (
        "ISO-10303-21;\nHEADER;\n"
        "FILE_DESCRIPTION(('ViewDefinition [CoordinationView]'),'2;1');\n"
        "FILE_NAME('test.ifc','2026-01-01T00:00:00',('a'),('b'),'x','y','z');\n"
        "FILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
    )

    bad_cad_payloads: list[dict[str, Any]] = [
        {"filnamn": "a.xml", "innehall_text": lxml_utan_crs, "kalla_epsg": 999999},
        {"filnamn": "b.xml", "innehall_text": lxml_med_999999},
        {"filnamn": "c.dxf", "innehall_text": dxf_ok, "kalla_epsg": 999999},
        {"filnamn": "d.ifc", "innehall_text": ifc_ok, "kalla_epsg": 999999},
        {"filnamn": "e.xml", "innehall_text": lxml_utan_crs, "kalla_epsg": 10**400},
        {"filnamn": "f.dxf", "innehall_text": dxf_ok, "kalla_epsg": True},
        {"filnamn": "g.ifc", "innehall_text": ifc_ok, "kalla_epsg": "EPSG:999999"},
    ]
    for body in bad_cad_payloads:
        st, sv = _post(app, "/api/projekt/demokvarteret/cad/importera", body)
        assert st == 400, (body["filnamn"], st, sv)
        assert isinstance(sv.get("fel"), str) and sv["fel"]

    st_exp, _, raw_exp = app.hantera_forfragan(
        "GET", "/api/projekt/demokvarteret/cad/exportera?format=gpkg&crs=EPSG:999999", b""
    )
    sv_exp = _strict_json_loads(raw_exp)
    assert st_exp == 400, (st_exp, sv_exp)
    assert isinstance(sv_exp.get("fel"), str) and sv_exp["fel"]


def test_challenger6_gap3_kor_experiment_och_rattning_overflow(tmp_path: Path) -> None:
    app = _skapa_app(tmp_path)
    bad_payloads: list[dict[str, Any]] = [
        {
            "omrade_id": "A1_enkel_sanka",
            "grundmodell_rattning": {
                "hojd_rattningar": [
                    {
                        "rattning_id": "r1",
                        "polygon": [[150002, 6576002], [150004, 6576002], [150003, 6576004]],
                        "delta_z_m": 10**400,
                    }
                ]
            },
        },
        {
            "omrade_id": "A1_enkel_sanka",
            "experiment": {
                "diken": [
                    {
                        "atgard_id": "d1",
                        "linje": [[150002, 6576002], [150004, 6576002]],
                        "djup_m": 10**400,
                    }
                ]
            },
        },
        {
            "omrade_id": "A1_enkel_sanka",
            "grundmodell_rattning": {
                "hojd_rattningar": [
                    {
                        "rattning_id": "r2",
                        "polygon": [[-1e308, -1e308], [1e308, -1e308], [1e308, 1e308]],
                        "delta_z_m": 0.1,
                    }
                ]
            },
        },
        {
            "omrade_id": "A1_enkel_sanka",
            "experiment": {
                "mark_justeringar": [
                    {
                        "atgard_id": "m1",
                        "polygon": [[-1e308, -1e308], [1e308, -1e308], [1e308, 1e308]],
                        "delta_z_m": 0.1,
                    }
                ]
            },
        },
        {
            "omrade_id": "A1_enkel_sanka",
            "grundmodell_rattning": {
                "passager": [
                    {
                        "passage_id": "p1",
                        "typ": "bro",
                        "linje": [[150002, 6576002], [1e308, 1e308]],
                    }
                ]
            },
        },
        {
            "omrade_id": "A1_enkel_sanka",
            "experiment": {
                "vallar": [
                    {
                        "atgard_id": "v1",
                        "linje": [[150002, 6576002], [1e308, 1e308]],
                    }
                ]
            },
        },
        {
            "omrade_id": "A1_enkel_sanka",
            "experiment": {
                "gator": [
                    {
                        "atgard_id": "g1",
                        "linje": [[150002, 6576002], [1e308, 1e308]],
                        "delta_z_m": -0.1,
                    }
                ]
            },
        },
    ]
    for body in bad_payloads:
        st, sv = _post(app, "/api/kor", body)
        assert st == 400, (body, st, sv)
        assert isinstance(sv.get("fel"), str) and sv["fel"]

    # Legitim åtgärd helt utanför rutnätet klipps rent utan 500
    st_ok, sv_ok = _post(
        app,
        "/api/kor",
        {
            "omrade_id": "A1_enkel_sanka",
            "experiment": {
                "mark_justeringar": [
                    {
                        "atgard_id": "m_out",
                        "polygon": [[150500, 6576500], [150510, 6576500], [150500, 6576510]],
                        "delta_z_m": 0.2,
                    }
                ]
            },
        },
    )
    assert st_ok == 200, (st_ok, sv_ok)


def test_challenger6_gap4_och_gap5_entre_1e308_avvisas_med_400(tmp_path: Path) -> None:
    app = _skapa_app(tmp_path)

    # Gap 4.1: POST /api/analys/intervall med entreer på 1e308
    st_iv, sv_iv = _post(
        app,
        "/api/analys/intervall",
        {
            "omrade_id": "A1_enkel_sanka",
            "entreer": [{"entre_id": "e1", "e_m": 1e308, "n_m": 1e308, "gransdjup_m": 0.1}],
        },
    )
    assert st_iv == 400, (st_iv, sv_iv)
    assert isinstance(sv_iv.get("fel"), str) and sv_iv["fel"]

    # Gap 4.2: POST /api/kor med giltig lapp och grann_entreer på 1e308
    tomt_poly = [[150002, 6576002], [150018, 6576002], [150018, 6576018], [150002, 6576018]]
    bygg_poly = [[150005, 6576005], [150010, 6576005], [150010, 6576010], [150005, 6576010]]
    valid_lapp = {
        "tomt_polygon": tomt_poly,
        "byggnader": [
            {
                "byggnad_id": "b1",
                "polygon": bygg_poly,
                "entre_rh2000": 10.5,
                "entre_punkt": [150005.0, 6576004.5],
            }
        ],
    }
    st_gr, sv_gr = _post(
        app,
        "/api/kor",
        {
            "omrade_id": "A1_enkel_sanka",
            "lapp": valid_lapp,
            "grann_entreer": [{"entre_id": "g1", "e_m": 1e308, "n_m": 1e308, "gransdjup_m": 0.1}],
        },
    )
    assert st_gr == 400, (st_gr, sv_gr)
    assert isinstance(sv_gr.get("fel"), str) and sv_gr["fel"]

    # Gap 5: POST /api/kor med lapp.byggnader[].entre_punkt = [1e308, 1e308]
    bad_lapp = {
        "tomt_polygon": tomt_poly,
        "byggnader": [
            {
                "byggnad_id": "b1",
                "polygon": bygg_poly,
                "entre_rh2000": 10.5,
                "entre_punkt": [1e308, 1e308],
            }
        ],
    }
    st_pr, sv_pr = _post(
        app,
        "/api/kor",
        {"omrade_id": "A1_enkel_sanka", "lapp": bad_lapp},
    )
    assert st_pr == 400, (st_pr, sv_pr)
    assert isinstance(sv_pr.get("fel"), str) and sv_pr["fel"]

    # Syskon: POST /api/risk med entreer på 1e308
    st_rk, sv_rk = _post(
        app,
        "/api/risk",
        {
            "omrade_id": "A1_enkel_sanka",
            "entreer": [{"entre_id": "r1", "e_m": 1e308, "n_m": 1e308, "gransdjup_m": 0.1}],
        },
    )
    assert st_rk == 400, (st_rk, sv_rk)
    assert isinstance(sv_rk.get("fel"), str) and sv_rk["fel"]
