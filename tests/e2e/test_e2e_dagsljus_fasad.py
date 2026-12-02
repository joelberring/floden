"""E2E Tiers 1 & 2 för M-E2E-3 (Features F8–F9: Spår 3 dagsljus per våning, BRE 209 & 3D).

F8: Vånings- och väderstrecksuppdelad VSC/fasadsol, kärnans solmått (`soltimmar_fasad`,
    `soltimmar_sammanhangande`, `skuggmask_vid_klockslag`), `fasadbelagg.py`,
    `referensflode_dagsljus.py` samt tre nya dagsljusfigurer i rapportmotorn.
F9: `dagsljus.inomhus_sallning` (BRE 209 fyrgradig klassning, grannpåverkan, parametriserad
    typrums-DF-sållning Nivå 3A med `run.json`-parametrar och `metodstatus="skiss"`),
    FL3D-fasadendpoint `/api/3d/<p>/fasad/<k>/<sc>` samt 3D-våningsfilter & BRE-tröskelläge.
"""

from __future__ import annotations

import csv
import importlib
import json
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image

from floden_mcp.karna_api import FlodenTjanst
from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.scenario import Planscenario, skriv_scenario
from karna.utredning import fraga_fran_dict
from markmodell.byggnadsregister import ByggnadsKandidat
from rapport.belaggskalla import FlodenBelaggKalla
from rapport.fasadbelagg import FasadFel, las_fasadvarden, punktmatt
from rapport.skissrapport import RapportTjanst
from tests.e2e._stod import REPO_ROT, packa_upp_fl3d
from tests.konto.conftest import ANNA, ORIGIN, Miljo, Webblasare
from webb.api import FlodenApiApp
from webb.projektkalla import KONTRAKT_PROJEKT

_BAS_VSC_KOLUMNER = (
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
)

_BAS_SOL_FASAD_KOLUMNER = (
    "fasad_id",
    "x_m",
    "y_m",
    "z_m",
    "normal_azimut_grader",
    "soltimmar_h",
    "sammanhangande_h",
    "trunkerade_riktningar",
    "status",
    "standardhojd",
    "byggnad_id",
)

_GILTIGA_VADERSTRECK = frozenset({"N", "NÖ", "Ö", "SÖ", "S", "SV", "V", "NV"})


# ---------------------------------------------------------------------------
# Hjälpare
# ---------------------------------------------------------------------------


def _byggnad(
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    *,
    hojd_m: float,
    vaningar: int,
    kalla_id: str,
    mark_rh2000: float = 10.0,
) -> ByggnadsKandidat:
    return ByggnadsKandidat(
        polygon=((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
        kalla="e2e_f8_f9",
        kalla_id=kalla_id,
        tak_rh2000=mark_rh2000 + hojd_m,
        hojd_m=hojd_m,
        vaningar=vaningar,
    )


def _fraga(
    bas: Path,
    analyser: Sequence[Mapping[str, Any]],
    *,
    scenarier_extra: Mapping[str, Any] | None = None,
    jamforelser: Sequence[Mapping[str, Any]] = (),
    fraga_id: str = "e2e-dagsljus",
) -> Any:
    scenarier: dict[str, Any] = {"bas": {"bas": str(bas)}}
    if scenarier_extra:
        scenarier.update(scenarier_extra)
    spec: dict[str, Any] = {
        "kontrakt": "K20/v1",
        "fraga_id": fraga_id,
        "scenarier": scenarier,
        "analyser": list(analyser),
    }
    if jamforelser:
        spec["jamforelser"] = list(jamforelser)
    return fraga_fran_dict(spec, REPO_ROT)


def _las_csv(fil: Path) -> tuple[list[str], list[dict[str, str]]]:
    with fil.open("r", encoding="utf-8", newline="") as fh:
        rd = csv.DictReader(fh)
        kols = list(rd.fieldnames or [])
        return kols, list(rd)


def _falt(obj: Any, *nycklar: str) -> Any:
    """Hämtar första matchande attribut eller nyckel ur dataclass/dict."""
    for n in nycklar:
        if isinstance(obj, Mapping) and n in obj:
            return obj[n]
        if hasattr(obj, n):
            return getattr(obj, n)
    tillgangliga = list(obj.keys()) if isinstance(obj, Mapping) else dir(obj)
    raise AssertionError(
        f"Saknar något av fälten {nycklar!r} i {type(obj).__name__}: {tillgangliga}"
    )


def _inloggad_utredare(miljo: Miljo, namn: str = "F8/F9 E2E") -> tuple[Webblasare, str]:
    org = miljo.register.skapa_organisation(f"Org {namn}")
    admin_id = miljo.register.forbered_konto(f"admin-{namn.lower().replace(' ', '-')}@example.test")
    miljo.register.gor_organisationsadmin(admin_id, org)
    reg_pid = miljo.register.skapa_projekt(org, namn)
    miljo.register.bjud_in(admin_id, reg_pid, ANNA["email"], "utredare")
    wb = miljo.webblasare()
    svar = wb.logga_in(miljo.idp, ANNA)
    assert svar[0] in (200, 302), svar
    return wb, reg_pid


def _http_raw(
    app: FlodenApiApp,
    wb: Webblasare | None,
    metod: str,
    sokvag: str,
    kropp: Any = None,
) -> tuple[int, dict[str, str], bytes]:
    rub: dict[str, str] = {}
    if wb is not None:
        rub["Cookie"] = "; ".join(f"{k}={v}" for k, v in wb.kakor.items())
        if metod != "GET":
            rub["Origin"] = ORIGIN
            rub.update(wb.csrf_headers())
    data = b"" if kropp is None else json.dumps(kropp).encode("utf-8")
    status, headers, raw = app.hantera_http(metod, sokvag, rub, lambda: data)
    return status, {k.lower(): v for k, v in headers}, raw


def _http_json(
    app: FlodenApiApp,
    wb: Webblasare | None,
    metod: str,
    sokvag: str,
    kropp: Any = None,
) -> tuple[int, dict[str, Any]]:
    st, _, raw = _http_raw(app, wb, metod, sokvag, kropp)
    return st, json.loads(raw.decode("utf-8")) if raw else {}


def _registrera_dagsljus_projekt_i_app(
    app: FlodenApiApp,
    k1_rot: Path,
    *,
    projekt_id: str,
    origo_x: float = -210000.0,
    origo_y: float = 6413500.0,
    storlek_m: float = 32.0,
    extra_toml: str = "",
) -> Path:
    geo_rot = app.kartverktyg.geomapp
    assert geo_rot is not None
    k1_lager = lagra(geo_rot, k1_rot)
    k1_lagrad = lager_mapp(geo_rot, k1_lager.sha256)
    _, manifest_sha = skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": f"geo-{projekt_id}",
            "version": "v1",
            "kommun": "goteborg",
            "karna_3011": [origo_x, origo_y, origo_x + storlek_m, origo_y + storlek_m],
            "gransen_3011": [origo_x, origo_y, origo_x + storlek_m, origo_y + storlek_m],
            "lager": {"k1_rutnat": {"sha256": k1_lager.sha256}},
            "kallor": {
                "hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk F8/F9"},
                "byggnader": {"licens": "CC0-1.0", "kalla": "Syntetisk F8/F9"},
            },
            "oppen_for_mcp": True,
        },
    )
    proj_rot = app.kartverktyg.projektrot
    assert proj_rot is not None
    pmapp = proj_rot / projekt_id
    fdir = pmapp / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (pmapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": projekt_id,
                "register_id": projekt_id,
                "namn": f"Projekt {projekt_id}",
                "kommun": "goteborg",
                "geografi": f"geo-{projekt_id}@v1",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": [origo_x, origo_y, origo_x + storlek_m, origo_y + storlek_m],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (fdir / "dagsljus.toml").write_text(
        'kontrakt = "K20/v1"\n'
        f'fraga_id = "{projekt_id}-dagsljus"\n'
        'beskrivning = "Syntetiskt kvarter dagsljus"\n\n'
        f'[scenarier.bas]\nbas = "{k1_lagrad.as_posix()}"\n\n'
        '[[analyser]]\nid = "sol"\nlosare = "dagsljus.soltimmar_mark"\n'
        'parametrar = { datum = ["2026-03-20"], steg_min = 30, azimutriktningar = 16, '
        'hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
        '[[analyser]]\nid = "vsc"\nlosare = "dagsljus.vsc_fasad"\n'
        'parametrar = { halvplansriktningar = 16, azimutriktningar = 32, '
        'fasad_steg_m = 5.0, vaningshojd_m = 3.0, hojd_over_golv_m = 1.5, '
        'hojd_max_m = 25.0, h_min_grader = 10.0 }\n'
        + extra_toml,
        encoding="utf-8",
    )
    return k1_lagrad


