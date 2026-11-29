# ruff: noqa: E501, F811
"""Tester för Våg 4 PR B:
- K6 & M2: blockera `@utkast` / grindunderkänd geografi i `GET /api/geografier`, `POST /api/projekt`,
  `skapa_projekt`, `flytta_projekt` och `torrkor_projektflytt`; bränn aldrig `vN/` vid underkänd
  kvalitetsgrind i `mappa_geografi`; MCP `utv_geografi_lista`/`utv_geografi_mappa` & CLI `--utkast`.
- M3: harmoniserad `"status": "torrkort"` mellan HTTP-API och CLI.
- K3: A9 `forhandsgranska` i Steg 2 (`kartverktyg.kor`, `kartverktyg.kor_lage_idag`) & MCP
  (`FlodenTjanst.kor`) samt A10 `tidsgrans_s` i `subproc_kor` och `fragor`.
- M1: `smhi_lik` i `graf`-läge räknar om 18 mm engångsavdrag över regnets varaktighet.
- M4: boolesk `"disk_varning"` i `GET /api/halsa` (PII-fri).
- K5: opt-in `FLODEN_EXEKUTOR=jobbko` producentkoppling mot `JobbKo` + `floden drift arbetare`.
- M5 del 2: `floden_mcp.cli.bygg` återställer `Path.cwd()` i `finally`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from drift.arbetare_cli import kor_arbetare
from drift.jobbko import JobbKo
from floden.cli import bygg_parser
from floden.cli import main as floden_main
from floden_mcp.cli import McpStartFel
from floden_mcp.cli import bygg as mcp_bygg
from floden_mcp.karna_api import FlodenFel, FlodenTjanst
from geografi.modell import (
    STATUS_PUBLICERAD,
    STATUS_UTKAST,
    UTKAST_VERSION,
    las_manifest,
    lista_versioner,
    skriv_manifest,
    utkast_mapp,
    versionsmapp,
)
from karna.korplan import (
    ForhandsgranskningResultat,
    TidsgransFel,
)
from kommuner.konfig import las_kommun
from kommuner.projekt import las_projekt, skapa_projekt
from kommuner.skapa import SkapaFel, skriv_oppenhet_toml
from tests.floden_mcp.test_mcp_http import _initiera, anropa_verktyg
from tests.floden_mcp.test_mcp_utvecklingslage import UtvStack, _skapa_superadmin
from tests.geografi.test_e3_grind_utkast_forberakning import (
    HOJD_URL,
    FalskFilhamtare,
    _skapa_ren_filpaket_varld,
    _skapa_trasig_hojd_zip,
    inga_nycklar,
    mappa,
)
from tests.konto.conftest import Miljo, miljo  # noqa: F401
from tests.lantmateriet.conftest import FalskLm, lm  # noqa: F401
from tests.webb.test_e3_projektflytt_a8 import _skapa_geografi_version
from tests.webb.test_skapa_projekt import Varld
from webb.api import FlodenApiApp
from webb.fragor import FragaTjanst, las_exekutor_lage
from webb.kartverktyg import (
    FORLUST_PROFIL_SMHI,
    FORLUST_PROFILER,
    _los_forluster,
)
from webb.projektflytt import (
    STATUS_TORRKORT,
    ProjektflyttFel,
    flytta_projekt,
    torrkor_projektflytt,
)
from webb.subproc_kor import (
    _kor_spec_fil,
    inre_tidsgrans_s,
)

REPO = Path(__file__).resolve().parents[2]
E0, N0 = 150_000.0, 6_580_000.0


def _skapa_geo_med_status(
    geo_rot: Path,
    *,
    geo_id: str = "goteborg-test",
    version: str = "v1",
    status: str = STATUS_PUBLICERAD,
    kvalitetsgrind_godkand: bool | None = True,
    kommun: str = "goteborg",
    oppen_for_mcp: bool = True,
    bygg_stangd: bool = False,
) -> tuple[str, str]:
    """Bygger en minimal komplett K46-geografi med valfri status och kvalitetsgrind."""
    ref, _ = _skapa_geografi_version(geo_rot, geo_id=geo_id, version=version)
    d, _ = las_manifest(geo_rot, ref, verifiera=False)
    d["status"] = status
    d["kommun"] = kommun
    d["oppen_for_mcp"] = oppen_for_mcp
    d["kallor"]["byggnader"]["stangd"] = bygg_stangd
    if kvalitetsgrind_godkand is not None:
        d["kvalitetsgrind"] = {"godkand": kvalitetsgrind_godkand, "fel": [] if kvalitetsgrind_godkand else ["NaN"]}
        d["flaggor"] = {"kvalitetsgrind_godkand": kvalitetsgrind_godkand}
    _, sha = skriv_manifest(geo_rot, d)
    vmapp = versionsmapp(geo_rot, geo_id, version)
    skriv_oppenhet_toml(
        vmapp,
        oppen=oppen_for_mcp and status == STATUS_PUBLICERAD and not bygg_stangd,
        licens="CC0-1.0",
        kalla="Test",
        anledning="Test",
    )
    return ref, sha


# ------------------------------------------------------------------ 1. M2: bränn aldrig vN vid grindfel


def test_m2_underkand_grind_med_publicera_true_branner_aldrig_vn(
    lm: FalskLm, tmp_path: Path
) -> None:
    """`mappa_geografi(..., version='v1', publicera=True)` med trasig höjdmodell skriver manifestet
    till `<id>/utkast/manifest.json` och bränner aldrig `v1/`; en senare ren mappning tar `v1`."""
    v, paket = _skapa_ren_filpaket_varld(lm, tmp_path / "m2")
    geo_rot: Path = v["rot"] / "geo"
    rena_paket = dict(paket)
    trasiga_paket = dict(paket)
    trasig_dir = tmp_path / "m2_trasig"
    trasig_dir.mkdir()
    trasiga_paket[HOJD_URL] = _skapa_trasig_hojd_zip(trasig_dir)

    res_fel = mappa(
        v,
        version="v1",
        publicera=True,
        villkor_kontrollerade=True,
        nycklar_fran=inga_nycklar,
        filhamtare=FalskFilhamtare(trasiga_paket),
    )
    assert res_fel.status == STATUS_UTKAST
    assert res_fel.ref == "goteborg-test@utkast"
    assert res_fel.oppen_for_mcp is False
    assert res_fel.kvalitetsgrind is not None and res_fel.kvalitetsgrind["godkand"] is False
    assert (utkast_mapp(geo_rot, "goteborg-test") / "manifest.json").is_file()
    # VIKTIGT (M2): v1/ får INTE finnas alls!
    assert not (geo_rot / "goteborg-test" / "v1").exists()
    assert lista_versioner(geo_rot, "goteborg-test", inkludera_utkast=False) == []

    # Nästa mappning med lagad höjdmodell kan nu publicera rakt till v1 utan att hoppa till v2!
    shutil.rmtree(geo_rot / "_filcache", ignore_errors=True)
    res_ok = mappa(
        v,
        version="v1",
        publicera=True,
        villkor_kontrollerade=True,
        nycklar_fran=inga_nycklar,
        filhamtare=FalskFilhamtare(rena_paket),
    )
    assert res_ok.status == STATUS_PUBLICERAD
    assert res_ok.ref == "goteborg-test@v1"
    assert lista_versioner(geo_rot, "goteborg-test", inkludera_utkast=False) == ["v1"]


# ------------------------------------------------------------------ 2. K6 & M3: blockera @utkast i projektflödet


def test_k6_api_geografier_filtrerar_utkast_och_skapa_och_flytta_nekar_hart(
    miljo: Miljo, tmp_path: Path
) -> None:
    """`GET /api/geografier` exponerar `status` och filtrerar bort `utkast`/grindunderkända;
    `POST /api/projekt`, `skapa_projekt`, `torrkor_projektflytt` och `flytta_projekt` nekar hårt (409)."""
    rot = tmp_path / "k6"
    rot.mkdir(parents=True, exist_ok=True)
    geo_rot = rot / "geo"
    proj_rot = rot / "projekt"
    (rot / "config.toml").write_text("", encoding="utf-8")
    kommun = las_kommun("goteborg", rot=REPO)

    ref_v1, _ = _skapa_geo_med_status(geo_rot, version="v1", status=STATUS_PUBLICERAD, kvalitetsgrind_godkand=True)
    ref_utk, _ = _skapa_geo_med_status(
        geo_rot, version=UTKAST_VERSION, status=STATUS_UTKAST, kvalitetsgrind_godkand=True, oppen_for_mcp=False
    )
    ref_v2_utk, _ = _skapa_geo_med_status(
        geo_rot, version="v2", status=STATUS_UTKAST, kvalitetsgrind_godkand=False, oppen_for_mcp=False
    )
    ref_v3_bad, _ = _skapa_geo_med_status(
        geo_rot, version="v3", status=STATUS_PUBLICERAD, kvalitetsgrind_godkand=False
    )

    v = Varld({"rot": rot, "kommun": kommun}, miljo)
    try:
        # 1. GET /api/geografier: exponerar status och filtrerar bort @utkast, v2(utkast) och v3(underkänd grind).
        st_g, dg = v.http("anna", "GET", "/api/geografier")
        assert st_g == 200, dg
        refs = [g["ref"] for g in dg["geografier"]]
        assert refs == [ref_v1]
        assert dg["geografier"][0]["status"] == STATUS_PUBLICERAD
        assert dg["geografier"][0]["kvalitetsgrind_godkand"] is True

        avgr = [E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0]
        # 2. POST /api/projekt nekar hårt (409) på alla tre opublicerade/grindunderkända refs.
        for idx, bad_ref in enumerate((ref_utk, ref_v2_utk, ref_v3_bad), start=1):
            st_p, dp = v.http(
                "anna",
                "POST",
                "/api/projekt",
                {"geografi": bad_ref, "namn": f"Block projekt {idx}", "avgransning": avgr},
            )
            assert st_p == 409, (bad_ref, st_p, dp)
            assert "fel" in dp

        # 3. `skapa_projekt` (CLI/Python) nekar också hårt (SkapaFel).
        for bad_ref in (ref_utk, ref_v2_utk, ref_v3_bad):
            with pytest.raises(SkapaFel):
                skapa_projekt(
                    kommun,
                    ref=bad_ref,
                    avgransning=(avgr[0], avgr[1], avgr[2], avgr[3]),
                    namn="CLI Block",
                    konto_id=None,
                    geo_rot=geo_rot,
                    projektrot=proj_rot,
                    konfig={},
                    konfig_fil=rot / "config.toml",
                    skriv=lambda _: None,
                )

        # 4. Skapa ett giltigt projekt på publicerad v1 och verifiera att flytt till utkast nekas hårt!
        st_ok, d_ok = v.http(
            "anna",
            "POST",
            "/api/projekt",
            {"geografi": ref_v1, "namn": "Skarpt Projekt", "avgransning": avgr},
        )
        assert st_ok == 201, d_ok
        pid = d_ok["projekt_id"]
        pmapp = proj_rot / "skarpt-projekt"

        for bad_ref in (ref_utk, ref_v2_utk, ref_v3_bad):
            # Direkt Python-API: både torrkor och skarp flytt nekar hårt (409).
            with pytest.raises(ProjektflyttFel) as exc_f:
                flytta_projekt(pmapp, geo_rot, bad_ref, kommun=kommun, inkluder_skyfall=False)
            assert exc_f.value.status_kod == 409
            with pytest.raises(ProjektflyttFel) as exc_t:
                torrkor_projektflytt(pmapp, geo_rot, bad_ref, inkluder_skyfall=False)
            assert exc_t.value.status_kod == 409
            # HTTP-API: både torrkor=False och torrkor=True ger 409 och rör inte projekt.json.
            st_hf, _ = v.http("anna", "POST", f"/api/projekt/{pid}/flytta", {"geografi": bad_ref, "torrkor": False})
            st_ht, _ = v.http("anna", "POST", f"/api/projekt/{pid}/flytta", {"geografi": bad_ref, "torrkor": True})
            assert st_hf == 409 and st_ht == 409
            assert las_projekt(pmapp)["geografi"] == ref_v1
    finally:
        v.app.stang()


def test_m3_harmoniserad_torrkort_status_mellan_cli_och_webb_api(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI `floden projekt flytta --torrkor --json` returnerar samma `status='torrkort'` som HTTP-API:t."""
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    ref1, _ = _skapa_geo_med_status(geo_rot, version="v1", status=STATUS_PUBLICERAD)
    ref2, _ = _skapa_geo_med_status(geo_rot, version="v2", status=STATUS_PUBLICERAD)
    kommun = las_kommun("goteborg", rot=REPO)
    skapat = skapa_projekt(
        kommun,
        ref=ref1,
        avgransning=(E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0),
        namn="Torrkort Harmoniserat",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=REPO / "config.toml",
        skriv=lambda _: None,
    )
    rc = floden_main(
        [
            "projekt",
            "flytta",
            skapat.projekt_id,
            "--till",
            ref2,
            "--torrkor",
            "--utan-skyfall",
            "--projektrot",
            str(proj_rot),
            "--georot",
            str(geo_rot),
            "--json",
        ]
    )
    out = capsys.readouterr()
    assert rc == 0, out.err
    payload = json.loads(out.out)
    assert payload["status"] == STATUS_TORRKORT == "torrkort"
    assert payload["torrkor"] is True


