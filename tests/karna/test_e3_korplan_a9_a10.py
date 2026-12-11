"""Tester för Etapp 3B: A9 (förhandsnekande körplan) och A10 (atomiska delresultat)."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import pytest

from gemensamt.manifest import las_manifest as las_run_manifest
from karna import analyslosare as al_mod
from karna import korplan as korplan_mod
from karna.analyslosare import (
    Analyslosare,
    LosarKontext,
    LosarUtdata,
    registrera_losare,
)
from karna.korplan import (
    ForhandsgranskningFel,
    ForhandsgranskningGranser,
    TidsgransFel,
    forhandsgranska,
    kor_utredning,
    planera,
)
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from testsvit.k1_io import skriv_geotiff
from webb.api import FlodenApiApp

REPO = Path(__file__).resolve().parents[2]


def _avregistrera(namn: str) -> None:
    al_mod._REGISTER.pop(namn, None)  # noqa: SLF001


def _skapa_k1_v2_ruta(
    mapp: Path,
    *,
    x_min: float = 150_000.0,
    y_min: float = 6_580_000.0,
    n: int = 20,
    dx: float = 1.0,
    nan_terrang: bool = False,
    nan_mark: bool = False,
    markslag: np.ndarray[Any, Any] | None = None,
    over_troskel: bool = False,
) -> Path:
    mapp.mkdir(parents=True, exist_ok=True)
    y_max = y_min + n * dx
    terr = np.full((n, n), 12.0, dtype=np.float32)
    if nan_terrang:
        terr[:4, :4] = np.nan
    ms = (
        np.full((n, n), 1, dtype=np.uint8)
        if markslag is None
        else np.asarray(markslag, dtype=np.uint8)
    )
    osak = np.full((n, n), 0.02, dtype=np.float32)
    mark_z = terr.copy()
    if nan_mark:
        mark_z[:4, :4] = np.nan
    kw = {"x_min": x_min, "y_max": y_max, "pixelstorlek": dx}
    skriv_geotiff(mapp / "mark.tif", mark_z, **kw)
    skriv_geotiff(mapp / "terrang.tif", terr, **kw)
    skriv_geotiff(mapp / "osakerhet.tif", osak, **kw)
    skriv_geotiff(mapp / "markslag.tif", ms, **kw)
    hus = (
        ByggnadsPost(
            byggnad_id="b1",
            polygon=(
                (x_min + 2.0, y_min + 2.0),
                (x_min + 6.0, y_min + 2.0),
                (x_min + 6.0, y_min + 6.0),
                (x_min + 2.0, y_min + 6.0),
                (x_min + 2.0, y_min + 2.0),
            ),
            takhojd_rh2000=20.0,
            markhojd_rh2000=12.0,
            hojd_m=8.0,
            kalla="laser",
            takform="platt",
            hojdkalla="laser_klass6",
        ),
    )
    skriv_byggnader_gpkg(mapp / "byggnader.gpkg", hus, (x_min, y_min, x_min + n * dx, y_max))
    rec: dict[str, Any] = {"ruta_id": mapp.name, "k1_version": 2, "overlapp_m": 0.0}
    if over_troskel:
        rec["over_troskel"] = True
    (mapp / "recept.json").write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return mapp


# --------------------------------------------------------------------------- A9


def test_forhandsgranska_godkanner_rimlig_plan_och_beraknar_celler_ram_tid(tmp_path: Path) -> None:
    bas = _skapa_k1_v2_ruta(tmp_path / "k1_ok", n=24, dx=0.5)
    cache = ResultatCache(tmp_path / "cache")
    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "a9-ok",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "skyfall",
                    "losare": "vatten.statisk_fyllning",
                    "parametrar": {"regn_mm": 50.0, "takvatten": False},
                }
            ],
        },
        tmp_path,
    )
    plan = planera(fraga, cache)
    res = forhandsgranska(plan, ram_grans_mb=512.0, tid_grans_s=60.0)
    assert res.godkand is True
    assert res.hinder == ()
    assert len(res.jobb) == 1
    assert res.jobb[0].uppskattat_celler == 24 * 24
    assert res.jobb[0].uppskattad_ram_mb > 0.0
    assert res.jobb[0].uppskattad_tid_s > 0.0
    assert res.jobb[0].nan_celler == 0

    # Efter körning är jobbet i cache -> förhandsgranskning räknar 0 MB / 0 s beräkningskostnad.
    kor_utredning(fraga, cache, tmp_path / "ut")
    plan_cachad = planera(fraga, cache)
    res_cachad = forhandsgranska(plan_cachad, ram_grans_mb=1.0, tid_grans_s=0.001)
    assert res_cachad.godkand is True
    assert res_cachad.max_uppskattad_ram_mb == 0.0
    assert res_cachad.total_uppskattad_tid_s == 0.0


def test_forhandsgranska_nekar_ram_och_tidsgrans_med_subgrid_atgard(tmp_path: Path) -> None:
    bas = _skapa_k1_v2_ruta(tmp_path / "k1_stor", n=120, dx=0.5)  # 14 400 celler
    cache = ResultatCache(tmp_path / "cache")

    def _plan_2d(subgrid: int) -> Any:
        fraga = fraga_fran_dict(
            {
                "kontrakt": "K20/v1",
                "fraga_id": f"a9-2d-sg{subgrid}",
                "scenarier": {"bas": {"bas": str(bas)}},
                "analyser": [
                    {
                        "id": "skyfall2d",
                        "losare": "vatten.2d",
                        "parametrar": {
                            "regn_mm": 60.0,
                            "varaktighet_min": 60.0,
                            "subgrid_faktor": subgrid,
                            "takvatten": False,
                        },
                    }
                ],
            },
            tmp_path,
        )
        return planera(fraga, cache)

    plan_sg1 = _plan_2d(1)
    plan_sg2 = _plan_2d(2)
    res_sg1 = forhandsgranska(plan_sg1, ram_grans_mb=20.0, tid_grans_s=1.0)
    res_sg2 = forhandsgranska(plan_sg2, ram_grans_mb=512.0, tid_grans_s=60.0)

    assert res_sg1.godkand is False
    assert any("RAM" in h for h in res_sg1.hinder)
    assert any("körtid" in h for h in res_sg1.hinder)
    assert any("subgrid_faktor=2" in a for a in res_sg1.atgarder)
    assert res_sg1.jobb[0].uppskattat_celler == 14_400
    assert res_sg2.jobb[0].uppskattat_celler == 3_600
    assert res_sg2.jobb[0].uppskattad_tid_s < res_sg1.jobb[0].uppskattad_tid_s
    assert res_sg2.godkand is True


def test_forhandsgranska_nekar_nan_i_dagsljus_och_over_troskel(tmp_path: Path) -> None:
    cache = ResultatCache(tmp_path / "cache")

    # 1. Partiell NaN (4 % < 50 %) i terrang.tif tillåts i dagsljus med tydlig osaker_data-varning
    #    (Joels krav #3), medan >= 50 % NaN blockeras hårt i förväg.
    bas_nan = _skapa_k1_v2_ruta(tmp_path / "k1_nan", n=20, dx=1.0, nan_terrang=True)
    fraga_dag = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "a9-dag-nan",
            "scenarier": {"bas": {"bas": str(bas_nan)}},
            "analyser": [
                {
                    "id": "svf",
                    "losare": "dagsljus.svf_mark",
                    "parametrar": {"cellstorlek_m": 1.0, "azimutriktningar": 8},
                }
            ],
        },
        tmp_path,
    )
    res_nan = forhandsgranska(planera(fraga_dag, cache))
    assert res_nan.godkand is True
    assert res_nan.jobb[0].nan_celler == 16
    assert any("osaker_data" in v or "höjddata" in v for v in res_nan.varningar)

    # >= 50 % NaN i kärnan blockerar fortfarande hårt i förhandsgranskningen.
    bas_katastrof = _skapa_k1_v2_ruta(tmp_path / "k1_nan_60", n=20, dx=1.0, nan_terrang=False)
    from testsvit.k1_io import las_geotiff

    z_kat, geo_kat = las_geotiff(bas_katastrof / "terrang.tif")
    z_kat[:12, :] = np.nan  # 240 / 400 = 60 % (>= 50 %)
    skriv_geotiff(
        bas_katastrof / "terrang.tif",
        z_kat.astype(np.float32),
        x_min=geo_kat.x_min,
        y_max=geo_kat.y_max,
        pixelstorlek=geo_kat.pixelstorlek_x,
    )
    fraga_kat = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "a9-dag-nan-60",
            "scenarier": {"bas": {"bas": str(bas_katastrof)}},
            "analyser": [
                {
                    "id": "svf",
                    "losare": "dagsljus.svf_mark",
                    "parametrar": {"cellstorlek_m": 1.0, "azimutriktningar": 8},
                }
            ],
        },
        tmp_path,
    )
    res_kat = forhandsgranska(planera(fraga_kat, cache))
    assert res_kat.godkand is False
    assert res_kat.jobb[0].nan_celler == 240
    assert any("NaN" in h for h in res_kat.hinder)

    # 2. over_troskel i recept.json blockerar vatten i förväg.
    bas_over = _skapa_k1_v2_ruta(tmp_path / "k1_over", n=20, dx=1.0, over_troskel=True)
    fraga_vat = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "a9-over-troskel",
            "scenarier": {"bas": {"bas": str(bas_over)}},
            "analyser": [
                {
                    "id": "skyfall",
                    "losare": "vatten.statisk_fyllning",
                    "parametrar": {"regn_mm": 40.0, "takvatten": False},
                }
            ],
        },
        tmp_path,
    )
    res_over = forhandsgranska(planera(fraga_vat, cache))
    assert res_over.godkand is False
    assert any("over_troskel" in h for h in res_over.hinder)


def test_forhandsgranska_ekologi_flackantal_och_adaptiv_cellstorlek(tmp_path: Path) -> None:
    # Bygg 8 tydligt skilda skogsfläckar (K1 markslag=5 -> ekologi skog=4, 4×4 celler à 10 m
    # = 1600 m²/fläck, över ek_insekter min_area_m2=1000 m²).
    n = 40  # 40×40 celler à 10 m = 400×400 m
    ms = np.full((n, n), 1, dtype=np.uint8)
    for r in range(2):
        for c in range(4):
            r0 = 2 + r * 16
            c0 = 2 + c * 9
            ms[r0 : r0 + 4, c0 : c0 + 4] = 5  # K1 skog (1600 m² per fläck)

    bas = _skapa_k1_v2_ruta(tmp_path / "k1_eko", n=n, dx=10.0, markslag=ms)
    cache = ResultatCache(tmp_path / "cache")
    fraga_eko = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "a9-eko-flackar",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "konn",
                    "losare": "ekologi.konnektivitet",
                    "parametrar": {
                        "artprofil": "ek_insekter",
                        "cellstorlek_m": 10.0,
                        "max_flackar": 40,
                    },
                }
            ],
        },
        tmp_path,
    )
    plan = planera(fraga_eko, cache)
    # Gräns 4 fläckar mot 8 uppmätta fläckar -> nekas och rekommenderar adaptiv cellstorlek!
    res = forhandsgranska(plan, max_ekologi_flackar=4)
    assert res.godkand is False
    j = res.jobb[0]
    assert j.ekologi_flackar is not None and j.ekologi_flackar >= 6
    assert j.rekommenderad_cellstorlek_m is not None and j.rekommenderad_cellstorlek_m > 10.0
    assert any("habitatfläckar" in h for h in res.hinder)
    assert any("adaptiv cellstorlek" in a for a in res.atgarder)


def test_kor_utredning_med_forhandsgranska_granser_nekar_fore_start(tmp_path: Path) -> None:
    anrop: list[str] = []

    class _SpionLosare(Analyslosare):
        namn: ClassVar[str] = "vatten.test_a9_spion"
        doman: ClassVar[str] = "vatten"
        version: ClassVar[str] = "1"
        utdataroller: ClassVar[tuple[str, ...]] = ("ut",)

        def kor(self, kontext: LosarKontext) -> LosarUtdata:
            anrop.append(kontext.scenario.id)
            (kontext.utmapp / "ut.txt").write_text("ok", encoding="utf-8")
            return LosarUtdata(filer={"ut": "ut.txt"}, matvarden={"ok": 1})

    registrera_losare(_SpionLosare())
    try:
        bas = _skapa_k1_v2_ruta(tmp_path / "k1_spion", n=20, dx=1.0)
        cache = ResultatCache(tmp_path / "cache")
        fraga = fraga_fran_dict(
            {
                "kontrakt": "K20/v1",
                "fraga_id": "a9-neka-fore-start",
                "scenarier": {"bas": {"bas": str(bas)}},
                "analyser": [{"id": "a", "losare": "vatten.test_a9_spion"}],
            },
            tmp_path,
        )
        with pytest.raises(ForhandsgranskningFel) as exc_info:
            kor_utredning(
                fraga,
                cache,
                tmp_path / "ut",
                forhandsgranska_granser=ForhandsgranskningGranser(ram_grans_mb=5.0),
            )
        assert exc_info.value.resultat.godkand is False
        assert anrop == []  # Lösaren fick aldrig starta!
        assert not (tmp_path / "ut").exists()
    finally:
        _avregistrera("vatten.test_a9_spion")


def test_webb_api_nekar_omojlig_korning_direkt_med_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "10")
    monkeypatch.setenv("FLODEN_JOBB_MAX_TID_S", "0.1")
    bas = _skapa_k1_v2_ruta(tmp_path / "k1_webb", n=60, dx=0.5)
    fdir = tmp_path / "fragor"
    fdir.mkdir()
    (fdir / "tung_2d.toml").write_text(
        'kontrakt = "K20/v1"\n'
        'fraga_id = "tung-2d"\n'
        'beskrivning = "Tung 2D-körning för A9-test"\n\n'
        f'[scenarier.bas]\nbas = "{bas.as_posix()}"\n\n'
        '[[analyser]]\nid = "skyfall2d"\nlosare = "vatten.2d"\n'
        "parametrar = { regn_mm = 60.0, varaktighet_min = 60.0, takvatten = false }\n",
        encoding="utf-8",
    )
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[fdir],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    try:
        # POST /plan returnerar 200 med förhandsgranskning (godkand=False).
        st_p, _, raw_p = app.hantera_forfragan("POST", "/api/fragor/tung_2d/plan")
        assert st_p == 200
        plan_d = json.loads(raw_p.decode("utf-8"))
        assert plan_d["forhandsgranskning"]["godkand"] is False
        assert plan_d["forhandsgranskning"]["hinder"]

        # POST /kor nekas omedelbart med HTTP 422 och köar ingen körning.
        st_k, _, raw_k = app.hantera_forfragan("POST", "/api/fragor/tung_2d/kor")
        assert st_k == 422
        fel_d = json.loads(raw_k.decode("utf-8"))
        assert fel_d["status"] == 422
        assert fel_d["hinder"]
        assert any("subgrid_faktor=2" in a for a in fel_d["atgarder"])
        assert app.fragor.ko_status()["koade"] == 0
        assert app.fragor.ko_status()["pagaende"] == 0
    finally:
        app.stang()


# --------------------------------------------------------------------------- A10


def test_a10_delresultat_overlever_timeout_pa_jobb_3_av_4_och_omstart_kor_bara_3_och_4(
    tmp_path: Path,
) -> None:
    """4 jobb: jobb 3 kastar TimeoutError -> jobb 1–2 finns redan komplett i ResultatCache med
    giltig run.json; omstart kör BARA jobb 3–4 (jobb 1–2 är cacheträffar!)."""
    korda: list[str] = []
    ska_falla = {"s3": True}

    class _FyraJobbLosare(Analyslosare):
        namn: ClassVar[str] = "vatten.test_a10_fyra_jobb"
        doman: ClassVar[str] = "vatten"
        version: ClassVar[str] = "1"
        utdataroller: ClassVar[tuple[str, ...]] = ("resultat",)

        def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
            return {"etikett": str(parametrar.get("etikett", "x"))}

        def kor(self, kontext: LosarKontext) -> LosarUtdata:
            et = str(kontext.parametrar["etikett"])
            korda.append(et)
            if et == "s3" and ska_falla["s3"]:
                ska_falla["s3"] = False
                raise TimeoutError("Simulerad tidsgräns på jobb 3 av 4")
            (kontext.utmapp / "res.json").write_text(
                json.dumps({"etikett": et}), encoding="utf-8"
            )
            return LosarUtdata(filer={"resultat": "res.json"}, matvarden={"etikett": et})

    registrera_losare(_FyraJobbLosare())
    try:
        bas = _skapa_k1_v2_ruta(tmp_path / "k1_a10", n=12, dx=1.0)
        cache = ResultatCache(tmp_path / "cache")
        utmapp = tmp_path / "ut"

        fraga = fraga_fran_dict(
            {
                "kontrakt": "K20/v1",
                "fraga_id": "a10-fyra-jobb",
                "scenarier": {"bas": {"bas": str(bas)}},
                "analyser": [
                    {
                        "id": "j1",
                        "losare": "vatten.test_a10_fyra_jobb",
                        "parametrar": {"etikett": "s1"},
                    },
                    {
                        "id": "j2",
                        "losare": "vatten.test_a10_fyra_jobb",
                        "parametrar": {"etikett": "s2"},
                    },
                    {
                        "id": "j3",
                        "losare": "vatten.test_a10_fyra_jobb",
                        "parametrar": {"etikett": "s3"},
                    },
                    {
                        "id": "j4",
                        "losare": "vatten.test_a10_fyra_jobb",
                        "parametrar": {"etikett": "s4"},
                    },
                ],
            },
            tmp_path,
        )

        plan_fore = planera(fraga, cache)
        assert plan_fore.sammanfattning() == {"jobb": 4, "i_cache": 0, "att_kora": 4}

        # Första försöket: jobb 1 och 2 körs och sparas atomiskt; jobb 3 kastar TimeoutError.
        with pytest.raises(TimeoutError, match="jobb 3 av 4"):
            kor_utredning(fraga, cache, utmapp, plan=plan_fore)

        assert korda == ["s1", "s2", "s3"]
        # Jobb 1 och 2 ligger redan komplett i ResultatCache med giltig K0 run.json; jobb 3–4 ej.
        for idx in (0, 1):
            nyckel = plan_fore.jobb[idx].nyckel
            assert cache.finns("jobb", nyckel)
            run_fil = cache.jobbmapp(nyckel) / "run.json"
            assert run_fil.is_file()
            manifest = las_run_manifest(run_fil)
            assert manifest.kontrakt == "K0/v1"
        for idx in (2, 3):
            assert not cache.finns("jobb", plan_fore.jobb[idx].nyckel)
        assert list((tmp_path / "cache").rglob("*.tmp")) == []

        # Omstart: planera() ser jobb 1–2 som cacheträffar -> kor_utredning() kör BARA jobb 3–4!
        plan_efter = planera(fraga, cache)
        assert plan_efter.sammanfattning() == {"jobb": 4, "i_cache": 2, "att_kora": 2}
        assert [j.i_cache for j in plan_efter.jobb] == [True, True, False, False]

        korda.clear()
        res = kor_utredning(fraga, cache, utmapp, plan=plan_efter)
        assert korda == ["s3", "s4"]
        assert [j["fran_cache"] for j in res.sammanstallning["jobb"]] == [True, True, False, False]
        for aid in ("j1", "j2", "j3", "j4"):
            assert (utmapp / aid / "bas" / "res.json").is_file()
            assert (utmapp / aid / "bas" / "run.json").is_file()
    finally:
        _avregistrera("vatten.test_a10_fyra_jobb")


def test_a10_tidsgrans_s_avbryter_mellan_jobb_och_bevarar_tidigare_i_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`tidsgrans_s` i `kor_utredning` kastar `TidsgransFel` (TimeoutError) efter jobb 2 av 4
    med jobb 1–2 säkert sparade i cachen; omstart kör enbart jobb 3–4."""
    korda: list[str] = []
    klocka = {"t": 0.0}

    def _falsk_klocka() -> float:
        return klocka["t"]

    class _LangsamLosare(Analyslosare):
        namn: ClassVar[str] = "vatten.test_a10_tidsgrans"
        doman: ClassVar[str] = "vatten"
        version: ClassVar[str] = "1"
        utdataroller: ClassVar[tuple[str, ...]] = ("resultat",)

        def validera_parametrar(self, parametrar: Mapping[str, Any]) -> dict[str, Any]:
            return {"steg": int(parametrar["steg"])}

        def kor(self, kontext: LosarKontext) -> LosarUtdata:
            steg = int(kontext.parametrar["steg"])
            korda.append(f"steg-{steg}")
            klocka["t"] += 6.0  # Varje jobb tar 6 s simulerad väggklocktid
            (kontext.utmapp / "out.txt").write_text(f"steg-{steg}", encoding="utf-8")
            return LosarUtdata(filer={"resultat": "out.txt"}, matvarden={"steg": steg})

    registrera_losare(_LangsamLosare())
    try:
        bas = _skapa_k1_v2_ruta(tmp_path / "k1_tid", n=12, dx=1.0)
        cache = ResultatCache(tmp_path / "cache")
        utmapp = tmp_path / "ut_tid"
        fraga = fraga_fran_dict(
            {
                "kontrakt": "K20/v1",
                "fraga_id": "a10-tidsgrans",
                "scenarier": {"bas": {"bas": str(bas)}},
                "analyser": [
                    {
                        "id": f"a{i}",
                        "losare": "vatten.test_a10_tidsgrans",
                        "parametrar": {"steg": i},
                    }
                    for i in (1, 2, 3, 4)
                ],
            },
            tmp_path,
        )

        monkeypatch.setattr(korplan_mod.time, "perf_counter", _falsk_klocka)
        with pytest.raises(TidsgransFel) as exc_info:
            kor_utredning(fraga, cache, utmapp, tidsgrans_s=10.0)

        # Efter jobb 1 (6 s) fortsätter jobb 2 (12 s >= 10 s) -> 1–2 sparade, avbryts före jobb 3!
        assert isinstance(exc_info.value, TimeoutError)
        assert exc_info.value.sparade_jobb == 2
        assert exc_info.value.totalt_jobb == 4
        assert korda == ["steg-1", "steg-2"]

        plan_omstart = planera(fraga, cache)
        assert plan_omstart.sammanfattning() == {"jobb": 4, "i_cache": 2, "att_kora": 2}

        korda.clear()
        klocka["t"] = 0.0
        res = kor_utredning(fraga, cache, utmapp, plan=plan_omstart, tidsgrans_s=30.0)
        assert korda == ["steg-3", "steg-4"]
        assert res.sammanstallning["sammanfattning"]["i_cache"] == 2
        assert res.sammanstallning["sammanfattning"]["att_kora"] == 2
    finally:
        _avregistrera("vatten.test_a10_tidsgrans")


