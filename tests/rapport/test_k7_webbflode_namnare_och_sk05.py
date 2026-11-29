# ruff: noqa: E501
"""Tester för Våg 4 PR C: K7 (sann nämnare i webbflode/referensflode & dynamisk SK-05),
M8 (legacy POST /api/rapport med skyfall_troskel_m) och M6 (dokumentationssynk).
"""

from __future__ import annotations

import base64
import io
import json
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rapport.belaggskalla import PROJEKTOMRADE_NAMN, FlodenBelaggKalla
from rapport.pastaende import siffror_utanfor_platshallare
from rapport.referensflode import gardens_mottagare, pastaenden, sk05_pastaende
from rapport.skissmall import bygg_dokument, huvudtext
from rapport.sprak import ENGELSKA_ORD, SBK_FORBJUDET
from rapport.webbflode import (
    INOM_PROJEKTETS_POLYGON,
    anpassa_omradestext,
    pastaenden_for,
    skyfall_pastaenden,
)
from tests.demovarld.test_demo import Demo
from tests.rapport.test_skissrapport import Miljo
from webb.api import FlodenApiApp

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def m(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Miljo]:
    yield Miljo(demo, tmp_path_factory.mktemp("k7_rapport"))


def _kontrollera_sbk_renhet(pastaende_lista: list[Any]) -> None:
    """Säkerställer noll fria siffror, noll understreck och ren SBK-prosa i alla påståenden."""
    for p in pastaende_lista:
        for falt in ("text", "motivering", "forutsattning"):
            val = p.get(falt)
            if not isinstance(val, str):
                continue
            assert siffror_utanfor_platshallare(val) == [], f"{p['fraga_id']}.{falt}: {val}"
            ren = val
            # Rensa platshållare före tecken-/språkkontroll
            from rapport.pastaende import text_utan_platshallare

            synlig = text_utan_platshallare(ren)
            assert "_" not in synlig, f"Understreck i {p['fraga_id']}.{falt}: {synlig}"
            low = synlig.lower()
            for forbjudet in SBK_FORBJUDET:
                assert forbjudet not in low, f"{forbjudet!r} i {p['fraga_id']}: {synlig}"
            for eng in ENGELSKA_ORD:
                assert f" {eng} " not in f" {low} ", f"{eng!r} i {p['fraga_id']}: {synlig}"
        for s in p.get("saknat_underlag", ()):
            assert siffror_utanfor_platshallare(str(s)) == [], f"{p['fraga_id']}.saknat: {s}"


def _mock_skyfall_rapport(
    *,
    med_jamforelse: bool = False,
    losare: str = "vatten.statisk_fyllning",
    sprakprofil: str = "sbk",
    mottagare: list[Any] | None = None,
    parametrar: dict[str, Any] | None = None,
) -> Any:
    analys_post: dict[str, Any] = {
        "analys": "skyfall",
        "losare": losare,
        "scenarier": ["bas", "forslag"] if med_jamforelse else ["bas"],
    }
    if parametrar is not None:
        analys_post["parametrar"] = dict(parametrar)
    korning: dict[str, Any] = {
        "korning_id": "k-test-1",
        "analyser": [analys_post],
        "jamforelser": (
            [
                {
                    "analys": "skyfall",
                    "utdata": "max_djup",
                    "fore": "bas",
                    "efter": "forslag",
                    "namn": "skyfall_max_djup_forslag_minus_bas",
                }
            ]
            if med_jamforelse
            else []
        ),
        "scenarier": ["bas", "forslag"] if med_jamforelse else ["bas"],
        "har_avgransning": True,
        "underlag": {"slag": "forslag" if med_jamforelse else "lage_idag"},
    }
    return SimpleNamespace(
        projekt="gbg-haga",
        amne="skyfall",
        fragor=[f"SK-{i:02d}" for i in range(1, 16)],
        installningar=SimpleNamespace(sprakprofil=sprakprofil),
        korningar=[korning],
        mottagare=list(mottagare or []),
    )