# ------------------------------------------------------------------ 3. M2: MCP utv_geografi_* & CLI --utkast


def test_m2_mcp_utv_geografi_lista_separerar_oppna_utkast_och_mappa_stodjer_flaggor(
    miljo: Miljo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`utv_geografi_lista` exponerar `status` + `kvalitetsgrind_godkand` och lägger öppna utkast i
    `oppna_utkast` (medan stängda kommuners utkast förblir i `dolda_icke_oppna_geografier`);
    `utv_geografi_mappa` vidarebefordrar `utkast` + `publicera` och returnerar `status` + `kvalitetsgrind`."""
    from geografi import mappa as geo_mappa_mod
    from tests.floden_mcp.conftest import Demo

    demo_obj = Demo(REPO / "data" / "demo")
    _, sup_token = _skapa_superadmin(miljo)
    stack = UtvStack(demo_obj, miljo, tmp_path / "mcp_utv", env={"FLODEN_MCP_UTVECKLINGSLAGE": "1"})
    geo_rot = stack.mcp.app.projekt_skapa.geomapp

    # Skapa: 1 öppen publicerad Göteborg, 1 öppet Göteborg-utkast, 1 stängt Stockholm-utkast.
    _skapa_geo_med_status(
        geo_rot, geo_id="goteborg-test", version="v1", status=STATUS_PUBLICERAD, kvalitetsgrind_godkand=True
    )
    _skapa_geo_med_status(
        geo_rot,
        geo_id="goteborg-test",
        version=UTKAST_VERSION,
        status=STATUS_UTKAST,
        kvalitetsgrind_godkand=False,
        oppen_for_mcp=False,
    )
    _skapa_geo_med_status(
        geo_rot,
        geo_id="stockholm-test",
        version=UTKAST_VERSION,
        status=STATUS_UTKAST,
        kvalitetsgrind_godkand=False,
        kommun="stockholm",
        oppen_for_mcp=False,
        bygg_stangd=True,
    )

    fanga: list[dict[str, Any]] = []

    def _falsk_mappa(kommun_arg: Any, geografi_id: str, **kwargs: Any) -> geo_mappa_mod.MappaResultat:
        fanga.append({"kommun": kommun_arg.id, "geografi_id": geografi_id, "kwargs": kwargs})
        ar_u = bool(kwargs.get("utkast")) or not bool(kwargs.get("publicera", True)) or kwargs.get("version") == "utkast"
        ver = "utkast" if ar_u else str(kwargs.get("version", "v1"))
        return geo_mappa_mod.MappaResultat(
            ref=f"{geografi_id}@{ver}",
            manifest_fil=tmp_path / "manifest.json",
            manifest_sha256="b" * 64,
            nytt=True,
            varningar=[],
            oppen_for_mcp=not ar_u,
            status=STATUS_UTKAST if ar_u else STATUS_PUBLICERAD,
            kvalitetsgrind={"godkand": True, "fel": []},
        )

    monkeypatch.setattr(geo_mappa_mod, "mappa_geografi", _falsk_mappa)

    with TestClient(stack.skydd, base_url="http://floden.test") as klient:
        sess = _initiera(klient, {"Authorization": f"Bearer {sup_token}"})

        fel_l, text_l, gl = anropa_verktyg(klient, sess, "utv_geografi_lista", {})
        assert not fel_l, text_l
        assert [g["ref"] for g in gl["mappade_geografier"]] == ["goteborg-test@v1"]
        assert gl["mappade_geografier"][0]["status"] == STATUS_PUBLICERAD
        assert gl["mappade_geografier"][0]["kvalitetsgrind_godkand"] is True
        assert [u["ref"] for u in gl["oppna_utkast"]] == ["goteborg-test@utkast"]
        assert gl["oppna_utkast"][0]["status"] == STATUS_UTKAST
        assert gl["oppna_utkast"][0]["kvalitetsgrind_godkand"] is False
        # Stockholm-utkastet får ALDRIG synas och räknas som dold icke-öppen geografi (K38).
        assert gl["dolda_icke_oppna_geografier"] == 1
        assert "stockholm" not in json.dumps(gl).lower()

        fel_m, text_m, res_m = anropa_verktyg(
            klient,
            sess,
            "utv_geografi_mappa",
            {
                "geografi": "goteborg-test",
                "version": "v2",
                "utkast": True,
                "publicera": False,
                "villkor_kontrollerade": True,
            },
        )
        assert not fel_m, text_m
        assert res_m["ref"] == "goteborg-test@utkast"
        assert res_m["status"] == STATUS_UTKAST
        assert res_m["kvalitetsgrind"] == {"godkand": True, "fel": []}
        assert fanga[-1]["kwargs"]["utkast"] is True
        assert fanga[-1]["kwargs"]["publicera"] is False


def test_m2_cli_geografi_mappa_utkast_flagga_registrerad_och_styr_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`floden geografi mappa <id> --utkast` finns i parsern och skickar `version='utkast'` vidare."""
    parser = bygg_parser()
    args = parser.parse_args(["geografi", "mappa", "goteborg-test", "--utkast"])
    assert args.utkast is True

    fanga: list[str] = []

    def _falsk_kor(a: Any) -> int:
        fanga.append(str(a.version))
        return 0

    import kommuner.cli as kommuner_cli

    monkeypatch.setattr(kommuner_cli, "kor", _falsk_kor)
    rc = floden_main(["geografi", "mappa", "goteborg-test", "--utkast", "--version", "v3"])
    assert rc == 0
    assert fanga == [UTKAST_VERSION]


# ------------------------------------------------------------------ 4. K3: A9 forhandsgranska + A10 tidsgrans_s


def _bygg_k3_projekt(tmp_path: Path) -> tuple[FlodenApiApp, str]:
    """Skapar ett litet syntetiskt projekt och en FlodenApiApp (utan inloggning) för K3/M1-tester."""
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    ref, _ = _skapa_geo_med_status(geo_rot, version="v1", status=STATUS_PUBLICERAD)
    kommun = las_kommun("goteborg", rot=REPO)
    skapat = skapa_projekt(
        kommun,
        ref=ref,
        avgransning=(E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0),
        namn="K3 Prov",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=REPO / "config.toml",
        skriv=lambda _: None,
    )
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=konfig_fil,
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
        geomapp=geo_rot,
        projektmapp=proj_rot,
    )
    return app, skapat.projekt_id