def test_forhandsgranska_ekologi_natverk_omsamplar_nar_cellstorlek_utelamnas(
    tmp_path: Path,
) -> None:
    """När cellstorlek_m=None och NMD > 250 000 celler speglar _ekologi_detaljer _kor_natverk:
    celler <= 250 000, tid < 300 s, och fläckar räknas på det omsamplade rastret."""
    # 650×650 celler à 10 m = 422 500 celler (> 250 000): motsvarar 500 m K1-ruta + 3 km buffert.
    n = 650
    nmd_arr = np.full((n, n), 42, dtype=np.uint8)  # öppen mark med vegetation
    # 14 distinkta barrskogsfläckar (NMD 111, >= 0.5 ha = >= 50 celler à 10 m / 13 à 20 m)
    for r_i in range(2):
        for c_i in range(7):
            r0 = 40 + r_i * 250
            c0 = 40 + c_i * 80
            nmd_arr[r0 : r0 + 10, c0 : c0 + 10] = 111  # 100×100 m = 1 ha

    nmd_fil = tmp_path / "nmd_650.tif"
    skriv_geotiff(
        nmd_fil,
        nmd_arr,
        x_min=150_000.0 - 3000.0,
        y_max=6_580_000.0 + 3500.0,
        pixelstorlek=10.0,
    )
    bas = _skapa_k1_v2_ruta(tmp_path / "k1_500", x_min=150_000.0, y_min=6_580_000.0, n=50, dx=10.0)
    cache = ResultatCache(tmp_path / "cache_oms")

    # 1. cellstorlek_m utelämnad -> auto-omsampling 10 m -> 20 m (325×325 = 105 625 celler)
    fraga_auto = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "eko-auto-omsampling",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "konn",
                    "losare": "ekologi.konnektivitet",
                    "parametrar": {"natverk": "barrskog-nacka"},
                    "indata": {"nmd": str(nmd_fil)},
                }
            ],
        },
        tmp_path,
    )
    res_auto = forhandsgranska(
        planera(fraga_auto, cache),
        ram_grans_mb=2200.0,
        tid_grans_s=300.0,
    )
    assert res_auto.godkand is True, res_auto.hinder
    jobb_auto = res_auto.jobb[0]
    assert jobb_auto.uppskattat_celler == 325 * 325
    assert jobb_auto.uppskattat_celler <= 250_000
    assert jobb_auto.uppskattad_tid_s <= 225.0
    assert jobb_auto.uppskattad_tid_s < 300.0
    assert jobb_auto.ekologi_flackar == 14

    # 2. Uttrycklig cellstorlek_m = 10.0 behåller 422 500 celler och nekas av celltak & tidsgräns.
    fraga_fin = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "eko-explicit-10m",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "konn",
                    "losare": "ekologi.konnektivitet",
                    "parametrar": {"natverk": "barrskog-nacka", "cellstorlek_m": 10.0},
                    "indata": {"nmd": str(nmd_fil)},
                }
            ],
        },
        tmp_path,
    )
    res_fin = forhandsgranska(
        planera(fraga_fin, cache),
        ram_grans_mb=2200.0,
        tid_grans_s=300.0,
    )
    assert res_fin.godkand is False
    assert res_fin.jobb[0].uppskattat_celler == 650 * 650
    assert any("celltaket" in h for h in res_fin.hinder)