def _mock_rt(
    *,
    har_avgransning: bool = True,
    jobbparametrar: dict[str, Any] | None = None,
    varden: dict[str, Any] | None = None,
) -> Any:
    mv_varden = {"aterkomsttid_ar": 100.0, **(varden or {})}

    def resultat_sammanfattning(
        korning_id: str,
        *,
        analys: str,
        scenario: str,
        ruta: str | None = None,
        max_rader: int = 500,
    ) -> dict[str, Any]:
        del korning_id, analys, scenario, ruta, max_rader
        return {"matvarden": [{"rader": [{"ruta": None, "varden": mv_varden}]}]}

    kalla_ns = SimpleNamespace(
        har_avgransning=lambda kid: har_avgransning,
        jobbparametrar=lambda kid, analys, scen: dict(jobbparametrar or {}),
    )
    return SimpleNamespace(
        tjanst=SimpleNamespace(resultat_sammanfattning=resultat_sammanfattning),
        kalla=kalla_ns,
    )


# ------------------------------------------------------------------ 1. K7.1: Aldrig falsk nämnartext


def test_k7_1_helomrades_matvarde_aldrig_ommarkt_till_inom_projektets_polygon() -> None:
    # 1. anpassa_omradestext vägrar märka om text när belägg eller platshållare är helområdes-matvarde
    txt = "Största djup i hela beräkningsområdet är {{matt:matvarde.skyfall.bas.max_djup_m}}."
    assert anpassa_omradestext(txt, har_avgransning=True) == txt
    assert (
        anpassa_omradestext(
            "Största djup i hela beräkningsområdet är 6,87 m.",
            har_avgransning=True,
            belagg=["matvarde.skyfall.bas.max_djup_m"],
        )
        == "Största djup i hela beräkningsområdet är 6,87 m."
    )
    # Text utan helområdes-matvarde kan däremot anpassas som tidigare
    assert (
        anpassa_omradestext("Medel i hela beräkningsområdet.", har_avgransning=True)
        == f"Medel {INOM_PROJEKTETS_POLYGON}."
    )

    # 2. lage_idag och jämförelse UTAN omrade.projektomrade (trots har_avgransning=True):
    # SK-01 och SK-12 lutar sig på matvarde.*.max_djup_m och får ALDRIG påstå "inom projektets polygon"
    rt = _mock_rt(har_avgransning=True)
    for med_jf in (False, True):
        for profil in ("sbk", "neutral"):
            r = _mock_skyfall_rapport(med_jamforelse=med_jf, sprakprofil=profil, mottagare=[])
            ps = pastaenden_for(rt, r)
            _kontrollera_sbk_renhet(ps)
            per_id = {p["fraga_id"]: p for p in ps}
            for fid in ("SK-01", "SK-12"):
                p = per_id[fid]
                assert all(b.startswith("matvarde.") for b in p["belagg"])
                assert INOM_PROJEKTETS_POLYGON not in str(p["text"])
                if not med_jf:
                    assert "i hela beräkningsområdet" in str(p["text"])
            # Utan projektomrade säger SK-07 fortsatt att mottagare inte är angivna
            assert "inte angivna" in str(per_id["SK-07"]["text"])


# ------------------------------------------------------------------ 2. K7.1 + K7.2: omrade.projektomrade (9/9)


def _inre_projektpolygon(m: Miljo, korning_id: str) -> tuple[tuple[float, float], ...]:
    res = m.rt.kalla._resultat(korning_id)  # noqa: SLF001
    u = res["lager"][0]["utbredning"]
    x0, y0, x1, y1 = float(u["x_min"]), float(u["y_min"]), float(u["x_max"]), float(u["y_max"])
    dx, dy = (x1 - x0) * 0.2, (y1 - y0) * 0.2
    return (
        (x0 + dx, y0 + dy),
        (x1 - dx, y0 + dy),
        (x1 - dx, y1 - dy),
        (x0 + dx, y1 - dy),
    )