def test_k3_forhandsgranska_blockerar_steg2_och_mcp_utan_att_koa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """När RAM-/tidsgränsen överskrids stoppar A9 `forhandsgranska` både Steg 2 (`lage-idag/kor`
    och `scenarier/<slug>/kor` -> HTTP 422) och MCP `FlodenTjanst.kor` (tydligt fel med åtgärd)
    utan att lägga något i körkön."""
    app, pid = _bygg_k3_projekt(tmp_path)
    try:
        # Spara ett scenario med ett ritat hus inom projektets avgränsning.
        sparat = app.kartverktyg.spara_scenario(
            pid,
            "prov-a9",
            {
                "namn": "Prov A9",
                "andringar": [
                    {
                        "typ": "byggnad_ny",
                        "andring_id": "hus-a9",
                        "geometri": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [E0 + 12.0, N0 + 12.0],
                                    [E0 + 22.0, N0 + 12.0],
                                    [E0 + 22.0, N0 + 22.0],
                                    [E0 + 12.0, N0 + 22.0],
                                    [E0 + 12.0, N0 + 12.0],
                                ]
                            ],
                        },
                        "egenskaper": {"hojd_m": 12.0},
                    }
                ],
            },
        )
        slug = sparat["slug"]

        # Sätt mycket snäv RAM-gräns (1 MB < _BAS_RAM_MB=24 MB) via miljövariabel!
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "1")

        # 1. Steg 2 HTTP: POST .../lage-idag/kor -> 422 med hinder + atgarder, 0 körningar köade!
        st_l, _, raw_l = app.hantera_forfragan(
            "POST",
            f"/api/kartverktyg/{pid}/lage-idag/kor",
            json.dumps({"analyser": ["vatten.skyfall"]}).encode("utf-8"),
        )
        data_l = json.loads(raw_l)
        assert st_l == 422, data_l
        assert "Rekommenderad åtgärd" in data_l["fel"]
        assert data_l["hinder"] and data_l["atgarder"]
        assert app.fragor.lista_korningar()["korningar"] == []

        # 2. Steg 2 HTTP: POST .../scenarier/<slug>/kor -> 422, 0 körningar köade!
        st_s, _, raw_s = app.hantera_forfragan(
            "POST",
            f"/api/kartverktyg/{pid}/scenarier/{slug}/kor",
            json.dumps({"analyser": ["vatten.skyfall"]}).encode("utf-8"),
        )
        data_s = json.loads(raw_s)
        assert st_s == 422, data_s
        assert "Rekommenderad åtgärd" in data_s["fel"]
        assert app.fragor.lista_korningar()["korningar"] == []

        # 3. MCP FlodenTjanst.kor: både lage_idag, scenario och direkt fraga nekas före kö!
        tjanst = FlodenTjanst(app, rot=REPO)
        with pytest.raises(FlodenFel) as exc_mcp_l:
            tjanst.kor(projekt=pid, lage_idag=True, analyser=["vatten.skyfall"])
        assert exc_mcp_l.value.kod == "ogiltig"
        assert "Rekommenderad åtgärd" in str(exc_mcp_l.value)

        with pytest.raises(FlodenFel) as exc_mcp_s:
            tjanst.kor(projekt=pid, scenario=slug, analyser=["vatten.skyfall"])
        assert exc_mcp_s.value.kod == "ogiltig"
        assert "Rekommenderad åtgärd" in str(exc_mcp_s.value)

        with pytest.raises(FlodenFel) as exc_mcp_f:
            tjanst.kor(projekt=pid, fraga=f"{pid}-skyfall")
        assert exc_mcp_f.value.kod == "ogiltig"
        assert "Rekommenderad åtgärd" in str(exc_mcp_f.value)

        assert app.fragor.lista_korningar()["korningar"] == []

        # 4. Normal RAM-gräns (2200 MB) godkänner samma förhandsgranskning!
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "2200")
        gr = app.fragor.forhandsgranska_fraga(f"{pid}-skyfall")
        assert isinstance(gr, ForhandsgranskningResultat) and gr.godkand is True
    finally:
        app.stang()