def test_forhandsgranska_dagsljus_skiljer_mosaikbuffert_fran_malfonster_och_horisont(
    tmp_path: Path,
) -> None:
    """Dagsljus: RAM/tid beräknas för målfönstret (`j.ruta`) + DSM-mosaik, inte `4*az` över hela
    påverkansbufferten, och förberäknad `horisont.npz` sänker tidskostnaden för sol/svf."""
    # 3×3 K1 v2-rutor à 500×500 m med dx=1.0 m -> 2 250 000 mosaikceller, 250 000 målceller.
    vy_rot = tmp_path / "_s3_vy"
    k1_rot = vy_rot / "k1"
    x0, y0 = 150_000.0, 6_580_000.0
    for dx_i in (-1, 0, 1):
        for dy_i in (-1, 0, 1):
            rx = x0 + dx_i * 500.0
            ry = y0 + dy_i * 500.0
            rnamn = f"mm_{int(rx)}_{int(ry)}"
            _skapa_k1_v2_ruta(k1_rot / rnamn, x_min=rx, y_min=ry, n=500, dx=1.0)

    cache = ResultatCache(tmp_path / "cache_dag")
    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "dag-500m-buffert",
            "scenarier": {"bas": {"bas": str(k1_rot)}},
            "analyser": [
                {
                    "id": "sol",
                    "losare": "dagsljus.soltimmar_mark",
                    "fokus": [x0 + 50.0, y0 + 50.0, x0 + 450.0, y0 + 450.0],
                    "parametrar": {
                        "datum": ["2026-03-20"],
                        "steg_min": 10,
                        "azimutriktningar": 180,
                        "cellstorlek_m": 1.0,
                        "hojd_max_m": 60.0,
                        "h_min_grader": 5.0,
                    },
                },
                {
                    "id": "svf",
                    "losare": "dagsljus.svf_mark",
                    "fokus": [x0 + 50.0, y0 + 50.0, x0 + 450.0, y0 + 450.0],
                    "parametrar": {
                        "azimutriktningar": 180,
                        "cellstorlek_m": 1.0,
                        "hojd_max_m": 60.0,
                        "h_min_grader": 5.0,
                    },
                },
                {
                    "id": "vsc",
                    "losare": "dagsljus.vsc_fasad",
                    "fokus": [x0 + 50.0, y0 + 50.0, x0 + 450.0, y0 + 450.0],
                    "parametrar": {
                        "cellstorlek_m": 1.0,
                        "hojd_max_m": 60.0,
                        "h_min_grader": 5.0,
                        "fasad_steg_m": 6.0,
                        "vaningshojd_m": 3.0,
                    },
                },
            ],
        },
        tmp_path,
    )

    plan = planera(fraga, cache)
    res_utan = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=300.0)
    assert res_utan.godkand is True, res_utan.hinder
    per_id = {j.analys_id: j for j in res_utan.jobb}
    assert per_id["sol"].uppskattat_celler == 250_000
    assert per_id["svf"].uppskattat_celler == 250_000
    assert per_id["vsc"].uppskattat_celler == 250_000
    # Gränserna gäller minnet utöver barnprocessens baslinje (24 MB när testet skrevs, uppmätta
    # 260 MB sedan åtgärdsplan 2.2).
    bas = korplan_mod._BAS_RAM_MB
    assert per_id["sol"].uppskattad_ram_mb - bas < 400.0 - 24.0
    assert per_id["vsc"].uppskattad_ram_mb - bas < 250.0 - 24.0
    # Etapp 4.1: tiden följer horisontpassets cellsteg (kalibrerat i bench/forhandsgranskning),
    # inte celler × 6e-5 × az/36 (75 s): sol räknar bara solens 91 riktningar, SVF alla 180.
    assert 30.0 < per_id["sol"].uppskattad_tid_s < 75.0
    bas_tid = korplan_mod.KALIBRERING["dagsljus.horisontpass"].tid_bas_s
    assert per_id["svf"].uppskattad_tid_s - bas_tid == pytest.approx(
        (per_id["sol"].uppskattad_tid_s - bas_tid) * 180 / 91, rel=0.05
    )

    # Med förberäknad horisont i `<vy_rot>/horisont/` sänks beräkningstiden för sol och svf.
    rut_id = f"mm_{int(x0)}_{int(y0)}"
    hor_rut = vy_rot / "horisont" / rut_id
    hor_rut.mkdir(parents=True, exist_ok=True)
    np.savez(hor_rut / "horisont.npz", h_rad=np.zeros((1, 1, 1), dtype=np.float32))
    radie = 60.0 / math.tan(math.radians(5.0))
    (hor_rut / "horisont.json").write_text(
        json.dumps(
            {
                "azimutriktningar": 180,
                "max_avstand_m": radie,
                "cellstorlek_m": 1.0,
                "omsampling": "medel",
                "vegetation": False,
            }
        ),
        encoding="utf-8",
    )
    res_med = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=300.0)
    assert res_med.godkand is True, res_med.hinder
    per_med = {j.analys_id: j for j in res_med.jobb}
    assert per_med["sol"].uppskattad_tid_s < 10.0
    assert per_med["svf"].uppskattad_tid_s < 10.0
    assert per_med["vsc"].uppskattad_tid_s == per_id["vsc"].uppskattad_tid_s