def test_k7_1_och_k7_2_lage_idag_binder_sk01_sk07_sk12_till_projektomrade_och_klarar_9_av_9(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    kv = m.app.kartverktyg
    svar = kv.kor_lage_idag("demokvarteret", ["vatten.skyfall"])
    kid = str(svar["fragor"][0]["korning"]["korning_id"])
    slut = time.monotonic() + 180
    while m.app.fragor.korning_status(kid)["status"] not in ("klar", "fel"):
        assert time.monotonic() < slut
        time.sleep(0.2)
    assert m.app.fragor.korning_status(kid)["status"] == "klar"

    proj_poly = _inre_projektpolygon(m, kid)
    monkeypatch.setattr(
        type(m.rt.kalla),
        "projektomrade_polygon",
        lambda self, korning_id, *, projekt=None: proj_poly,
    )

    r = m.rt.skapa(
        projekt="demokvarteret",
        amne="skyfall",
        korningar=[kid],
        installningar={"disposition": "utredning", "skyfall_troskel_m": 0.20},
    )
    assert PROJEKTOMRADE_NAMN in r.mottagare_per_namn

    ps = skyfall_pastaenden(r, demo=False, regn_ur_idf=True, har_avgransning=True, rt=m.rt)
    assert len(ps) == 15
    _kontrollera_sbk_renhet(ps)
    per_id = {p["fraga_id"]: p for p in ps}

    bas = str(r.korningar[0]["analyser"][0]["scenarier"][0])

    sk01 = per_id["SK-01"]
    assert sk01["mottagare"] == PROJEKTOMRADE_NAMN
    assert sk01["belagg"] == [f"omrade.{PROJEKTOMRADE_NAMN}.skyfall.{bas}.max_djup.max"]
    assert INOM_PROJEKTETS_POLYGON in str(sk01["text"])
    assert "hela beräkningsområdet" not in str(sk01["text"])

    sk12 = per_id["SK-12"]
    assert sk12["mottagare"] == PROJEKTOMRADE_NAMN
    assert sk12["belagg"] == [f"omrade.{PROJEKTOMRADE_NAMN}.skyfall.{bas}.max_djup.max"]
    assert INOM_PROJEKTETS_POLYGON in str(sk12["text"])
    assert "hela beräkningsområdet" not in str(sk12["text"])

    sk07 = per_id["SK-07"]
    assert sk07["mottagare"] == PROJEKTOMRADE_NAMN
    assert sk07["belagg"] == [
        f"omrade.{PROJEKTOMRADE_NAMN}.skyfall.{bas}.max_djup.max",
        f"omrade.{PROJEKTOMRADE_NAMN}.skyfall.{bas}.max_djup.yta_over_troskel_m2",
    ]
    assert "mottagare) är inte angivna" not in str(sk07["text"]).lower()
    assert "projektområdet som helhet" in str(sk07["text"]).lower()
    assert "separata delmottagare" in str(sk07["text"]).lower()

    for kw in ps:
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
    kontroll = m.rt.kontrollera(r.rapport_id)
    assert kontroll["godkand"], kontroll
    assert len(kontroll["punkter"]) == 9 and all(p["godkand"] for p in kontroll["punkter"])

    dok = bygg_dokument(m.rt.hamta(r.rapport_id), m.rt)
    ht = huvudtext(dok)
    assert "_" not in ht
    assert "mottagare) är inte angivna" not in ht.lower()


def test_k7_2_jamforelse_anvander_projektomrade_i_sk01_sk06_sk07_sk12_och_klarar_9_av_9(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj_poly = _inre_projektpolygon(m, "demo-vatten")
    monkeypatch.setattr(
        type(m.rt.kalla),
        "projektomrade_polygon",
        lambda self, korning_id, *, projekt=None: proj_poly,
    )

    r = m.rt.skapa(
        projekt="demokvarteret",
        amne="skyfall",
        korningar=["demo-vatten"],
        installningar={"disposition": "utredning", "skyfall_troskel_m": 0.20},
    )
    assert PROJEKTOMRADE_NAMN in r.mottagare_per_namn

    ps = skyfall_pastaenden(r, demo=False, regn_ur_idf=True, har_avgransning=True, rt=m.rt)
    assert len(ps) == 15
    assert sum(1 for p in ps if p["fraga_id"] == "SK-07") == 1
    _kontrollera_sbk_renhet(ps)
    per_id = {p["fraga_id"]: p for p in ps}

    assert per_id["SK-01"]["mottagare"] == PROJEKTOMRADE_NAMN
    assert per_id["SK-01"]["belagg"] == [
        "omrade.projektomrade.skyfall.fore.max_djup.max",
        "omrade.projektomrade.skyfall.efter.max_djup.max",
    ]
    assert INOM_PROJEKTETS_POLYGON in str(per_id["SK-01"]["text"])

    assert per_id["SK-06"]["mottagare"] == PROJEKTOMRADE_NAMN
    assert per_id["SK-06"]["belagg"] == [
        "omrade.projektomrade.skillnad.skyfall_max_djup_efter_minus_fore.yta_okning_m2",
        "omrade.projektomrade.skillnad.skyfall_max_djup_efter_minus_fore.max_okning",
        "omrade.projektomrade.skillnad.skyfall_max_djup_efter_minus_fore.yta_minskning_m2",
    ]
    assert INOM_PROJEKTETS_POLYGON in str(per_id["SK-06"]["text"])

    assert per_id["SK-07"]["mottagare"] == PROJEKTOMRADE_NAMN
    assert per_id["SK-07"]["belagg"] == [
        "omrade.projektomrade.skyfall.efter.max_djup.max",
        "omrade.projektomrade.skyfall.efter.max_djup.yta_over_troskel_m2",
        "omrade.projektomrade.skillnad.skyfall_max_djup_efter_minus_fore.yta_okning_m2",
    ]
    assert "mottagare) är inte angivna" not in str(per_id["SK-07"]["text"]).lower()
    assert "projektområdet som helhet" in str(per_id["SK-07"]["text"]).lower()
    assert "separata delmottagare" in str(per_id["SK-07"]["text"]).lower()

    assert per_id["SK-12"]["mottagare"] == PROJEKTOMRADE_NAMN
    assert per_id["SK-12"]["belagg"] == ["omrade.projektomrade.skyfall.efter.max_djup.max"]
    assert INOM_PROJEKTETS_POLYGON in str(per_id["SK-12"]["text"])

    for kw in ps:
        m.rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
    kontroll = m.rt.kontrollera(r.rapport_id)
    assert kontroll["godkand"], kontroll
    assert len(kontroll["punkter"]) == 9 and all(p["godkand"] for p in kontroll["punkter"])
    assert m.rt.exportera(r.rapport_id, "pdf").is_file()
    assert m.rt.exportera(r.rapport_id, "word").is_file()

    # Med extra delmottagare utöver projektområdet anger SK-07 att separata delmottagare finns registrerade
    r_extra = m.rt.skapa(
        projekt="demokvarteret",
        amne="skyfall",
        korningar=["demo-vatten"],
        mottagare=[gardens_mottagare()],
        installningar={"disposition": "utredning", "skyfall_troskel_m": 0.20},
    )
    ps_extra = skyfall_pastaenden(r_extra, demo=False, regn_ur_idf=True, har_avgransning=True, rt=m.rt)
    sk07_extra = next(p for p in ps_extra if p["fraga_id"] == "SK-07")
    assert "separata delmottagare registrerade" in str(sk07_extra["text"]).lower()


# ------------------------------------------------------------------ 3. K7.3: Dynamisk SK-05 ur run.json


def _fake_2d_belagg_miljo(
    tmp_path: Path,
    *,
    losare: str,
    parametrar: dict[str, Any],
    varden: dict[str, Any],
) -> tuple[FlodenBelaggKalla, Any]:
    utmapp = tmp_path / f"korning_{losare.replace('.', '_')}"
    mdir = utmapp / "skyfall" / "bas"
    mdir.mkdir(parents=True, exist_ok=True)
    (utmapp / "run.json").write_text(json.dumps({"kodversion": "057ac76"}), encoding="utf-8")
    (mdir / "run.json").write_text(
        json.dumps({"parametrar": parametrar, "matvarden": varden}),
        encoding="utf-8",
    )

    class _Fragor:
        def _hamta(self, korning_id: str) -> Any:
            return SimpleNamespace(status="klar", utmapp=str(utmapp), projekt_id="gbg-haga")

        def projekt_avgransning(self, korning_id: str) -> None:
            return None

    class _Tjanst:
        fragor = _Fragor()
        app = SimpleNamespace()
        rot = tmp_path

        def _resultat(self, korning_id: str) -> dict[str, Any]:
            return {
                "tabeller": [{"analys": "skyfall", "losare": losare, "rader": [{"scenario": "bas"}]}],
                "jamforelser": [],
                "lager": [],
            }

        def resultat_sammanfattning(
            self,
            korning_id: str,
            *,
            analys: str,
            scenario: str,
            ruta: str | None = None,
            max_rader: int = 500,
        ) -> dict[str, Any]:
            return {
                "matvarden": [
                    {
                        "analys": analys,
                        "rader": [
                            {
                                "scenario": scenario,
                                "ruta": ruta,
                                "varden": dict(varden),
                                "belagg": {"fil": f"{analys}/{scenario}/run.json"},
                            }
                        ],
                    }
                ]
            }

    tj = _Tjanst()
    kalla = FlodenBelaggKalla(tj)  # type: ignore[arg-type]
    rt = SimpleNamespace(tjanst=tj, kalla=kalla)
    return kalla, rt


def test_k7_3_sk05_laser_faktiska_run_json_parametrar_for_2d_avtappning_och_infiltration(
    tmp_path: Path,
) -> None:
    # 1. Konservativ statisk fyllning (0 mm/h, ingen infiltration): behåller dagens sakliga text
    k_stat, rt_stat = _fake_2d_belagg_miljo(
        tmp_path / "stat",
        losare="vatten.statisk_fyllning",
        parametrar={"avtappning_mm_h": 0.0, "takvatten_andel_ledning": 0.0},
        varden={
            "max_djup_m": 0.42,
            "avtappning_mm_h": 0.0,
            "takvatten_andel_ledning": 0.0,
            "aterkomsttid_ar": 100.0,
        },
    )
    r_stat = _mock_skyfall_rapport(med_jamforelse=False, losare="vatten.statisk_fyllning")
    ps_stat = pastaenden_for(rt_stat, r_stat)
    _kontrollera_sbk_renhet(ps_stat)
    sk05_stat = next(p for p in ps_stat if p["fraga_id"] == "SK-05")
    assert "ledningsnätet är fullt" in str(sk05_stat["text"]).lower()
    assert "inte hänsyn till infiltration" in str(sk05_stat["text"]).lower()
    assert sk05_stat["fordjupning"] == "nej"
    for adr in sk05_stat["belagg"]:
        assert k_stat.hamta(adr, "k-test-1", {}).adress == adr

    # 2. vatten.2d med P110 (20 mm/h avtappning + Green-Ampt morän + 2 mm initial)
    k_p110, rt_p110 = _fake_2d_belagg_miljo(
        tmp_path / "p110",
        losare="vatten.2d",
        parametrar={
            "avtappning_mm_h": 20.0,
            "takvatten_andel_ledning": 0.0,
            "forlust_profil": "p110_schablon",
            "infiltration": {
                "jordart": "moran",
                "initial_mm": 2.0,
                "hog_markfukt": False,
                "tjale": False,
            },
        },
        varden={
            "max_djup_m": 0.31,
            "avtappning_mm_h": 20.0,
            "takvatten_andel_ledning": 0.0,
            "infiltrerat_m3": 145.0,
            "initial_forlust_m3": 24.0,
            "aterkomsttid_ar": 100.0,
        },
    )
    r_p110 = _mock_skyfall_rapport(med_jamforelse=False, losare="vatten.2d")
    ps_p110 = pastaenden_for(rt_p110, r_p110)
    _kontrollera_sbk_renhet(ps_p110)
    sk05_p110 = next(p for p in ps_p110 if p["fraga_id"] == "SK-05")
    txt_p110 = str(sk05_p110["text"]).lower()
    assert "tvådimensionella" in txt_p110
    assert "inkluderar angiven avtappning" in txt_p110
    assert "markinfiltration" in txt_p110
    assert "p110" in txt_p110
    assert "konservativt antagande" in txt_p110
    assert "statisk fyllning" not in txt_p110
    assert "ledningsnätet är fullt" not in txt_p110
    assert "inte hänsyn till infiltration" not in txt_p110
    assert sk05_p110["fordjupning"] == "ja"
    assert "matvarde.skyfall.bas.infiltrerat_m3" in sk05_p110["belagg"]
    assert "matvarde.skyfall.bas.initial_forlust_m3" in sk05_p110["belagg"]
    for adr in sk05_p110["belagg"]:
        assert k_p110.hamta(adr, "k-test-1", {}).adress == adr

    # 3. vatten.2d med SMHI-lik profil (0 mm/h avtappning MEN aktiv 18 mm initial + Green-Ampt infiltration!)
    k_smhi, rt_smhi = _fake_2d_belagg_miljo(
        tmp_path / "smhi",
        losare="vatten.2d",
        parametrar={
            "avtappning_mm_h": 0.0,
            "takvatten_andel_ledning": 0.0,
            "forlust_profil": "smhi_lik",
            "infiltration": {
                "jordart": "moran",
                "initial_mm": 18.0,
                "hog_markfukt": False,
                "tjale": False,
            },
        },
        varden={
            "max_djup_m": 0.28,
            "avtappning_mm_h": 0.0,
            "takvatten_andel_ledning": 0.0,
            "infiltrerat_m3": 90.0,
            "initial_forlust_m3": 180.0,
            "aterkomsttid_ar": 100.0,
        },
    )
    r_smhi = _mock_skyfall_rapport(med_jamforelse=False, losare="vatten.2d")
    ps_smhi = pastaenden_for(rt_smhi, r_smhi)
    _kontrollera_sbk_renhet(ps_smhi)
    sk05_smhi = next(p for p in ps_smhi if p["fraga_id"] == "SK-05")
    txt_smhi = str(sk05_smhi["text"]).lower()
    assert "markinfiltration" in txt_smhi
    assert "smhi-lik" in txt_smhi
    assert "konservativt antagande" in txt_smhi
    assert "statisk fyllning" not in txt_smhi
    assert "inte hänsyn till infiltration" not in txt_smhi
    assert sk05_smhi["fordjupning"] == "ja"
    for adr in sk05_smhi["belagg"]:
        assert k_smhi.hamta(adr, "k-test-1", {}).adress == adr

    # 4. referensflode.pastaenden & sk05_pastaende i både sbk och neutral (inkl. 2D konservativ & avtappning)
    for profil in ("sbk", "neutral"):
        ps_ref_2d = pastaenden(
            "skyfall",
            profil,
            losare="vatten.2d",
            avtappning_mm_h=20.0,
            har_infiltration=True,
            forlust_profil="p110_schablon",
        )
        _kontrollera_sbk_renhet(ps_ref_2d)
        sk05_ref = next(p for p in ps_ref_2d if p["fraga_id"] == "SK-05")
        assert "statisk fyllning" not in str(sk05_ref["text"]).lower()
        assert "markinfiltration" in str(sk05_ref["text"]).lower()
        sk07_ref = next(p for p in ps_ref_2d if p["fraga_id"] == "SK-07" and not p.get("mottagare"))
        assert "statisk" not in str(sk07_ref["saknat_underlag"][0]).lower()

        sk05_avt_bara = sk05_pastaende(
            "matvarde.skyfall.efter",
            sprakprofil=profil,
            losare="vatten.statisk_fyllning",
            avtappning_mm_h=15.0,
            har_infiltration=False,
        )
        _kontrollera_sbk_renhet([sk05_avt_bara])
        assert "ledningsnätet är fullt" not in str(sk05_avt_bara["text"]).lower()
        assert "antas fullt" not in str(sk05_avt_bara["text"]).lower()
        assert "konservativt antagande" in str(sk05_avt_bara["text"]).lower()


# ------------------------------------------------------------------ 4. M8: Legacy POST /api/rapport


def test_m8_legacy_post_api_rapport_tillampar_skyfall_troskel_m_i_alla_format() -> None:
    app = FlodenApiApp(testsvit_rot=REPO / "testsvit", konfig_fil=REPO / "config.toml")

    def _anropa(extra: dict[str, Any], fmt: str = "md") -> tuple[dict[str, Any], bytes]:
        payload: dict[str, Any] = {
            "omrade_id": "A3_tva_sankor_sammanslagning",
            "rapporttyp": "skyfall_oversikt",
            "format": fmt,
            "regn_id": "stockholm_cds_6h_100ar_kf124",
            **extra,
        }
        status, _, kropp = app.hantera_forfragan(
            "POST", "/api/rapport", json.dumps(payload).encode("utf-8")
        )
        assert status == 200, kropp.decode("utf-8")
        data = json.loads(kropp.decode("utf-8"))
        assert data["kontroll_godkand"] is True
        raw = base64.b64decode(data["innehall_base64"])
        assert len(raw) == data["storlek_bytes"]
        return data, raw

    # Referenskörning utan tröskel
    bas_data, bas_html = _anropa({}, fmt="html")
    assert "skyfall_troskel_m" not in bas_data["manifest"]["parametrar"]
    assert "yta_over_troskel_m2" not in bas_data["manifest"]["matvarden"]
    assert bas_html.decode("utf-8").count("data:image/png;base64,") == 1

    # Med skyfall_troskel_m = 0,20 m i md, html och docx
    d20_md, raw20_md = _anropa({"skyfall_troskel_m": 0.20}, fmt="md")
    md_txt = raw20_md.decode("utf-8")
    assert d20_md["manifest"]["parametrar"]["skyfall_troskel_m"] == pytest.approx(0.20)
    assert d20_md["manifest"]["matvarden"]["skyfall_troskel_m"] == pytest.approx(0.20)
    yta20 = float(d20_md["manifest"]["matvarden"]["yta_over_troskel_m2"])
    oversv = float(d20_md["manifest"]["matvarden"]["oversvammad_area_m2"])
    assert 0.0 <= yta20 <= oversv + 1e-6
    assert "yta_over_troskel_m2" in md_txt
    assert "Översvämmad yta ≥ 0,2 m" in md_txt
    assert "max_djup_troskel.png" in md_txt
    assert "Vattendjup ≥ 0,2 m" in md_txt

    _d20_html, raw20_html = _anropa({"skyfall_troskel_m": 0.20}, fmt="html")
    html_txt = raw20_html.decode("utf-8")
    assert html_txt.count("data:image/png;base64,") == 2
    assert 'src="max_djup_troskel.png"' not in html_txt
    assert "Översvämmad yta ≥ 0,2 m" in html_txt

    _d20_docx, raw20_docx = _anropa({"skyfall_troskel_m": 0.20}, fmt="docx")
    assert raw20_docx.startswith(b"PK")
    with zipfile.ZipFile(io.BytesIO(raw20_docx)) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    assert "Översvämmad yta ≥ 0,2 m" in doc_xml
    assert "max_djup_troskel.png" in doc_xml

    # Högre tröskel (via installningar.skyfall_troskel_m = 0,40 m) ger monoton (<=) tröskelyta
    d40_md, raw40_md = _anropa({"installningar": {"skyfall_troskel_m": 0.40}}, fmt="md")
    yta40 = float(d40_md["manifest"]["matvarden"]["yta_over_troskel_m2"])
    assert 0.0 <= yta40 <= yta20 + 1e-6
    assert "Översvämmad yta ≥ 0,4 m" in raw40_md.decode("utf-8")


# ------------------------------------------------------------------ 5. M6: Dokumentationssynk & A18-gräns


def test_m6_dokumentationssynk_057ac76_cx23_diskfynd_och_api_simulering_radgrans() -> None:
    api_sim_rader = len((REPO / "src/webb/api_simulering.py").read_text(encoding="utf-8").splitlines())
    assert api_sim_rader < 2000, f"A18-brott: api_simulering.py har {api_sim_rader} rader (>= 2000)"

    for rel in (
        "STATUS.md",
        "PLAN.md",
        "docs/VANTAR-PA-JOEL.md",
        "docs/ARKITEKTUR.md",
        "docs/CLAUDE-PROJEKT-PEKARE.md",
        "docs/GRENSTADNING.md",
    ):
        txt = (REPO / rel).read_text(encoding="utf-8")
        assert "057ac76" in txt, f"{rel} saknar uppdaterad referens till 057ac76"

    plan_txt = (REPO / "PLAN.md").read_text(encoding="utf-8")
    assert "| **Etapp 6A**" in plan_txt and "`#220`" in plan_txt
    assert "| **Etapp 6B**" in plan_txt and "`#221`" in plan_txt
    for etapp in ("Etapp 6A", "Etapp 6B"):
        rad = next(r for r in plan_txt.splitlines() if f"**{etapp}**" in r)
        assert "| **klar** |" in rad, f"{etapp} inte markerad som klar i PLAN.md: {rad}"

    for rel in ("docs/VANTAR-PA-JOEL.md", "STATUS.md"):
        txt = (REPO / rel).read_text(encoding="utf-8")
        assert "4,53 GB" in txt, f"{rel} saknar CX23-diskfyndet (4,53 GB)"
        assert "6,31 GB" in txt, f"{rel} saknar 6,31 GB över 17 geografiversioner"
        assert "floden-auto-uppdatera.sh" in txt, f"{rel} saknar orsak i floden-auto-uppdatera.sh"