def test_k3_inre_tidsgrans_s_skickas_till_kor_utredning_i_subproc_och_trad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A10: `inre_tidsgrans_s` ger `max(10.0, max_tid_s - 5.0)`, och både `_kor_spec_fil` och
    `FragaTjanst._kor` (tråd-läge) skickar `tidsgrans_s` vidare till `kor_utredning`."""
    assert inre_tidsgrans_s(300.0) == pytest.approx(295.0)
    assert inre_tidsgrans_s(20.0) == pytest.approx(15.0)
    assert inre_tidsgrans_s(8.0) == pytest.approx(10.0)
    assert inre_tidsgrans_s(None) is None
    assert inre_tidsgrans_s(0.0) is None

    # 1. Verifiera `_kor_spec_fil` skickar `tidsgrans_s=25.0` för `max_tid_s=30.0` och hanterar TidsgransFel.
    fanga_sub: list[float | None] = []

    def _falsk_kor_utredning_sub(fraga: Any, cache: Any, utmapp: Any, **kwargs: Any) -> Any:
        fanga_sub.append(kwargs.get("tidsgrans_s"))
        raise TidsgransFel(
            "Körningen nådde tidsgränsen: 1 av 2 jobb är redan sparade i resultatcachen.",
            sparade_jobb=1,
            totalt_jobb=2,
            forfluten_s=25.1,
            tidsgrans_s=25.0,
        )

    import karna.korplan as korplan_mod

    monkeypatch.setattr(korplan_mod, "kor_utredning", _falsk_kor_utredning_sub)
    status_fil = tmp_path / "framsteg.json"
    spec_fil = tmp_path / "spec.json"
    spec_fil.write_text(
        json.dumps(
            {
                "fraga_fil": str((REPO / "exempel" / "fragor" / "vatten_a1_uppfyllnad.toml").resolve()),
                "cachemapp": str((tmp_path / "cache_sub").resolve()),
                "utmapp": str((tmp_path / "ut_sub").resolve()),
                "status_fil": str(status_fil.resolve()),
                "max_tid_s": 30.0,
            }
        ),
        encoding="utf-8",
    )
    rc = _kor_spec_fil(spec_fil)
    assert rc == 1
    assert fanga_sub == [25.0]
    st_data = json.loads(status_fil.read_text(encoding="utf-8"))
    assert st_data["fel_typ"] == "TidsgransFel"
    assert "1 av 2 jobb är redan sparade" in st_data["fel_meddelande"]

    # 2. Verifiera `FragaTjanst._kor` i tråd-läge skickar `tidsgrans_s=45.0` vid `jobb_max_tid_s=50.0`.
    fanga_trad: list[float | None] = []

    import webb.fragor as fragor_mod

    def _falsk_kor_utredning_trad(fraga: Any, cache: Any, utmapp: Any, **kwargs: Any) -> Any:
        fanga_trad.append(kwargs.get("tidsgrans_s"))
        raise TidsgransFel(
            "Körningen avbröts vid tidsgränsen: 1 av 2 jobb är redan sparade i resultatcachen.",
            sparade_jobb=1,
            totalt_jobb=2,
            forfluten_s=45.1,
            tidsgrans_s=45.0,
        )

    monkeypatch.setattr(fragor_mod, "kor_utredning", _falsk_kor_utredning_trad)
    tjanst = FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache_trad",
        korningsmapp=tmp_path / "kor_trad",
        exekutor="trad",
        jobb_max_tid_s=50.0,
    )
    try:
        with pytest.raises(Exception, match="1 av 2 jobb är redan sparade"):
            tjanst.kor_synkront("vatten_a1_uppfyllnad", "trad-a10-test")
        assert fanga_trad == [45.0]
    finally:
        tjanst.stang()


# ------------------------------------------------------------------ 5. M1: smhi_lik i graf-läge


def test_m1_smhi_lik_graf_omraknar_18mm_over_varaktighet(tmp_path: Path) -> None:
    """SMHI gör 18 mm engångsavdrag (inte 18 mm/h): 6-timmarsregn i graf-läge får 3,0 mm/h (= 18 mm totalt),
    inte 18 mm/h (= 108 mm totalt!)."""
    # Direkt test av _los_forluster över olika varaktigheter
    assert _los_forluster("vatten.statisk_fyllning", None, FORLUST_PROFIL_SMHI, None, varaktighet_min=60.0) == (
        pytest.approx(18.0),
        None,
    )
    assert _los_forluster("vatten.statisk_fyllning", None, FORLUST_PROFIL_SMHI, None, varaktighet_min=360.0) == (
        pytest.approx(3.0),
        None,
    )
    assert _los_forluster("vatten.dynamik", None, FORLUST_PROFIL_SMHI, None, varaktighet_min=30.0) == (
        pytest.approx(36.0),
        None,
    )
    # Extremt kort varaktighet (< 1 min) kläms säkert vid 1/60 h -> 1080 mm/h
    assert _los_forluster("vatten.statisk_fyllning", None, FORLUST_PROFIL_SMHI, None, varaktighet_min=0.2) == (
        pytest.approx(1080.0),
        None,
    )
    # 2D använder fortsatt initial_mm=18.0 + Green–Ampt morän och avtappning 0 mm/h
    avt_2d, inf_2d = _los_forluster("vatten.2d", None, FORLUST_PROFIL_SMHI, None, varaktighet_min=360.0)
    assert avt_2d == pytest.approx(0.0)
    assert inf_2d == {"jordart": "moran", "initial_mm": 18.0, "hog_markfukt": False, "tjale": False}
    assert "endast i 2D" in FORLUST_PROFILER[FORLUST_PROFIL_SMHI]["kalla"]

    # End-to-end i kartverktygets genererade K20-fil för ett 6-timmarsregn (360 min)
    app, pid = _bygg_k3_projekt(tmp_path)
    try:
        poster = app.kartverktyg._skriv_lage_fragor(  # noqa: SLF001
            pid,
            ["vatten.skyfall"],
            regn={"regn_mm": 100.0, "varaktighet_min": 360.0},
            skyfall_metod="graf",
            forlust_profil=FORLUST_PROFIL_SMHI,
        )
        fil = app.fragor.fragefil_eller_none(poster[0]["ref"])
        assert fil is not None
        k20 = json.loads(fil.read_text(encoding="utf-8"))
        par = k20["analyser"][0]["parametrar"]
        assert par["varaktighet_min"] == pytest.approx(360.0)
        assert par["avtappning_mm_h"] == pytest.approx(3.0)
        # 3.0 mm/h * 6 h = exakt 18.0 mm avdrag!
        assert par["avtappning_mm_h"] * (par["varaktighet_min"] / 60.0) == pytest.approx(18.0)
    finally:
        app.stang()


# ------------------------------------------------------------------ 6. M4: /api/halsa disk_varning


def test_m4_api_halsa_exponerar_boolesk_disk_varning_utan_pii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /api/halsa` returnerar boolesk `disk_varning` utifrån `FLODEN_DISK_VARNING_GB` utan sökvägar/PII."""
    import webb.api as api_mod

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        cachemapp=tmp_path / "privat_hemlig_cache",
        korningsmapp=tmp_path / "korningar",
    )
    try:
        monkeypatch.setattr(api_mod, "disk_ledig_gb", lambda _p: 4.53)
        monkeypatch.delenv("FLODEN_DISK_VARNING_GB", raising=False)
        st1, _, raw1 = app.hantera_forfragan("GET", "/api/halsa")
        assert st1 == 200
        h1 = json.loads(raw1)
        assert h1["disk_ledig_gb"] == pytest.approx(4.53)
        assert h1["disk_varning"] is True
        assert "privat_hemlig_cache" not in raw1.decode("utf-8")

        monkeypatch.setattr(api_mod, "disk_ledig_gb", lambda _p: 12.5)
        st2, _, raw2 = app.hantera_forfragan("GET", "/api/halsa")
        assert st2 == 200
        h2 = json.loads(raw2)
        assert h2["disk_varning"] is False

        monkeypatch.setenv("FLODEN_DISK_VARNING_GB", "15.0")
        st3, _, raw3 = app.hantera_forfragan("GET", "/api/halsa")
        assert st3 == 200
        h3 = json.loads(raw3)
        assert h3["disk_varning"] is True
    finally:
        app.stang()