def test_forhandsgranska_ekologi_byggnadsklyvning_och_dagsljus_fin_cellstorlek(
    tmp_path: Path,
) -> None:
    """1) _ekologi_detaljer lägger på K1/K9-byggnader (markslag=2 -> NMD 51) så delade fläckar
    fångas. 2) dagsljus.* klämmer inte upp uttrycklig cellstorlek_m < dx_base."""
    # En sammanhängande NMD 111-skogsfläck (24x24 à 10 m) kluven i 4 delar av K1-byggnadskors
    ms = np.full((40, 40), 5, dtype=np.uint8)  # hårdgjord mark utan habitat
    ms[8:32, 19:21] = 2  # K1-byggnadsremsa vertikalt
    ms[19:21, 8:32] = 2  # horisontellt -> 4 skilda 11x11 (12 100 m²) rutor > 5 000 m²
    ruta = _skapa_k1_v2_ruta(tmp_path / "k1_eko_split", n=40, dx=10.0, markslag=ms)

    nmd_fil = tmp_path / "nmd_hel.tif"
    nmd_koder = np.full((40, 40), 42, dtype=np.uint8)
    nmd_koder[8:32, 8:32] = 111  # 1 enda sammanhängande barrskogspatch i rå NMD
    skriv_geotiff(
        nmd_fil,
        nmd_koder,
        x_min=150_000.0,
        y_max=6_580_000.0 + 400.0,
        pixelstorlek=10.0,
    )

    cache_eko = ResultatCache(tmp_path / "cache_eko_split")
    fraga_eko = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "eko-k1-split",
            "scenarier": {"bas": {"bas": str(ruta)}},
            "analyser": [
                {
                    "id": "eko",
                    "losare": "ekologi.konnektivitet",
                    "indata": {"nmd": str(nmd_fil)},
                    "parametrar": {
                        "natverk": "barrskog-nacka",
                        "cellstorlek_m": 10.0,
                        "max_flackar": 2,
                    },
                }
            ],
        },
        tmp_path,
    )
    res_eko = forhandsgranska(planera(fraga_eko, cache_eko))
    assert res_eko.godkand is False
    assert res_eko.jobb[0].ekologi_flackar == 4
    assert any("4 habitatfläckar" in h for h in res_eko.hinder)

    # 2. Dagsljus med dx_base=1.0 och uttrycklig cellstorlek_m=0.5 ger 4x celler jämfört med 1.0 m
    ruta_dag = _skapa_k1_v2_ruta(tmp_path / "k1_dag_fin", n=40, dx=1.0)
    cache_dag = ResultatCache(tmp_path / "cache_dag_fin")
    fraga_dag = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "dag-fin-cell",
            "scenarier": {"bas": {"bas": str(ruta_dag)}},
            "analyser": [
                {
                    "id": "svf_fin",
                    "losare": "dagsljus.svf_mark",
                    "parametrar": {"cellstorlek_m": 0.5, "azimutriktningar": 16},
                }
            ],
        },
        tmp_path,
    )
    res_dag = forhandsgranska(planera(fraga_dag, cache_dag))
    assert res_dag.jobb[0].uppskattat_celler == 80 * 80