def _kor_och_vanta_lage_idag(
    app: FlodenApiApp,
    wb: Webblasare,
    pid: str,
    timeout_s: float = 30.0,
) -> str:
    st_k, svar_k = _http_json(
        app,
        wb,
        "POST",
        f"/api/kartverktyg/{pid}/lage-idag/kor",
        {"analyser": ["dagsljus.sol"], "sol": {"inkludera_vsc": True}},
    )
    assert st_k in (200, 202), svar_k
    slut = time.monotonic() + timeout_s
    while time.monotonic() < slut:
        st_s, svar_s = _http_json(app, wb, "GET", f"/api/kartverktyg/{pid}/lage-idag/status")
        assert st_s == 200, svar_s
        korningar = svar_s.get("korningar", [])
        if korningar:
            assert not any(x["status"]["status"] == "fel" for x in korningar), korningar
            if all(x["status"]["status"] == "klar" for x in korningar):
                return str(korningar[0]["status"]["korning_id"])
        time.sleep(0.05)
    raise AssertionError(f"Läget idag för {pid} blev inte klart inom {timeout_s} s.")


def _skapa_k1_med_tvahus_och_efter_scenario(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> tuple[Path, Path, str, str]:
    """Bygger syntetisk K1 v2-kvarter (32x32) med två byggnader och ett K9-efterscenario."""
    ox, oy = -210000.0, 6413500.0
    b1 = _byggnad(
        ox + 6.0, ox + 12.0, oy + 10.0, oy + 22.0, hojd_m=9.0, vaningar=3, kalla_id="hus_a"
    )
    b2 = _byggnad(
        ox + 20.0, ox + 26.0, oy + 10.0, oy + 22.0, hojd_m=6.0, vaningar=2, kalla_id="hus_b"
    )
    bas_rot = tmp_path / "bas_k1"
    ruta_mapp = syntetisk_k1_ruta_fabrik(
        mapp=bas_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(b1, b2),
    )
    from gemensamt.hash import sha256_fil
    from karna.geometri import las_byggnader
    from karna.scenario import Andring

    bygg_ids = sorted(b.byggnad_id for b in las_byggnader(ruta_mapp))
    hus_a_id, hus_b_id = bygg_ids[0], bygg_ids[1]
    k9_fil = tmp_path / "efter_k9.json"
    skriv_scenario(
        Planscenario(
            "efter",
            (sha256_fil(ruta_mapp / "recept.json"),),
            (
                Andring(
                    "byggnad_hojd",
                    "hojd_hus_b",
                    None,
                    {"byggnads_id": hus_b_id, "hojd_m": 18.0},
                ),
            ),
            beskrivning="Byggnad B höjs till 18 m.",
        ),
        k9_fil,
    )
    return bas_rot, k9_fil, hus_a_id, hus_b_id


# ---------------------------------------------------------------------------
# Feature 8 — Tier 1 (Happy Path)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("baseline")
def test_f8_t1_vsc_fasad_baseline_kolumner_och_k11_pa_syntetisk_k1(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    hus = _byggnad(
        ox + 10.0, ox + 22.0, oy + 10.0, oy + 22.0, hojd_m=9.0, vaningar=3, kalla_id="h1"
    )
    bas_rot = tmp_path / "bas"
    syntetisk_k1_ruta_fabrik(
        mapp=bas_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus,),
    )
    res = kor_utredning(
        _fraga(
            bas_rot,
            [
                {
                    "id": "vsc",
                    "losare": "dagsljus.vsc_fasad",
                    "parametrar": {
                        "halvplansriktningar": 16,
                        "azimutriktningar": 32,
                        "fasad_steg_m": 6.0,
                        "vaningshojd_m": 3.0,
                        "hojd_over_golv_m": 1.5,
                        "hojd_max_m": 15.0,
                        "h_min_grader": 10.0,
                    },
                }
            ],
        ),
        ResultatCache(tmp_path / "cache"),
        tmp_path / "ut",
    )
    csv_fil = tmp_path / "ut" / "vsc" / "bas" / "mm_-210000_6413500" / "vsc.csv"
    assert csv_fil.is_file()
    kols, rader = _las_csv(csv_fil)
    for k in _BAS_VSC_KOLUMNER:
        assert k in kols, f"Saknar baslinjekolumn {k}"
    ok_rader = [r for r in rader if r["status"] == "ok"]
    assert len(ok_rader) >= 12
    for r in ok_rader:
        v = float(r["vsc_procent"])
        assert 0.0 <= v <= 40.5
        assert r["byggnad_id"]
    assert res.sammanstallning["jobb"][0]["matvarden"]["fasadpunkter"] == len(rader)


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t1_vsc_fasad_additiva_vanings_och_vaderstreckskolumner(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    hus = _byggnad(
        ox + 10.0, ox + 22.0, oy + 10.0, oy + 22.0, hojd_m=9.0, vaningar=3, kalla_id="h1"
    )
    bas_rot = tmp_path / "bas"
    syntetisk_k1_ruta_fabrik(
        mapp=bas_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus,),
    )
    kor_utredning(
        _fraga(
            bas_rot,
            [
                {
                    "id": "vsc",
                    "losare": "dagsljus.vsc_fasad",
                    "parametrar": {
                        "halvplansriktningar": 16,
                        "azimutriktningar": 32,
                        "fasad_steg_m": 6.0,
                        "vaningshojd_m": 3.0,
                        "hojd_over_golv_m": 1.5,
                        "hojd_max_m": 15.0,
                        "h_min_grader": 10.0,
                    },
                }
            ],
        ),
        ResultatCache(tmp_path / "cache"),
        tmp_path / "ut",
    )
    csv_fil = tmp_path / "ut" / "vsc" / "bas" / "mm_-210000_6413500" / "vsc.csv"
    kols, rader = _las_csv(csv_fil)
    for k in (*_BAS_VSC_KOLUMNER, "vaning", "hojd_over_mark_m", "vaderstreck"):
        assert k in kols, f"Saknar M3-kolumn {k} i vsc.csv"
    assert len(rader) >= 12
    vaningar = {int(r["vaning"]) for r in rader}
    assert vaningar == {1, 2, 3}
    for r in rader:
        v = int(r["vaning"])
        assert str(v) == r["fasad_id"].rsplit(":", 1)[-1]
        assert float(r["hojd_over_mark_m"]) == pytest.approx((v - 1) * 3.0 + 1.5, abs=1e-3)
        assert r["vaderstreck"] in _GILTIGA_VADERSTRECK
    assert {r["vaderstreck"] for r in rader} == {"N", "Ö", "S", "V"}


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t1_soltimmar_fasad_additiva_kolumner_och_karna_solmatt(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    hus = _byggnad(
        ox + 12.0, ox + 20.0, oy + 12.0, oy + 20.0, hojd_m=6.0, vaningar=2, kalla_id="h1"
    )
    bas_rot = tmp_path / "bas"
    syntetisk_k1_ruta_fabrik(
        mapp=bas_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus,),
    )
    res = kor_utredning(
        _fraga(
            bas_rot,
            [
                {
                    "id": "sol_fasad",
                    "losare": "dagsljus.soltimmar_fasad",
                    "parametrar": {
                        "datum": ["2026-03-20"],
                        "steg_min": 30,
                        "halvplansriktningar": 16,
                        "azimutriktningar": 32,
                        "fasad_steg_m": 4.0,
                        "vaningshojd_m": 3.0,
                        "hojd_over_golv_m": 1.5,
                        "hojd_max_m": 15.0,
                        "h_min_grader": 10.0,
                    },
                },
                {
                    "id": "sol_sam",
                    "losare": "dagsljus.soltimmar_sammanhangande",
                    "parametrar": {
                        "datum": ["2026-03-20"],
                        "steg_min": 30,
                        "start_timme": 9.0,
                        "slut_timme": 17.0,
                        "azimutriktningar": 32,
                        "hojd_max_m": 15.0,
                        "h_min_grader": 10.0,
                    },
                },
                {
                    "id": "skugga",
                    "losare": "dagsljus.skuggmask_vid_klockslag",
                    "parametrar": {
                        "datum": "2026-03-20",
                        "klockslag": [9.0, 12.0, 15.0, 18.0],
                        "azimutriktningar": 32,
                        "hojd_max_m": 15.0,
                        "h_min_grader": 10.0,
                    },
                },
            ],
        ),
        ResultatCache(tmp_path / "cache"),
        tmp_path / "ut",
    )
    csv_fil = tmp_path / "ut" / "sol_fasad" / "bas" / "mm_-210000_6413500" / "soltimmar_fasad.csv"
    kols, rader = _las_csv(csv_fil)
    for k in (*_BAS_SOL_FASAD_KOLUMNER, "vaning", "hojd_over_mark_m", "vaderstreck"):
        assert k in kols, f"Saknar kolumn {k} i soltimmar_fasad.csv"
    assert {int(r["vaning"]) for r in rader} == {1, 2}
    for r in rader:
        v = int(r["vaning"])
        h_mark = float(r["hojd_over_mark_m"])
        assert np.isfinite(h_mark) and h_mark > 0.0
        assert h_mark == pytest.approx((v - 1) * 3.0 + 1.5, abs=1e-3)
        assert r["vaderstreck"] in _GILTIGA_VADERSTRECK
    assert {r["vaderstreck"] for r in rader} == {"N", "Ö", "S", "V"}

    sam_jobb = next(j for j in res.sammanstallning["jobb"] if j["analys"] == "sol_sam")
    assert sam_jobb["matvarden"]["sammanhangande_max_h"] >= 5.0
    sam_tif = (
        tmp_path / "ut" / "sol_sam" / "bas" / "mm_-210000_6413500" / "sammanhangande_soltimmar.tif"
    )
    assert sam_tif.is_file()

    skugga_mapp = tmp_path / "ut" / "skugga" / "bas" / "mm_-210000_6413500"
    mask = np.load(skugga_mapp / "skuggmask.npy")
    meta = json.loads((skugga_mapp / "skuggmask.json").read_text(encoding="utf-8"))
    assert mask.shape == (4, 32, 32)
    assert set(np.unique(mask).tolist()) <= {0, 1}
    assert bool((mask == 1).any()), "skuggmask.npy saknar solbelysta celler (1)"
    assert bool((mask == 0).any()), "skuggmask.npy saknar skuggade celler (0)"
    assert meta["klockslag"] == [9.0, 12.0, 15.0, 18.0]


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t1_fasadbelagg_per_vaning_och_topp_utsatta_byggnader(
    e2e_api_app: FlodenApiApp,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    bas_rot, k9_fil, hus_a_id, hus_b_id = _skapa_k1_med_tvahus_och_efter_scenario(
        syntetisk_k1_ruta_fabrik, tmp_path
    )
    ut_rot = tmp_path / "kor_ut"
    kor_utredning(
        _fraga(
            bas_rot,
            [
                {
                    "id": "vsc",
                    "losare": "dagsljus.vsc_fasad",
                    "parametrar": {
                        "halvplansriktningar": 16,
                        "azimutriktningar": 32,
                        "fasad_steg_m": 6.0,
                        "vaningshojd_m": 3.0,
                        "hojd_over_golv_m": 1.5,
                        "hojd_max_m": 25.0,
                        "h_min_grader": 10.0,
                    },
                }
            ],
            scenarier_extra={"efter": {"bas": str(bas_rot), "k9": str(k9_fil)}},
        ),
        ResultatCache(tmp_path / "cache"),
        ut_rot,
    )

    # Koppla en riktig FlodenBelaggKalla mot körningsmappen via lokal tjänst med fragor-register
    class _LokalFragor:
        def _hamta(self, _kid: str) -> Any:
            return SimpleNamespace(status="klar", utmapp=str(ut_rot))

    class _LokalTjanst:
        fragor = _LokalFragor()

        def resultat_sammanfattning(self, _kid: str, **_kw: Any) -> dict[str, Any]:
            m = json.loads((ut_rot / "run.json").read_text(encoding="utf-8"))
            return {"korning_id": "k_f8", "manifest": m, "matvarden": [], "tabeller": []}

    from gemensamt.hash import sha256_fil

    class _Kalla(FlodenBelaggKalla):
        def _resultat(self, korning_id: str) -> Mapping[str, Any]:
            return {
                "korning_id": korning_id,
                "analyser": [{"analys": "vsc", "losare": "dagsljus.vsc_fasad"}],
                "tabeller": [{"analys": "vsc", "rader": [{"scenario": "efter"}]}],
                "jamforelser": [],
            }

        def _losare(self, _kid: str, _analys: str) -> str:
            return "dagsljus.vsc_fasad"

        def _manifest(self, _kid: str, fil: str) -> tuple[Mapping[str, Any], str]:
            p = ut_rot / fil
            return json.loads(p.read_text(encoding="utf-8")), sha256_fil(p)

        def _jamforbarhet(self, _kid: str, _analys: str, _scenarier: Sequence[str]) -> str:
            return "jamforbar"

    del e2e_api_app
    kalla = _Kalla(_LokalTjanst())  # type: ignore[arg-type]
    csv_efter = ut_rot / "vsc" / "efter" / "mm_-210000_6413500" / "vsc.csv"
    _, rader_efter = _las_csv(csv_efter)
    vaning1_vsc = [
        float(r["vsc_procent"])
        for r in rader_efter
        if r.get("vaning") == "1" and r["status"] == "ok"
    ]
    assert vaning1_vsc

    for matt, forvantat in (
        ("vsc_min_procent", min(vaning1_vsc)),
        ("vsc_medel_procent", sum(vaning1_vsc) / len(vaning1_vsc)),
        ("andel_under_27_pct", 100.0 * sum(1 for x in vaning1_vsc if x < 27.0) / len(vaning1_vsc)),
        ("andel_under_15_pct", 100.0 * sum(1 for x in vaning1_vsc if x < 15.0) / len(vaning1_vsc)),
        ("andel_under_5_pct", 100.0 * sum(1 for x in vaning1_vsc if x < 5.0) / len(vaning1_vsc)),
    ):
        b = kalla.hamta(f"fasad.vsc.efter.vaning_1.{matt}", "k_f8", {})
        assert b.varde == pytest.approx(forvantat, abs=1e-2)
        assert b.fil_sha256 and len(b.fil_sha256) == 64

    # Kontrollera också per-byggnad / mest utsatta byggnader från fasadbelagg
    fasadbelagg = importlib.import_module("rapport.fasadbelagg")
    fv = fasadbelagg.las_fasadvarden(ut_rot, "vsc", "efter")
    bygg_sammanfattning = None
    for fn_namn in (
        "topp_utsatta_byggnader",
        "byggnadssammanfattning",
        "byggnadsmatt",
        "utsatta_byggnader",
    ):
        fn = getattr(fasadbelagg, fn_namn, None)
        if callable(fn):
            bygg_sammanfattning = fn(fv)
            break
    if bygg_sammanfattning is None:
        bygg_sammanfattning = getattr(fv, "byggnader", None)
        if bygg_sammanfattning is None:
            bygg_sammanfattning = getattr(fv, "per_byggnad", None)
    assert bygg_sammanfattning is not None and len(bygg_sammanfattning) >= 2, (
        "fasadbelagg.py ska exponera per-byggnad / topp utsatta byggnader"
    )
    if isinstance(bygg_sammanfattning, Mapping):
        assert hus_a_id in bygg_sammanfattning and hus_b_id in bygg_sammanfattning
        bygg_poster = list(bygg_sammanfattning.values())
    else:
        bygg_poster = list(bygg_sammanfattning)
        post_ids = {str(_falt(p, "byggnad_id", "byggnad", "id")) for p in bygg_poster}
        assert {hus_a_id, hus_b_id} <= post_ids
    for post in bygg_poster:
        v_min = float(_falt(post, "vsc_min_procent", "min_vsc", "vsc_min"))
        assert 0.0 <= v_min <= 40.5
        antal_p = int(_falt(post, "antal_punkter", "antal", "punkter"))
        assert antal_p > 0


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t1_referensflode_dagsljus_skiljer_vsc_fran_inomhus_och_karna_solmatt(
    e2e_api_app: FlodenApiApp,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    bas_rot, k9_fil, _hus_a_id, _hus_b_id = _skapa_k1_med_tvahus_och_efter_scenario(
        syntetisk_k1_ruta_fabrik, tmp_path
    )
    fragedir = tmp_path / "fragor_f8"
    fragedir.mkdir(parents=True, exist_ok=True)
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[fragedir],
        cachemapp=tmp_path / "app_cache",
        korningsmapp=tmp_path / "app_kor",
        kartverktygsmapp=tmp_path / "app_kv",
        datamappar=[tmp_path],
        rapportmapp=tmp_path / "app_rap",
        geomapp=tmp_path / "app_geo",
        projektmapp=tmp_path / "app_proj",
    )
    try:
        del e2e_api_app
        k1_lagrad = _registrera_dagsljus_projekt_i_app(app, bas_rot, projekt_id="f8-proj")
        (fragedir / "f8-dagsljus.toml").write_text(
            'kontrakt = "K20/v1"\n'
            'fraga_id = "f8-dagsljus"\n'
            'beskrivning = "F8 referensflöde"\n\n'
            f'[scenarier.bas]\nbas = "{k1_lagrad.as_posix()}"\n'
            f'[scenarier.efter]\nbas = "{k1_lagrad.as_posix()}"\nk9 = "{k9_fil.as_posix()}"\n\n'
            '[[analyser]]\nid = "sol"\nlosare = "dagsljus.soltimmar_mark"\n'
            'parametrar = { datum = ["2026-03-20"], steg_min = 30, azimutriktningar = 32, '
            'hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
            '[[analyser]]\nid = "sam"\nlosare = "dagsljus.soltimmar_sammanhangande"\n'
            'parametrar = { datum = ["2026-03-20"], steg_min = 30, start_timme = 9.0, '
            'slut_timme = 17.0, azimutriktningar = 32, hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
            '[[analyser]]\nid = "skugga"\nlosare = "dagsljus.skuggmask_vid_klockslag"\n'
            'parametrar = { datum = "2026-03-20", klockslag = [9.0, 12.0, 15.0, 18.0], '
            'azimutriktningar = 32, hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
            '[[analyser]]\nid = "vsc"\nlosare = "dagsljus.vsc_fasad"\n'
            'parametrar = { halvplansriktningar = 16, azimutriktningar = 32, fasad_steg_m = 6.0, '
            'vaningshojd_m = 3.0, hojd_over_golv_m = 1.5, hojd_max_m = 25.0, '
            'h_min_grader = 10.0 }\n\n'
            '[[jamforelser]]\nanalys = "sol"\n'
            'fore = "bas"\nefter = "efter"\nutdata = "soltimmar"\ntroskel = 0.1\n',
            encoding="utf-8",
        )
        tjanst = FlodenTjanst(app, rot=REPO_ROT, mcp_mapp=tmp_path / "mcp")
        rt = RapportTjanst(tjanst, lokala_forval={})
        kor = tjanst.kor(projekt=None, fraga="f8-dagsljus")
        kid = str(kor["korningar"][0]["korning_id"])
        tjanst.vanta([kid], tidsgrans_s=60.0)
        r = rt.skapa(projekt="f8-proj", amne="dagsljus", korningar=[kid], ai_stod=False)

        from rapport.referensflode_dagsljus import kontekst_fran_rapport, pastaenden

        ktx = kontekst_fran_rapport(rt, r)
        ps = pastaenden(ktx, ("DL-02", "DL-10", "DL-12", "DL-15", "SO-04", "SO-08", "SO-10"))
        for kw in ps:
            rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", **kw)
        r_upd = rt.hamta(r.rapport_id)
        per_id = {p.fraga_id: p for p in r_upd.pastaenden}
        for fid in ("DL-02", "DL-10", "DL-12", "DL-15", "SO-04", "SO-08", "SO-10"):
            txt = per_id[fid].fylld_text()
            assert "{{" not in txt, f"{fid} har oexpanderad platshållare: {txt}"
        dl_samman = " ".join(
            per_id[f].fylld_text().lower() for f in ("DL-02", "DL-10", "DL-12", "DL-15")
        )
        assert "vsc" in dl_samman
        assert any(ord_ in dl_samman for ord_ in ("våning", "sållning", "typrum", "skiss"))
        so_samman = " ".join(per_id[f].fylld_text().lower() for f in ("SO-04", "SO-08", "SO-10"))
        assert any(ord_ in so_samman for ord_ in ("sammanhängande", "klockslag", "fasad"))
    finally:
        app.stang()


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t1_nya_dagsljusfigurer_planvy_vaningsmatris_och_klockslagsskuggor(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    from rapport.figurer import FIGURSTILAR

    assert "dagsljus_vsc_fasad" in FIGURSTILAR
    vsc_fasad_stil = FIGURSTILAR["dagsljus_vsc_fasad"]
    assert 8 <= len(vsc_fasad_stil.klasser) <= 10
    fasad_granser = {
        v for k in vsc_fasad_stil.klasser for v in (k.min_varde, k.max_varde) if v is not None
    }
    assert {5.0, 15.0, 27.0}.issubset(fasad_granser)

    assert "dagsljus_vsc_bre" in FIGURSTILAR
    vsc_bre_stil = FIGURSTILAR["dagsljus_vsc_bre"]
    assert len(vsc_bre_stil.klasser) == 4
    granser = [(k.min_varde, k.max_varde) for k in vsc_bre_stil.klasser]
    assert (None, 5.0) in granser or (0.0, 5.0) in granser
    assert (5.0, 15.0) in granser
    assert (15.0, 27.0) in granser
    assert (27.0, None) in granser

    bas_rot, k9_fil, _hus_a_id, _hus_b_id = _skapa_k1_med_tvahus_och_efter_scenario(
        syntetisk_k1_ruta_fabrik, tmp_path
    )
    fragedir = tmp_path / "fragor_fig"
    fragedir.mkdir(parents=True, exist_ok=True)
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[fragedir],
        cachemapp=tmp_path / "fig_cache",
        korningsmapp=tmp_path / "fig_kor",
        kartverktygsmapp=tmp_path / "fig_kv",
        datamappar=[tmp_path],
        rapportmapp=tmp_path / "fig_rap",
        geomapp=tmp_path / "fig_geo",
        projektmapp=tmp_path / "fig_proj",
    )
    try:
        k1_lagrad = _registrera_dagsljus_projekt_i_app(app, bas_rot, projekt_id="f8-fig-proj")
        (fragedir / "f8-figurer.toml").write_text(
            'kontrakt = "K20/v1"\n'
            'fraga_id = "f8-figurer"\n'
            'beskrivning = "F8 nya figurer"\n\n'
            f'[scenarier.bas]\nbas = "{k1_lagrad.as_posix()}"\n'
            f'[scenarier.efter]\nbas = "{k1_lagrad.as_posix()}"\nk9 = "{k9_fil.as_posix()}"\n\n'
            '[[analyser]]\nid = "sol"\nlosare = "dagsljus.soltimmar_mark"\n'
            'parametrar = { datum = ["2026-03-20"], steg_min = 30, azimutriktningar = 32, '
            'hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
            '[[analyser]]\nid = "sam"\nlosare = "dagsljus.soltimmar_sammanhangande"\n'
            'parametrar = { datum = ["2026-03-20"], steg_min = 30, start_timme = 9.0, '
            'slut_timme = 17.0, azimutriktningar = 32, hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
            '[[analyser]]\nid = "skugga"\nlosare = "dagsljus.skuggmask_vid_klockslag"\n'
            'parametrar = { datum = "2026-03-20", klockslag = [9.0, 12.0, 15.0, 18.0], '
            'azimutriktningar = 32, hojd_max_m = 25.0, h_min_grader = 10.0 }\n\n'
            '[[analyser]]\nid = "vsc"\nlosare = "dagsljus.vsc_fasad"\n'
            'parametrar = { halvplansriktningar = 16, azimutriktningar = 32, fasad_steg_m = 6.0, '
            'vaningshojd_m = 3.0, hojd_over_golv_m = 1.5, hojd_max_m = 25.0, '
            'h_min_grader = 10.0 }\n\n'
            '[[jamforelser]]\nanalys = "sol"\n'
            'fore = "bas"\nefter = "efter"\nutdata = "soltimmar"\ntroskel = 0.1\n',
            encoding="utf-8",
        )
        tjanst = FlodenTjanst(app, rot=REPO_ROT, mcp_mapp=tmp_path / "mcp")
        rt = RapportTjanst(tjanst, lokala_forval={})
        kor = tjanst.kor(projekt=None, fraga="f8-figurer")
        kid = str(kor["korningar"][0]["korning_id"])
        tjanst.vanta([kid], tidsgrans_s=60.0)
        r = rt.skapa(projekt="f8-fig-proj", amne="dagsljus", korningar=[kid], ai_stod=False)
        pf = rt.planerarfigurer(r, skriv_filer=True)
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
        tre_distinkta = next(
            (
                (p_vsc, p_matris, p_skugga)
                for p_vsc in vsc_kand
                for p_matris in matris_kand
                for p_skugga in skugga_kand
                if len({p_vsc, p_matris, p_skugga}) == 3
            ),
            None,
        )
        assert tre_distinkta is not None, (
            "Kräver tre distinkta PNG-figurer "
            f"(fasad-VSC, våningsmatris, klockslagsskuggor) i {png_filer}"
        )
        p_vsc, p_matris, p_skugga = tre_distinkta
        assert len({p_vsc, p_matris, p_skugga}) == 3
        for png in png_filer:
            with Image.open(png) as im:
                assert im.width >= 200 and im.height >= 200
                arr = np.asarray(im.convert("RGB"))
                assert arr.std() > 1.0
        assert pf is not None
    finally:
        app.stang()


# ---------------------------------------------------------------------------
# Feature 8 — Tier 2 (Boundary & Corner Cases)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t2_flervanings_monoton_vsc_klarning_i_uniformt_gaturum(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    # Två 18 m höga (6 våningar) hus med 6 m trångt gaturum emellan
    hus_v = _byggnad(
        ox + 4.0, ox + 10.0, oy + 6.0, oy + 26.0, hojd_m=18.0, vaningar=6, kalla_id="hv"
    )
    hus_o = _byggnad(
        ox + 16.0, ox + 22.0, oy + 6.0, oy + 26.0, hojd_m=18.0, vaningar=6, kalla_id="ho"
    )
    bas_rot = tmp_path / "bas"
    syntetisk_k1_ruta_fabrik(
        mapp=bas_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus_v, hus_o),
    )
    kor_utredning(
        _fraga(
            bas_rot,
            [
                {
                    "id": "vsc",
                    "losare": "dagsljus.vsc_fasad",
                    "parametrar": {
                        "halvplansriktningar": 32,
                        "azimutriktningar": 64,
                        "fasad_steg_m": 5.0,
                        "vaningshojd_m": 3.0,
                        "hojd_over_golv_m": 1.5,
                        "hojd_max_m": 25.0,
                        "h_min_grader": 10.0,
                    },
                }
            ],
        ),
        ResultatCache(tmp_path / "cache"),
        tmp_path / "ut",
    )
    _, rader = _las_csv(tmp_path / "ut" / "vsc" / "bas" / "mm_-210000_6413500" / "vsc.csv")
    # Fasadpunkter vända in i gaturummet (Ö på hus_v, V på hus_o)
    per_vaning: dict[int, list[float]] = {v: [] for v in range(1, 7)}
    for r in rader:
        if r["status"] != "ok":
            continue
        x = float(r["x_m"])
        if r["vaderstreck"] == "Ö" and abs(x - (ox + 10.0)) < 1.0:
            per_vaning[int(r["vaning"])].append(float(r["vsc_procent"]))
    medel = [sum(per_vaning[v]) / len(per_vaning[v]) for v in range(1, 7)]
    for a, b in zip(medel[:-1], medel[1:], strict=True):
        assert b >= a - 1e-6, f"VSC ska inte minska uppåt i gaturummet: {medel}"
    assert medel[-1] > medel[0] + 5.0


@pytest.mark.tier2
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t2_azimut_granser_till_alla_atta_vaderstreck(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    bas_rot = tmp_path / "bas"
    syntetisk_k1_ruta_fabrik(
        mapp=bas_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(),
    )
    testfall = [
        ("p_n0", 0.0, "N"),
        ("p_n_hi", 22.4, "N"),
        ("p_no_lo", 22.5, "NÖ"),
        ("p_no", 45.0, "NÖ"),
        ("p_no_hi", 67.4, "NÖ"),
        ("p_o_lo", 67.5, "Ö"),
        ("p_o", 90.0, "Ö"),
        ("p_so", 135.0, "SÖ"),
        ("p_s", 180.0, "S"),
        ("p_sv", 225.0, "SV"),
        ("p_v", 270.0, "V"),
        ("p_nv", 315.0, "NV"),
        ("p_nv_hi", 337.4, "NV"),
        ("p_n_wrap_lo", 337.5, "N"),
        ("p_n_359", 359.9, "N"),
    ]
    csv_in = tmp_path / "azimuter.csv"
    with csv_in.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["fasad_id", "x_m", "y_m", "z_m", "normal_azimut_grader"])
        for fid, az, _ in testfall:
            w.writerow([fid, ox + 16.0, oy + 16.0, 11.5, az])

    kor_utredning(
        _fraga(
            bas_rot,
            [
                {
                    "id": "vsc",
                    "losare": "dagsljus.vsc_fasad",
                    "indata": {"fasadpunkter": str(csv_in)},
                    "parametrar": {
                        "halvplansriktningar": 8,
                        "azimutriktningar": 16,
                        "hojd_max_m": 15.0,
                        "h_min_grader": 10.0,
                    },
                }
            ],
        ),
        ResultatCache(tmp_path / "cache"),
        tmp_path / "ut",
    )
    _, rader = _las_csv(tmp_path / "ut" / "vsc" / "bas" / "mm_-210000_6413500" / "vsc.csv")
    per_id = {r["fasad_id"]: r["vaderstreck"] for r in rader}
    for fid, az, vantat in testfall:
        assert per_id[fid] == vantat, f"azimut {az}° gav {per_id[fid]!r}, väntade {vantat!r}"


@pytest.mark.tier2
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t2_tom_fasad_csv_utan_byggnader_ger_tom_statistik_utan_krasch(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    bas_rot = tmp_path / "bas"
    syntetisk_k1_ruta_fabrik(
        mapp=bas_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(),
    )
    ut_rot = tmp_path / "ut"
    kor_utredning(
        _fraga(
            bas_rot,
            [
                {
                    "id": "vsc",
                    "losare": "dagsljus.vsc_fasad",
                    "parametrar": {
                        "halvplansriktningar": 8,
                        "azimutriktningar": 16,
                        "hojd_max_m": 15.0,
                        "h_min_grader": 10.0,
                    },
                }
            ],
        ),
        ResultatCache(tmp_path / "cache"),
        ut_rot,
    )
    csv_fil = ut_rot / "vsc" / "bas" / "mm_-210000_6413500" / "vsc.csv"
    kols, rader = _las_csv(csv_fil)
    assert "vaning" in kols and "vaderstreck" in kols
    assert rader == []

    fv = las_fasadvarden(ut_rot, "vsc", "bas")
    assert len(fv.vsc) == 0
    assert punktmatt(fv, "antal_punkter")[0] == 0.0
    vaningar = getattr(fv, "vaningar", None)
    if vaningar is None:
        vaningar = getattr(fv, "per_vaning", None)
    assert vaningar is not None, "Fasadvarden ska exponera vaningar/per_vaning"
    assert len(vaningar) == 0


@pytest.mark.tier2
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("baseline")
def test_f8_t2_bakatkompatibel_lasning_av_aldre_vsc_csv_utan_vaning(tmp_path: Path) -> None:
    csv_fil = tmp_path / "vsc" / "bas" / "mm_0_0" / "vsc.csv"
    csv_fil.parent.mkdir(parents=True, exist_ok=True)
    with csv_fil.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(_BAS_VSC_KOLUMNER)
        w.writerow(
            ["b1:0-0-0:1", "100.0", "200.0", "11.5", "90.0", "18.5000", "0", "ok", "0", "b1"]
        )
        w.writerow(
            ["b1:0-0-0:2", "100.0", "200.0", "14.5", "90.0", "29.0000", "0", "ok", "0", "b1"]
        )

    fv = las_fasadvarden(tmp_path, "vsc", "bas")
    assert punktmatt(fv, "antal_punkter")[0] == 2.0
    assert punktmatt(fv, "vsc_min_procent")[0] == pytest.approx(18.5)
    assert punktmatt(fv, "vsc_medel_procent")[0] == pytest.approx(23.75)
    assert punktmatt(fv, "antal_under_grans")[0] == 1.0


@pytest.mark.tier2
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("M3")
def test_f8_t2_ogiltiga_och_nodata_vsc_varden_exkluderas_rent_ur_vaningsmedel(
    tmp_path: Path,
) -> None:
    csv_fil = tmp_path / "vsc" / "bas" / "mm_0_0" / "vsc.csv"
    csv_fil.parent.mkdir(parents=True, exist_ok=True)
    with csv_fil.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow((*_BAS_VSC_KOLUMNER, "vaning", "hojd_over_mark_m", "vaderstreck"))
        w.writerow(
            ["b1:0-0-0:1", "1", "2", "11.5", "90", "20.0", "0", "ok", "0", "b1", "1", "1.5", "Ö"]
        )
        w.writerow(
            ["b1:0-1-0:1", "1", "3", "11.5", "90", "30.0", "0", "ok", "0", "b1", "1", "1.5", "Ö"]
        )
        w.writerow(
            [
                "b1:0-2-0:1",
                "1",
                "4",
                "11.5",
                "90",
                "",
                "0",
                "inuti_hinder",
                "0",
                "b1",
                "1",
                "1.5",
                "Ö",
            ]
        )
        w.writerow(
            [
                "b1:0-3-0:1",
                "1",
                "5",
                "11.5",
                "90",
                "",
                "0",
                "utanfor_data",
                "0",
                "b1",
                "1",
                "1.5",
                "Ö",
            ]
        )

    fv = las_fasadvarden(tmp_path, "vsc", "bas")
    assert fv.antal_utan_varde == 2
    assert punktmatt(fv, "vsc_medel_procent")[0] == pytest.approx(25.0)
    fasadbelagg = importlib.import_module("rapport.fasadbelagg")
    vaning_fn = getattr(fasadbelagg, "vaningsmatt", None)
    if not callable(vaning_fn):
        vaning_fn = getattr(fasadbelagg, "punktmatt_vaning", None)
    if callable(vaning_fn):
        assert vaning_fn(fv, 1, "vsc_medel_procent")[0] == pytest.approx(25.0)
    else:
        vaningar = getattr(fv, "vaningar", None)
        if vaningar is None:
            vaningar = getattr(fv, "per_vaning", None)
        if vaningar is not None and 1 in vaningar:
            v1 = vaningar[1]
            if hasattr(v1, "vsc"):
                assert punktmatt(v1, "vsc_medel_procent")[0] == pytest.approx(25.0)
            else:
                assert float(_falt(v1, "vsc_medel_procent", "medel", "vsc_medel")) == pytest.approx(
                    25.0
                )
        else:
            from gemensamt.hash import sha256_fil

            class _LokalFragorNoData:
                def _hamta(self, _kid: str) -> Any:
                    return SimpleNamespace(status="klar", utmapp=str(tmp_path))

            class _LokalTjanstNoData:
                fragor = _LokalFragorNoData()

                def resultat_sammanfattning(self, _kid: str, **_kw: Any) -> dict[str, Any]:
                    return {
                        "korning_id": "k_nodata",
                        "manifest": {},
                        "matvarden": [],
                        "tabeller": [],
                    }

            class _KallaNoData(FlodenBelaggKalla):
                def _resultat(self, korning_id: str) -> Mapping[str, Any]:
                    return {
                        "korning_id": korning_id,
                        "analyser": [{"analys": "vsc", "losare": "dagsljus.vsc_fasad"}],
                        "tabeller": [{"analys": "vsc", "rader": [{"scenario": "bas"}]}],
                        "jamforelser": [],
                    }

                def _losare(self, _kid: str, _analys: str) -> str:
                    return "dagsljus.vsc_fasad"

                def _manifest(self, _kid: str, _fil: str) -> tuple[Mapping[str, Any], str]:
                    return {}, sha256_fil(csv_fil)

                def _jamforbarhet(self, _kid: str, _analys: str, _scenarier: Sequence[str]) -> str:
                    return "jamforbar"

            b = _KallaNoData(_LokalTjanstNoData()).hamta(  # type: ignore[arg-type]
                "fasad.vsc.bas.vaning_1.vsc_medel_procent", "k_nodata", {}
            )
            assert b.varde == pytest.approx(25.0)


@pytest.mark.tier2
@pytest.mark.feature("F8")
@pytest.mark.target_milestone("baseline")
def test_f8_t2_nodata_och_icke_andligt_vsc_i_fasadbelagg_baslinje(tmp_path: Path) -> None:
    csv_fil = tmp_path / "vsc" / "bas" / "mm_0_0" / "vsc.csv"
    csv_fil.parent.mkdir(parents=True, exist_ok=True)
    with csv_fil.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(_BAS_VSC_KOLUMNER)
        w.writerow(["b1:0-0-0:1", "1", "2", "11.5", "90", "22.0", "0", "ok", "0", "b1"])
        w.writerow(["b1:0-1-0:1", "1", "3", "11.5", "90", "", "0", "inuti_hinder", "0", "b1"])
    fv = las_fasadvarden(tmp_path, "vsc", "bas")
    assert fv.antal_utan_varde == 1
    assert punktmatt(fv, "vsc_medel_procent")[0] == pytest.approx(22.0)

    with csv_fil.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(_BAS_VSC_KOLUMNER)
        w.writerow(["b1:0-0-0:1", "1", "2", "11.5", "90", "nan", "0", "ok", "0", "b1"])
    with pytest.raises(FasadFel, match="ändligt"):
        las_fasadvarden(tmp_path, "vsc", "bas")


# ---------------------------------------------------------------------------
# Feature 9 — Tier 1 (Happy Path)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t1_klassificera_bre_209_fyrgradig_skala() -> None:
    mod = importlib.import_module("dagsljus.inomhus_sallning")
    klassificera = mod.klassificera_bre_209

    goda = klassificera(32.0)
    begransad = klassificera(20.0)
    starkt = klassificera(10.0)
    kritisk = klassificera(2.5)

    niva_raw = [
        _falt(x, "klass", "niva", "namn", "kod", "etikett")
        for x in (goda, begransad, starkt, kritisk)
    ]
    assert all(isinstance(v, str) and v.strip() for v in niva_raw)
    nivaer = [v.strip().lower() for v in niva_raw]
    assert len(set(nivaer)) == 4
    farg_raw = [
        _falt(x, "farg", "color", "farg_namn") for x in (goda, begransad, starkt, kritisk)
    ]
    assert all(isinstance(v, str) and v.strip() for v in farg_raw)
    farger = [v.strip().lower() for v in farg_raw]
    assert len(set(farger)) == 4


@pytest.mark.tier1
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t1_grannpaverkan_bre_dubbla_villkor() -> None:
    mod = importlib.import_module("dagsljus.inomhus_sallning")
    grann = mod.grannpaverkan_bre

    # 1. Över 27 % efter -> inte påverkad
    r1 = grann(vsc_fore=35.0, vsc_efter=29.0)
    assert bool(_falt(r1, "paverkad", "flaggad", "betydande_paverkan")) is False

    # 2. Under 27 % efter men kvot >= 0.80 -> inte påverkad
    r2 = grann(vsc_fore=25.0, vsc_efter=22.0)
    assert bool(_falt(r2, "paverkad", "flaggad", "betydande_paverkan")) is False

    # 3. Under 27 % efter OCH kvot < 0.80 -> påverkad!
    r3 = grann(vsc_fore=30.0, vsc_efter=21.0)
    assert bool(_falt(r3, "paverkad", "flaggad", "betydande_paverkan")) is True
    assert float(_falt(r3, "kvot", "ratio", "efter_over_fore")) == pytest.approx(0.70, abs=1e-6)


@pytest.mark.tier1
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t1_salla_typrum_df_lynes_hopkinson_och_nodvandig_glasandel() -> None:
    mod = importlib.import_module("dagsljus.inomhus_sallning")
    salla = mod.salla_typrum_df

    bas_kw = {
        "glasandel_av_golv": 0.15,
        "ljustransmittans": 0.70,
        "rumsdjup_m": 4.0,
        "medelreflektans": 0.50,
        "balkong_utkragning_m": 0.0,
    }
    res_27 = salla(27.0, **bas_kw)
    assert _falt(res_27, "metodstatus", "status") == "skiss"

    df_27 = float(_falt(res_27, "df_procent", "df_medel_procent", "df"))
    # Realistiskt Lynes/Hopkinson split-flux-intervall vid VSC=27%, glasandel=0.15, T=0.70, R=0.50
    assert 1.0 <= df_27 <= 5.0

    # Analytisk Lynes/Hopkinson split-flux: DF är strikt linjär i ljustransmittans T
    res_halv_t = salla(27.0, **{**bas_kw, "ljustransmittans": 0.35})
    df_halv_t = float(_falt(res_halv_t, "df_procent", "df_medel_procent", "df"))
    assert df_27 == pytest.approx(2.0 * df_halv_t, abs=1e-4)

    # Analytisk proportionalitet mot (1 - R^2)^-1 vid ändrad medelreflektans
    res_r0 = salla(27.0, **{**bas_kw, "medelreflektans": 0.0})
    df_r0 = float(_falt(res_r0, "df_procent", "df_medel_procent", "df"))
    assert df_27 * (1.0 - 0.50**2) == pytest.approx(df_r0, abs=1e-4)

    # Analytisk rundtur för nödvändig glasandel att nå DF = 1,0 %
    _g_nycklar = (
        "nodvandig_glasandel",
        "nodvandig_glasandel_av_golv",
        "kravd_glasandel",
        "glasandel_for_df_1pct",
    )
    kravd_g = float(_falt(res_27, *_g_nycklar))
    assert 0.0 < kravd_g < 1.0
    res_vid_grans = salla(27.0, **{**bas_kw, "glasandel_av_golv": kravd_g})
    df_vid_grans = float(_falt(res_vid_grans, "df_procent", "df_medel_procent", "df"))
    assert df_vid_grans == pytest.approx(1.0, abs=1e-4)

    # Monotonicitet i rumsdjup_m: större rumsdjup ger lägre DF och högre nödvändig glasandel
    res_d6 = salla(27.0, **{**bas_kw, "rumsdjup_m": 6.0})
    res_d8 = salla(27.0, **{**bas_kw, "rumsdjup_m": 8.0})
    df_d6 = float(_falt(res_d6, "df_procent", "df_medel_procent", "df"))
    df_d8 = float(_falt(res_d8, "df_procent", "df_medel_procent", "df"))
    assert df_27 > df_d6 > df_d8 > 0.0
    kravd_g_d6 = float(_falt(res_d6, *_g_nycklar))
    kravd_g_d8 = float(_falt(res_d8, *_g_nycklar))
    assert kravd_g < kravd_g_d6 < kravd_g_d8

    # Monotonicitet i glasandel_av_golv (0.15 vs 0.30) och VSC (27% vs 15% vs 5%)
    res_g30 = salla(27.0, **{**bas_kw, "glasandel_av_golv": 0.30})
    df_g30 = float(_falt(res_g30, "df_procent", "df_medel_procent", "df"))
    assert df_g30 > df_27 * 1.5

    res_15 = salla(15.0, **bas_kw)
    res_5 = salla(5.0, **bas_kw)
    df_15 = float(_falt(res_15, "df_procent", "df_medel_procent", "df"))
    df_5 = float(_falt(res_5, "df_procent", "df_medel_procent", "df"))
    assert df_27 > df_15 > df_5 > 0.0
    assert kravd_g < float(_falt(res_15, *_g_nycklar)) < float(_falt(res_5, *_g_nycklar))

    # Balkongutkragning 1.5 m reducerar DF märkbart (>= 5% relativt) och VSC=3% ger DF < 1.0%
    res_balkong = salla(27.0, **{**bas_kw, "balkong_utkragning_m": 1.5})
    df_balkong = float(_falt(res_balkong, "df_procent", "df_medel_procent", "df"))
    assert 0.0 < df_balkong <= df_27 * 0.95
    res_rod = salla(3.0, **bas_kw)
    assert float(_falt(res_rod, "df_procent", "df_medel_procent", "df")) < 1.0


@pytest.mark.tier1
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t1_typrumsparametrar_och_metodstatus_skiss_i_run_json(
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    mod = importlib.import_module("dagsljus.inomhus_sallning")
    ox, oy = -210000.0, 6413500.0
    hus = _byggnad(
        ox + 10.0, ox + 22.0, oy + 10.0, oy + 22.0, hojd_m=9.0, vaningar=3, kalla_id="h1"
    )
    bas_rot = tmp_path / "bas"
    syntetisk_k1_ruta_fabrik(
        mapp=bas_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus,),
    )
    rum_par = {
        "glasandel_av_golv": 0.15,
        "ljustransmittans": 0.70,
        "rumsdjup_m": 4.0,
        "medelreflektans": 0.50,
        "balkong_utkragning_m": 0.5,
    }
    ut_rot = tmp_path / "ut"
    kor_utredning(
        _fraga(
            bas_rot,
            [
                {
                    "id": "vsc",
                    "losare": "dagsljus.vsc_fasad",
                    "parametrar": {
                        "halvplansriktningar": 16,
                        "azimutriktningar": 32,
                        "fasad_steg_m": 6.0,
                        "vaningshojd_m": 3.0,
                        "hojd_over_golv_m": 1.5,
                        "hojd_max_m": 15.0,
                        "h_min_grader": 10.0,
                    },
                }
            ],
        ),
        ResultatCache(tmp_path / "cache"),
        ut_rot,
    )
    vsc_csv = ut_rot / "vsc" / "bas" / "mm_-210000_6413500" / "vsc.csv"
    sallning_ut = tmp_path / "sallning_ut"
    sallning_ut.mkdir(parents=True, exist_ok=True)

    # Kör modulens fil-/manifestflöde om det finns, eller kontrollera att run.json skrivs
    runner = None
    for namn in (
        "salla_vsc_fil",
        "salla_fasad_csv",
        "kor_inomhus_sallning",
        "skriv_sallningsmanifest",
    ):
        cand = getattr(mod, namn, None)
        if callable(cand):
            runner = cand
            break
    assert runner is not None, (
        "inomhus_sallning ska tillhandahålla kör-/manifestfunktion för run.json"
    )
    runner(vsc_csv, sallning_ut, **rum_par)
    run_json = sallning_ut / "run.json"
    assert run_json.is_file()
    manifest = json.loads(run_json.read_text(encoding="utf-8"))
    assert isinstance(manifest, dict)
    assert manifest.get("metodstatus") == "skiss"
    params = next(
        (
            manifest[k]
            for k in ("parametrar", "typrumsparametrar", "rumsparametrar")
            if k in manifest and isinstance(manifest[k], dict)
        ),
        None,
    )
    assert params is not None, f"Saknar strukturerad parameterordbok i run.json: {manifest}"
    for p_namn, p_val in rum_par.items():
        assert p_namn in params, f"Saknar {p_namn} i run.json parametrar: {params}"
        assert float(params[p_namn]) == pytest.approx(float(p_val), abs=1e-9)


@pytest.mark.tier1
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("baseline")
def test_f9_t1_api_3d_fasad_baseline_fl3d_payload_och_webb_farger_test(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    hus = _byggnad(
        ox + 10.0, ox + 22.0, oy + 10.0, oy + 22.0, hojd_m=9.0, vaningar=3, kalla_id="h1"
    )
    k1_rot = tmp_path / "k1_3d"
    syntetisk_k1_ruta_fabrik(
        mapp=k1_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus,),
    )
    wb, pid = _inloggad_utredare(e2e_miljo, "F9 3D")
    _registrera_dagsljus_projekt_i_app(e2e_api_app, k1_rot, projekt_id=pid)
    kid = _kor_och_vanta_lage_idag(e2e_api_app, wb, pid)

    st_f, _hdr, raw = _http_raw(
        e2e_api_app, wb, "GET", f"/api/3d/{pid}/fasad/{kid}/fore?analys=vsc"
    )
    assert st_f == 200
    huvud, delar = packa_upp_fl3d(raw)
    assert huvud["format"] == "floden-3d/v1"
    assert huvud["typ"] == "fasad"
    assert huvud["antal"] > 0
    for delnamn in ("xyz", "azimut", "vsc", "byggnad", "vaning"):
        assert delnamn in delar
        assert len(delar[delnamn]) == huvud["antal"]
    assert set(np.unique(delar["vaning"]).tolist()) == {1, 2, 3}
    ok_vsc = delar["vsc"][np.isfinite(delar["vsc"])]
    assert ok_vsc.size > 0
    assert float(ok_vsc.min()) >= 0.0 and float(ok_vsc.max()) <= 40.5

    proc = subprocess.run(
        ["npm", "--prefix", "webb", "test", "--", "src/vy3d/farger.test.ts"],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr


@pytest.mark.tier1
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t1_vy3d_farger_bre_trosklar_och_vaningsfilter_stod() -> None:
    node_script = r"""
import assert from "node:assert/strict";
import * as farger from "./webb/src/vy3d/farger.ts";
import fs from "node:fs";

const bre = farger.BRE_VSC_TECKENFORKLARING ?? farger.VSC_BRE_TECKENFORKLARING;
assert.ok(bre, "farger.ts måste exportera diskret BRE 209-skala");
assert.equal(bre.typ, "klasser");

const c0 = farger.fargFor(bre, 0.0);
const c4_99 = farger.fargFor(bre, 4.99);
const c5_0 = farger.fargFor(bre, 5.0);
const c14_99 = farger.fargFor(bre, 14.99);
const c15_0 = farger.fargFor(bre, 15.0);
const c26_99 = farger.fargFor(bre, 26.99);
const c27_0 = farger.fargFor(bre, 27.0);
const c40_0 = farger.fargFor(bre, 40.0);

assert.equal(c0[3], 255);
assert.deepEqual(c0, c4_99);
assert.deepEqual(c5_0, c14_99);
assert.deepEqual(c15_0, c26_99);
assert.deepEqual(c27_0, c40_0);
assert.equal(
  new Set([c4_99.join(","), c5_0.join(","), c15_0.join(","), c27_0.join(",")]).size,
  4,
);
assert.equal(farger.fargFor(bre, Number.NaN)[3], 0);

const scenSrc = fs.readFileSync("./webb/src/vy3d/scen.ts", "utf-8");
assert.match(scenSrc, /fasadVaning|vaningFilter|aktivVaning|vaningsFilter|fasad_vaning/i);
assert.match(
  scenSrc,
  /BRE_VSC_TECKENFORKLARING|VSC_BRE_TECKENFORKLARING|vscLage|vscLäge|breTroskel|\bbre\b/i,
);
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", node_script],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr

    npm_res = subprocess.run(
        ["npm", "--prefix", "webb", "test"],
        cwd=str(REPO_ROT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert npm_res.returncode == 0, npm_res.stdout + "\n" + npm_res.stderr


# ---------------------------------------------------------------------------
# Feature 9 — Tier 2 (Boundary & Corner Cases)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t2_bre_209_exakta_troskelgranser() -> None:
    mod = importlib.import_module("dagsljus.inomhus_sallning")
    klassificera = mod.klassificera_bre_209

    def _kod(v: float) -> str:
        val = _falt(klassificera(v), "klass", "niva", "namn", "kod", "etikett")
        assert isinstance(val, str) and val.strip()
        return val.strip().lower()

    assert _kod(0.0) == _kod(4.99)
    assert _kod(5.0) == _kod(14.99)
    assert _kod(15.0) == _kod(26.99)
    assert _kod(27.0) == _kod(39.62)
    assert len({_kod(4.99), _kod(5.0), _kod(15.0), _kod(27.0)}) == 4

    for ogiltig in (-0.1, float("nan"), 105.0):
        with pytest.raises(ValueError):
            klassificera(ogiltig)


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t2_grannpaverkan_bre_exakta_granser() -> None:
    mod = importlib.import_module("dagsljus.inomhus_sallning")
    grann = mod.grannpaverkan_bre

    # VSC_efter == 27.0 är INTE under 27 -> ej flaggad
    r_eq27 = grann(vsc_fore=40.0, vsc_efter=27.0)
    assert bool(_falt(r_eq27, "paverkad", "flaggad", "betydande_paverkan")) is False
    # ratio == 0.80 exakt är INTE < 0.80 -> ej flaggad
    r_eq80 = grann(vsc_fore=30.0, vsc_efter=24.0)
    assert bool(_falt(r_eq80, "paverkad", "flaggad", "betydande_paverkan")) is False
    # VSC_efter < 27 men ratio >= 0.80 -> ej flaggad
    r_hi = grann(vsc_fore=27.0, vsc_efter=26.9)
    assert bool(_falt(r_hi, "paverkad", "flaggad", "betydande_paverkan")) is False
    # VSC_efter = 26.9 < 27 OCH ratio = 0.799 < 0.80 -> FLAGGAD
    r_flag = grann(vsc_fore=26.9 / 0.799, vsc_efter=26.9)
    assert bool(_falt(r_flag, "paverkad", "flaggad", "betydande_paverkan")) is True


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t2_grannpaverkan_bre_noll_vsc_fore_undviker_division_med_noll() -> None:
    mod = importlib.import_module("dagsljus.inomhus_sallning")
    grann = mod.grannpaverkan_bre

    r0 = grann(vsc_fore=0.0, vsc_efter=0.0)
    assert bool(_falt(r0, "paverkad", "flaggad", "betydande_paverkan")) is False
    r1 = grann(vsc_fore=0.0, vsc_efter=5.0)
    assert bool(_falt(r1, "paverkad", "flaggad", "betydande_paverkan")) is False


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("M3")
def test_f9_t2_salla_typrum_df_ogiltiga_rumsparametrar_ger_value_error() -> None:
    mod = importlib.import_module("dagsljus.inomhus_sallning")
    salla = mod.salla_typrum_df

    giltiga = {
        "glasandel_av_golv": 0.15,
        "ljustransmittans": 0.70,
        "rumsdjup_m": 4.0,
        "medelreflektans": 0.50,
        "balkong_utkragning_m": 0.0,
    }
    ogiltiga_fall = [
        {"rumsdjup_m": 0.0},
        {"rumsdjup_m": -3.0},
        {"ljustransmittans": 0.0},
        {"ljustransmittans": -0.2},
        {"ljustransmittans": 1.05},
        {"glasandel_av_golv": 0.0},
        {"glasandel_av_golv": -0.1},
        {"medelreflektans": -0.1},
        {"medelreflektans": 1.0},
        {"balkong_utkragning_m": -0.5},
    ]
    for andring in ogiltiga_fall:
        with pytest.raises(ValueError):
            salla(25.0, **{**giltiga, **andring})


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("baseline")
def test_f9_t2_api_3d_fasad_okant_projekt_eller_scenario_ger_404(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    hus = _byggnad(
        ox + 10.0, ox + 22.0, oy + 10.0, oy + 22.0, hojd_m=6.0, vaningar=2, kalla_id="h1"
    )
    k1_rot = tmp_path / "k1_404"
    syntetisk_k1_ruta_fabrik(
        mapp=k1_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus,),
    )
    wb, pid = _inloggad_utredare(e2e_miljo, "F9 404")
    _registrera_dagsljus_projekt_i_app(e2e_api_app, k1_rot, projekt_id=pid)
    kid = _kor_och_vanta_lage_idag(e2e_api_app, wb, pid)

    assert _http_raw(
        e2e_api_app, wb, "GET", f"/api/3d/{pid}/fasad/{kid}/saknas?analys=vsc"
    )[0] == 404
    assert _http_raw(
        e2e_api_app, wb, "GET", f"/api/3d/{pid}/fasad/okand_kor/fore?analys=vsc"
    )[0] == 404
    # Oinloggad / obehörig på okänt projekt -> 403/404 utan krasch
    st_proj, _ = _http_json(e2e_api_app, wb, "GET", "/api/3d/finns-inte/fasad/k/bas?analys=vsc")
    assert st_proj in (403, 404)


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.target_milestone("baseline")
def test_f9_t2_api_3d_fasad_oinloggad_och_ej_behorig_nekas_sakert(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    tmp_path: Path,
) -> None:
    ox, oy = -210000.0, 6413500.0
    hus = _byggnad(
        ox + 10.0, ox + 22.0, oy + 10.0, oy + 22.0, hojd_m=6.0, vaningar=2, kalla_id="h1"
    )
    k1_rot = tmp_path / "k1_auth"
    syntetisk_k1_ruta_fabrik(
        mapp=k1_rot / "mm_-210000_6413500",
        storlek=32,
        upplosning_m=1.0,
        origo_x=ox,
        origo_y=oy,
        byggnader=(hus,),
    )
    wb_utredare, pid = _inloggad_utredare(e2e_miljo, "F9 Auth")
    _registrera_dagsljus_projekt_i_app(e2e_api_app, k1_rot, projekt_id=pid)
    kid = _kor_och_vanta_lage_idag(e2e_api_app, wb_utredare, pid)

    # 1. Oinloggad -> 401
    st_unauth, _, _ = _http_raw(
        e2e_api_app, None, "GET", f"/api/3d/{pid}/fasad/{kid}/fore?analys=vsc"
    )
    assert st_unauth == 401

    # 2. Annan inloggad användare utan medlemskap i `pid` -> 403
    org2 = e2e_miljo.register.skapa_organisation("Org Annan F9")
    admin2 = e2e_miljo.register.forbered_konto("admin2-f9@example.test")
    e2e_miljo.register.gor_organisationsadmin(admin2, org2)
    pid2 = e2e_miljo.register.skapa_projekt(org2, "Annat F9")
    e2e_miljo.register.bjud_in(admin2, pid2, "utom-f9@example.test", "lasare")
    utomstaende = {
        "sub": "sub-utom-f9",
        "email": "utom-f9@example.test",
        "email_verified": True,
        "name": "Utom F9",
    }
    wb_utom = e2e_miljo.webblasare()
    svar_utom = wb_utom.logga_in(e2e_miljo.idp, utomstaende)
    assert svar_utom[0] in (200, 302), svar_utom
    st_idor, _, _ = _http_raw(
        e2e_api_app, wb_utom, "GET", f"/api/3d/{pid}/fasad/{kid}/fore?analys=vsc"
    )
    assert st_idor == 403