# ------------------------------------------------------------------ 7. K5: opt-in FLODEN_EXEKUTOR=jobbko


def test_k5_opt_in_jobbko_producent_och_arbetare_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Med `FLODEN_EXEKUTOR=jobbko` lägger `FragaTjanst.starta_korning` jobbet i `JobbKo`,
    `floden drift arbetare` (`kor_arbetare`) hämtar och kör det, och `korning_status` + `resultat`
    speglar `klar` med riktig fysik (volymfel < 1e-9)."""
    ko_rot = tmp_path / "drift"
    monkeypatch.setenv("FLODEN_EXEKUTOR", "jobbko")
    monkeypatch.setenv("FLODEN_JOBBKO_ROT", str(ko_rot))
    assert las_exekutor_lage() == "jobbko"

    tjanst = FragaTjanst(
        rot=REPO,
        fragemappar=[REPO / "exempel" / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    try:
        assert tjanst.exekutor_lage == "jobbko"
        start = tjanst.starta_korning("vatten_a1_uppfyllnad")
        assert start["status"] == "ko"
        assert isinstance(start.get("jobbko_id"), str) and start["jobbko_id"].startswith("j-")
        kid = str(start["korning_id"])

        # Verifiera att jobbet ligger i SQLite-kön med 0 PII.
        ko = JobbKo(ko_rot / "jobbko.sqlite")
        post = ko.hamta_jobb(str(start["jobbko_id"]))
        assert post is not None and post.status == "ko" and post.typ == "2d"

        # Kör riktig bakgrundsarbetare (engångskörning) som konsument!
        arb_res = kor_arbetare(
            ko,
            lagring_typ="lokal",
            enhet="cpu",
            en_gang=True,
            installera_signaler=False,
            arbetsrot=tmp_path / "arbetsrot",
        )
        assert arb_res.antal_klara == 1, arb_res

        # Polla status via FragaTjanst -> speglar nu 'klar' och ger komplett fysikresultat!
        slut = tjanst.korning_status(kid)
        assert slut["status"] == "klar", slut
        resultat = tjanst.resultat(kid)
        varden = {x["scenario"]: x["varden"] for x in resultat["tabeller"][0]["rader"]}
        assert varden["fore"]["volymfel_rel"] < 1e-9
        assert varden["efter"]["max_djup_m"] > 0.0
    finally:
        tjanst.stang()


# ------------------------------------------------------------------ 8. M5 del 2: floden_mcp/cli.py cwd


def test_m5_floden_mcp_cli_bygg_aterstaller_cwd_vid_lyckad_och_felande_start(
    tmp_path: Path,
) -> None:
    """`floden_mcp.cli.bygg` återställer `Path.cwd()` i `finally` både vid normal start och vid fel."""
    fore_cwd = Path.cwd().resolve()

    # 1. Lyckad start mot en separat rotkatalog med minimal config.toml.
    rot_ok = tmp_path / "rot_ok"
    rot_ok.mkdir()
    (rot_ok / "config.toml").write_text("", encoding="utf-8")
    server, _policy, _logg, app = mcp_bygg(rot_ok)
    try:
        assert server is not None
        assert Path.cwd().resolve() == fore_cwd
    finally:
        app.stang()

    # 2. Felande start (ogiltig dataklass -> McpStartFel) återställer också `cwd`!
    rot_fel = tmp_path / "rot_fel"
    rot_fel.mkdir()
    (rot_fel / "config.toml").write_text("", encoding="utf-8")
    with pytest.raises(McpStartFel):
        mcp_bygg(rot_fel, tillat_klass="ogiltig_klass_xyz")
    assert Path.cwd().resolve() == fore_cwd
