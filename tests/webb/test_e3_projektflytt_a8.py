# ruff: noqa: E501, F811
"""Tester för Etapp 3B: A8 (aktiv projektflytt med nuläges-diff + RBAC/IDOR/CSRF) och F21
(deduplicerade projektbundna grundfrågor utan `skyfall-2..skyfall-9`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from geografi.modell import KONTRAKT_GEOGRAFI, lagra, las_manifest, skriv_manifest
from karna.utredning import las_fraga
from kommuner.konfig import KommunKonfig, las_kommun
from kommuner.projekt import (
    hitta_grundfraga_fil,
    kor_projekt,
    las_projekt,
    lista_projekt_grundfragor,
    skapa_projekt,
    skriv_fragor,
)
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from sankgraf.typer import MARKSLAG_BYGGNAD
from tests.konto.conftest import Miljo, miljo  # noqa: F401
from tests.webb.test_skapa_projekt import Varld, skapa
from testsvit.k1_io import skriv_geotiff
from webb.fragor import FragaTjanst
from webb.projektflytt import ProjektflyttFel, flytta_projekt, torrkor_projektflytt
from webb.projektkalla import bygg_geografikalla, hitta_projektmapp, projekt_oppenhet

REPO = Path(__file__).resolve().parents[2]
E0, N0 = 150_000.0, 6_580_000.0


def _kommun_konfig() -> KommunKonfig:
    return las_kommun("goteborg", rot=REPO)


def _skapa_geografi_version(
    geo_rot: Path,
    *,
    geo_id: str = "goteborg-test",
    version: str = "v1",
    x_min: float = E0,
    y_min: float = N0,
    sida_m: float = 40.0,
    dx: float = 1.0,
    z_offset_m: float = 0.0,
    sanka_djup_m: float = 0.4,
    byggnader: tuple[ByggnadsPost, ...] = (),
    nan_i_terrang: bool = False,
    karna_krymp_m: float = 4.0,
) -> tuple[str, str]:
    """Bygger en komplett K46-geografi (`id@version`) med K1 v2-ruta och returnerar `(ref, sha)`."""
    n = int(round(sida_m / dx))
    y_max = y_min + sida_m
    xs = x_min + (np.arange(n, dtype=np.float32) + 0.5) * dx
    ys = y_max - (np.arange(n, dtype=np.float32) + 0.5) * dx
    xx, yy = np.meshgrid(xs, ys)
    cx, cy = x_min + sida_m / 2.0, y_min + sida_m / 2.0

    # Skålformad sänka i mitten så statisk skyfallsfyllning ger deterministiskt djup.
    dist = np.hypot(xx - cx, yy - cy)
    terr = (12.0 + z_offset_m + 0.02 * dist).astype(np.float32)
    terr[dist <= 6.0] -= np.float32(sanka_djup_m)
    if nan_i_terrang:
        terr[10:14, 10:14] = np.nan

    ms = np.full((n, n), 1, dtype=np.uint8)
    osak = np.full((n, n), 0.02, dtype=np.float32)

    tmp_k1 = geo_rot / f"_tmp_{geo_id}_{version}"
    rid = f"mm_{int(x_min)}_{int(y_min)}"
    rm = tmp_k1 / rid
    rm.mkdir(parents=True, exist_ok=True)
    kw = {"x_min": x_min, "y_max": y_max, "pixelstorlek": dx}
    skriv_geotiff(rm / "mark.tif", terr, **kw)
    skriv_geotiff(rm / "terrang.tif", terr, **kw)
    skriv_geotiff(rm / "osakerhet.tif", osak, **kw)
    skriv_geotiff(rm / "markslag.tif", ms, **kw)
    skriv_byggnader_gpkg(rm / "byggnader.gpkg", byggnader, (x_min, y_min, x_min + sida_m, y_max))
    (rm / "recept.json").write_text(
        json.dumps({"ruta_id": rid, "k1_version": 2, "overlapp_m": 0.0}) + "\n", encoding="utf-8"
    )
    lager_k1 = lagra(geo_rot, tmp_k1)

    gransen = [x_min, y_min, x_min + sida_m, y_max]
    karna = [
        x_min + karna_krymp_m,
        y_min + karna_krymp_m,
        x_min + sida_m - karna_krymp_m,
        y_max - karna_krymp_m,
    ]
    manifest: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": geo_id,
        "version": version,
        "namn": f"Göteborg test {version}",
        "kommun": "goteborg",
        "status": "publicerad",
        "oppen_for_mcp": True,
        "karna_3011": karna,
        "gransen_3011": gransen,
        "buffert": {"vald_m": karna_krymp_m, "tillrinning_nar_kanten": False},
        "kallor": {
            "hojd": {"kalla": "lantmateriet", "licens": "CC0-1.0"},
            "byggnader": {"kalla": "osm", "licens": "ODbL-1.0", "stangd": False},
        },
        "forberakningar": {
            "tillrinning": {"nar_kanten": False},
            "hojdmodell_kvalitet": {
                "hog_nan_flagga": nan_i_terrang,
                "rutor_over_troskel": [rid] if nan_i_terrang else [],
            },
        },
        "lager": {
            "k1_rutnat": {"sha256": lager_k1.sha256, "filer": len(lager_k1.filer)},
        },
    }
    _, sha = skriv_manifest(geo_rot, manifest)
    return f"{geo_id}@{version}", sha


def _hus(bid: str, x0: float, y0: float, sida: float = 4.0) -> ByggnadsPost:
    return ByggnadsPost(
        byggnad_id=bid,
        polygon=(
            (x0, y0),
            (x0 + sida, y0),
            (x0 + sida, y0 + sida),
            (x0, y0 + sida),
            (x0, y0),
        ),
        takhojd_rh2000=22.0,
        markhojd_rh2000=12.0,
        hojd_m=10.0,
        kalla="laser",
        takform="platt",
        hojdkalla="laser_klass6",
    )


# --------------------------------------------------------------------------- A8 kärnlogik


def test_torrkor_projektflytt_beraknar_exakt_nulagesdiff_och_ror_inga_filer(tmp_path: Path) -> None:
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    kommun = _kommun_konfig()

    hus1 = _hus("b-orig", E0 + 8.0, N0 + 8.0)
    hus2 = _hus("b-nytt", E0 + 26.0, N0 + 26.0)
    ref_v1, sha_v1 = _skapa_geografi_version(
        geo_rot, version="v1", z_offset_m=0.0, sanka_djup_m=0.15, byggnader=(hus1,)
    )
    ref_v2, sha_v2 = _skapa_geografi_version(
        geo_rot, version="v2", z_offset_m=0.50, sanka_djup_m=0.80, byggnader=(hus1, hus2)
    )
    ref_v3_nan, _ = _skapa_geografi_version(
        geo_rot, version="v3", z_offset_m=0.0, sanka_djup_m=0.20, byggnader=(hus1,), nan_i_terrang=True
    )
    ref_v4_liten, _ = _skapa_geografi_version(
        geo_rot,
        version="v4",
        x_min=E0 + 200.0,
        y_min=N0 + 200.0,
        sida_m=20.0,
        byggnader=(),
    )

    avgr = (E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0)
    res = skapa_projekt(
        kommun,
        ref=ref_v1,
        avgransning=avgr,
        namn="Haga Flytt",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=konfig_fil,
        skriv=lambda _: None,
    )
    fore_text = (res.mapp / "projekt.json").read_text(encoding="utf-8")

    # 1. Deterministisk torrkörning v1 -> v2.
    diff = torrkor_projektflytt(res.mapp, geo_rot, ref_v2, regn_mm=80.0)
    assert diff.fran_geografi == ref_v1 and diff.till_geografi == ref_v2
    assert diff.fran_sha256 == sha_v1 and diff.till_sha256 == sha_v2
    assert diff.inom_grans is True and diff.inom_karna is True
    assert diff.byggnader.fore == 1 and diff.byggnader.efter == 2 and diff.byggnader.delta == 1
    assert diff.byggnader.tillagda_ids == ("b-nytt",)
    assert diff.byggnader.borttagna_ids == ()
    # Utanför sänkan är Δz = +0.50 m, inne i sänkan +0.50 - 0.65 = -0.15 m -> median = +0.50 m!
    assert diff.markhojd.antal_celler > 0
    assert diff.markhojd.median_m == pytest.approx(0.50, abs=0.01)
    assert diff.markhojd.max_abs_m is not None and diff.markhojd.max_abs_m >= 0.50
    assert diff.markhojd.p95_abs_m is not None and diff.markhojd.p95_abs_m >= 0.50
    assert diff.nan_varning is None
    # Djupare sänka i v2 samlar samma regnvolym djupare (högre maxdjup, smalare >=0,2 m-yta).
    assert diff.skyfall.beraknad is True
    assert diff.skyfall.delta_max_djup_m is not None and diff.skyfall.delta_max_djup_m > 0.3
    assert diff.skyfall.delta_yta_over_0_2m_m2 is not None and diff.skyfall.delta_yta_over_0_2m_m2 != 0.0
    # Torrkörningen får aldrig ändra projekt.json!
    assert (res.mapp / "projekt.json").read_text(encoding="utf-8") == fore_text

    # 2. NaN-varning på målgeografin (v3).
    diff_nan = torrkor_projektflytt(res.mapp, geo_rot, ref_v3_nan)
    assert diff_nan.nan_varning is not None
    assert "NaN" in diff_nan.nan_varning
    assert diff_nan.markhojd.nan_efter > 0

    # 3. Avgränsning utanför målgeografins yttre gräns -> 422.
    with pytest.raises(ProjektflyttFel) as exc_grans:
        torrkor_projektflytt(res.mapp, geo_rot, ref_v4_liten)
    assert exc_grans.value.status_kod == 422

    # 4. Okänd målgeografi -> 404.
    with pytest.raises(ProjektflyttFel) as exc_saknas:
        torrkor_projektflytt(res.mapp, geo_rot, "goteborg-test@v99")
    assert exc_saknas.value.status_kod == 404


def test_flytta_projekt_uppdaterar_atomiskt_bevarar_k50_och_skriver_flyttlogg(tmp_path: Path) -> None:
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    kommun = _kommun_konfig()

    hus1 = _hus("b-1", E0 + 8.0, N0 + 8.0)
    hus2 = _hus("b-2", E0 + 26.0, N0 + 26.0)
    ref_v1, sha_v1 = _skapa_geografi_version(geo_rot, version="v1", z_offset_m=0.0, byggnader=(hus1,))
    ref_v2, sha_v2 = _skapa_geografi_version(geo_rot, version="v2", z_offset_m=0.25, byggnader=(hus1, hus2))

    avgr = (E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0)
    res = skapa_projekt(
        kommun,
        ref=ref_v1,
        avgransning=avgr,
        namn="Lindholmen Flytt",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=konfig_fil,
        skriv=lambda _: None,
    )

    # Skapa användarritade K50-ritlager och scenarier i både projektmappen och kartverktyg.
    k50_fil = res.mapp / "k50_ritlager.json"
    k50_innehall = json.dumps(
        {
            "kontrakt": "floden-ritlager/v1",
            "lager": [{"id": "mitt-lager", "namn": "Planförslag A", "roll": "forslag"}],
            "objekt": [{"typ": "byggnad_ny", "andring_id": "hus-a", "hojd_m": 16.0}],
        },
        indent=2,
    )
    k50_fil.write_text(k50_innehall, encoding="utf-8")
    scen_fil = res.mapp / "scenarier.json"
    scen_innehall = scen_fil.read_text(encoding="utf-8")

    ut = flytta_projekt(
        res.mapp,
        geo_rot,
        ref_v2,
        utford_av="konto-anna",
        kommun=kommun,
        regn_mm=60.0,
    )
    assert ut["status"] == "flyttat"
    assert ut["fran_geografi"] == ref_v1 and ut["till_geografi"] == ref_v2
    assert ut["fran_sha256"] == sha_v1 and ut["till_sha256"] == sha_v2
    assert ut["antal_flyttar"] == 1

    # projekt.json uppdaterad atomiskt med ny geografi, sha256 och oföränderlig flyttlogg.
    p = las_projekt(res.mapp)
    assert p["geografi"] == ref_v2
    assert p["geografi_manifest_sha256"] == sha_v2
    assert len(p["flyttlogg"]) == 1
    post0 = p["flyttlogg"][0]
    assert post0["fran_geografi"] == ref_v1
    assert post0["till_geografi"] == ref_v2
    assert post0["fran_sha256"] == sha_v1
    assert post0["till_sha256"] == sha_v2
    assert post0["utford_av"] == "konto-anna"
    assert post0["diff_sammanfattning"]["byggnader_delta"] == 1
    assert post0["tidpunkt"]
    assert list(res.mapp.glob("*.tmp")) == []

    # K20-frågorna pekar nu på den nya geografins K1-lager!
    ny_manifest, _ = las_manifest(geo_rot, ref_v2, verifiera=False)
    ny_k1_sha = ny_manifest["lager"]["k1_rutnat"]["sha256"]
    sky_fil = hitta_grundfraga_fil(res.mapp, "skyfall")
    assert sky_fil is not None
    sky_fraga = las_fraga(sky_fil)
    assert ny_k1_sha in str(sky_fraga.scenarier["bas"].bas.resolve())

    # Användarens K50-ritlager och scenarier.json är 100 % orörda!
    assert k50_fil.read_text(encoding="utf-8") == k50_innehall
    assert scen_fil.read_text(encoding="utf-8") == scen_innehall

    # Andra flytt: post #0 i flyttlogg bevaras oförändrad (append-only)!
    ut2 = flytta_projekt(res.mapp, geo_rot, ref_v1, utford_av="konto-bo", kommun=kommun)
    assert ut2["antal_flyttar"] == 2
    p2 = las_projekt(res.mapp)
    assert len(p2["flyttlogg"]) == 2
    assert p2["flyttlogg"][0] == post0
    assert p2["flyttlogg"][1]["fran_geografi"] == ref_v2
    assert p2["flyttlogg"][1]["till_geografi"] == ref_v1


# --------------------------------------------------------------------------- A8 HTTP RBAC/IDOR/CSRF


def test_api_projekt_flytta_rbac_idor_csrf_k50_och_torrkor(
    tmp_path: Path, miljo: Miljo
) -> None:
    """Fullständig säkerhets- och funktionskontroll för `POST /api/projekt/<id>/flytta`."""
    geo_rot = tmp_path / "geo"
    (tmp_path / "config.toml").write_text("", encoding="utf-8")
    kommun = _kommun_konfig()
    hus1 = _hus("b-1", E0 + 8.0, N0 + 8.0)
    hus2 = _hus("b-2", E0 + 26.0, N0 + 26.0)
    _, sha_v1 = _skapa_geografi_version(
        geo_rot, version="v1", z_offset_m=0.0, sanka_djup_m=0.2, byggnader=(hus1,)
    )
    _, sha_v2 = _skapa_geografi_version(
        geo_rot, version="v2", z_offset_m=0.4, sanka_djup_m=0.7, byggnader=(hus1, hus2)
    )
    v = Varld({"rot": tmp_path, "kommun": kommun}, miljo)
    try:
        # Anna (org-ägare/utredare) skapar ett projekt på v1; Bo är bara lasare; Di är utomstående.
        avgr = [E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0]
        st_sk, d_sk = skapa(v, "anna", "Haga API Flytt", avgr)
        assert st_sk == 201, d_sk
        pid = d_sk["projekt_id"]
        mapp = hitta_projektmapp(v.rot / "projekt", pid, tillat_projektid=False)
        assert mapp is not None
        v.reg.ge_projektroll(v.konton["anna"], v.konton["bo"], pid, "lasare")

        # Spara ett ritat K50-scenario i kartverktyget för projektet.
        kv_sc_mapp = v.app.kartverktyg.mapp / pid / "scenarier"
        kv_sc_mapp.mkdir(parents=True, exist_ok=True)
        kv_k50_fil = kv_sc_mapp / "mitt-k50.json"
        kv_k50_text = json.dumps(
            {
                "namn": "Mitt K50-förslag",
                "ritlager": {
                    "kontrakt": "floden-ritlager/v1",
                    "lager": [],
                    "objekt": [{"typ": "byggnad_ny"}],
                },
            },
            indent=2,
        )
        kv_k50_fil.write_text(kv_k50_text, encoding="utf-8")

        # 1. Utloggad -> 401.
        assert (
            v.http(None, "POST", f"/api/projekt/{pid}/flytta", {"geografi": "goteborg-test@v2"})[0]
            == 401
        )
        # 2. Saknad CSRF-header -> 403.
        st_csrf, d_csrf = v.http(
            "anna",
            "POST",
            f"/api/projekt/{pid}/flytta",
            {"geografi": "goteborg-test@v2"},
            csrf=False,
        )
        assert st_csrf == 403, d_csrf
        # 3. Läsare (Bo) -> 403.
        assert (
            v.http("bo", "POST", f"/api/projekt/{pid}/flytta", {"geografi": "goteborg-test@v2"})[0]
            == 403
        )
        # 4. Utomstående / IDOR (Di) mot både Annas projekt och okänt projekt-id -> 403.
        assert (
            v.http("di", "POST", f"/api/projekt/{pid}/flytta", {"geografi": "goteborg-test@v2"})[0]
            == 403
        )
        assert (
            v.http(
                "di",
                "POST",
                "/api/projekt/00000000000000000000000000000000/flytta",
                {"geografi": "goteborg-test@v2"},
            )[0]
            == 403
        )
        # 5. Demokvarteret -> 409.
        assert (
            v.http(
                "cy",
                "POST",
                "/api/projekt/demokvarteret/flytta",
                {"geografi": "goteborg-test@v2"},
            )[0]
            == 409
        )

        # 6. Utredare (Anna) torrkör (torrkor=true) -> 200, ändrar INTE projekt.json.
        st_t, d_t = v.http(
            "anna",
            "POST",
            f"/api/projekt/{pid}/flytta",
            {"geografi": "goteborg-test@v2", "torrkor": True},
        )
        assert st_t == 200, d_t
        assert d_t["status"] == "torrkort" and d_t["torrkor"] is True
        assert d_t["fran_sha256"] == sha_v1 and d_t["till_sha256"] == sha_v2
        assert d_t["diff"]["byggnader"]["delta"] == 1
        assert las_projekt(mapp)["geografi"] == "goteborg-test@v1"

        # 7. Utredare (Anna) genomför flytt (torrkor=false) -> 200, uppdaterar atomiskt + flyttlogg + bevarar K50!
        st_f, d_f = v.http(
            "anna",
            "POST",
            f"/api/projekt/{pid}/flytta",
            {"geografi": "goteborg-test@v2", "torrkor": False},
        )
        assert st_f == 200, d_f
        assert d_f["status"] == "flyttat" and d_f["torrkor"] is False
        assert d_f["till_geografi"] == "goteborg-test@v2"
        assert d_f["flyttlogg_post"]["utford_av"] == v.konton["anna"]
        p_efter = las_projekt(mapp)
        assert p_efter["geografi"] == "goteborg-test@v2"
        assert p_efter["geografi_manifest_sha256"] == sha_v2
        assert len(p_efter["flyttlogg"]) == 1
        assert kv_k50_fil.read_text(encoding="utf-8") == kv_k50_text

        # 8. Superadmin (Cy) kan också flytta tillbaka till v1 med giltig CSRF -> 200.
        st_cy, d_cy = v.http(
            "cy",
            "POST",
            f"/api/projekt/{pid}/flytta",
            {"geografi": "goteborg-test@v1", "torrkor": False},
        )
        assert st_cy == 200, d_cy
        assert d_cy["antal_flyttar"] == 2
        assert las_projekt(mapp)["geografi"] == "goteborg-test@v1"
    finally:
        v.app.stang()


# --------------------------------------------------------------------------- F21


def test_f21_deduplicerade_projektfragor_inga_skyfall_2_dubbletter(tmp_path: Path) -> None:
    """Tre projekt i samma projektrot ger tydliga projektbundna refs (`haga-skyfall`,
    `guldheden-skyfall`, `lindholmen-skyfall`) — aldrig anonyma `skyfall-2`/`dagsljus-2`."""
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    kommun = _kommun_konfig()
    ref_v1, _ = _skapa_geografi_version(geo_rot, version="v1", byggnader=(_hus("b1", E0 + 10.0, N0 + 10.0),))
    avgr = (E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0)

    projekt_res = []
    for namn in ("Haga", "Guldheden", "Lindholmen"):
        projekt_res.append(
            skapa_projekt(
                kommun,
                ref=ref_v1,
                avgransning=avgr,
                namn=namn,
                konto_id=None,
                geo_rot=geo_rot,
                projektrot=proj_rot,
                konfig={},
                konfig_fil=konfig_fil,
                skriv=lambda _: None,
            )
        )

    tjanst = FragaTjanst(
        rot=tmp_path,
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        projektrot=proj_rot,
    )
    try:
        lista = tjanst.lista_fragor()["fragor"]
        refs = {f["ref"] for f in lista}
        for slug_namn in ("haga", "guldheden", "lindholmen"):
            assert f"{slug_namn}-skyfall" in refs
            assert f"{slug_namn}-dagsljus" in refs
        assert "skyfall" not in refs
        assert "skyfall-2" not in refs
        assert "skyfall-3" not in refs
        assert "dagsljus-2" not in refs
        assert "dagsljus-3" not in refs

        # Projektkalla och lista_projekt_grundfragor exponerar samma projektbundna refs.
        katalog = lista_projekt_grundfragor(proj_rot)
        assert {k["ref"] for k in katalog} == refs
        kalla = bygg_geografikalla("haga", projekt_res[0].mapp, geomapp=geo_rot, fragor=tjanst)
        assert kalla.mallar["vatten"].ref == "haga-skyfall"
        assert kalla.mallar["dagsljus"].ref == "haga-dagsljus"

        # Planering via projektbunden ref fungerar direkt.
        plan = tjanst.planera_fraga("haga-skyfall")
        assert plan["fraga_id"] == "haga-skyfall"

        # Projektbundna filnamn (`projektbunden_filnamn=True`) fungerar sömlöst och lämnar inga dubbletter.
        manifest, _ = las_manifest(geo_rot, ref_v1, verifiera=False)
        skriv_fragor(projekt_res[0].mapp, kommun, geo_rot, manifest, projektbunden_filnamn=True)
        assert (projekt_res[0].mapp / "fragor" / "haga-skyfall.toml").is_file()
        assert not (projekt_res[0].mapp / "fragor" / "skyfall.toml").exists()
        kalla2 = bygg_geografikalla("haga", projekt_res[0].mapp, geomapp=geo_rot, fragor=tjanst)
        assert kalla2.mallar["vatten"].ref == "haga-skyfall"

        # Fallback-ref utan match i _fragefiler() ger aldrig dubbelprefix (`haga-haga-skyfall`).
        tom_tjanst = FragaTjanst(
            rot=tmp_path,
            fragemappar=[],
            cachemapp=tmp_path / "cache_tom",
            korningsmapp=tmp_path / "korningar_tom",
            projektrot=None,
        )
        try:
            kalla_fallback = bygg_geografikalla(
                "haga", projekt_res[0].mapp, geomapp=geo_rot, fragor=tom_tjanst
            )
            assert kalla_fallback.mallar["vatten"].ref == "haga-skyfall"
            assert kalla_fallback.mallar["dagsljus"].ref == "haga-dagsljus"
        finally:
            tom_tjanst.stang()

        kor = kor_projekt(projekt_res[0].mapp, rot=tmp_path, skriv=lambda _: None, tjanst=tjanst)
        assert kor["skyfall"]["status"] == "klar"
        assert kor["dagsljus"]["status"] == "klar"
    finally:
        tjanst.stang()


def test_k1_v1_byggnad_markslag_9_raknas_och_maskas_i_skyfall_diff(tmp_path: Path) -> None:
    """K1 v1 med `MARKSLAG_BYGGNAD = 9` räknar byggnader korrekt och maskar bort dem i skyfall."""
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    kommun = _kommun_konfig()

    def _skapa_v1_geo(version: str, med_hus2: bool) -> str:
        n = 40
        dx = 1.0
        y_max = N0 + n * dx
        xs = E0 + (np.arange(n, dtype=np.float32) + 0.5) * dx
        ys = y_max - (np.arange(n, dtype=np.float32) + 0.5) * dx
        xx, yy = np.meshgrid(xs, ys)
        dist = np.hypot(xx - (E0 + 20.0), yy - (N0 + 20.0))
        mark = (12.0 + 0.02 * dist).astype(np.float32)
        mark[dist <= 5.0] -= np.float32(0.4)
        ms = np.full((n, n), 1, dtype=np.uint8)
        ms[8:12, 8:12] = np.uint8(MARKSLAG_BYGGNAD)
        if med_hus2:
            ms[26:30, 26:30] = np.uint8(MARKSLAG_BYGGNAD)
        osak = np.full((n, n), 0.02, dtype=np.float32)
        tmp_k1 = geo_rot / f"_tmp_v1_{version}"
        rid = f"mm_{int(E0)}_{int(N0)}"
        rm = tmp_k1 / rid
        rm.mkdir(parents=True, exist_ok=True)
        kw = {"x_min": E0, "y_max": y_max, "pixelstorlek": dx}
        skriv_geotiff(rm / "mark.tif", mark, **kw)
        skriv_geotiff(rm / "osakerhet.tif", osak, **kw)
        skriv_geotiff(rm / "markslag.tif", ms, **kw)
        (rm / "recept.json").write_text(
            json.dumps({"ruta_id": rid, "overlapp_m": 0.0}) + "\n", encoding="utf-8"
        )
        lager_k1 = lagra(geo_rot, tmp_k1)
        manifest: dict[str, Any] = {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "goteborg-test",
            "version": version,
            "kommun": "goteborg",
            "oppen_for_mcp": True,
            "karna_3011": [E0 + 4.0, N0 + 4.0, E0 + 36.0, N0 + 36.0],
            "gransen_3011": [E0, N0, E0 + 40.0, N0 + 40.0],
            "buffert": {"vald_m": 4.0, "tillrinning_nar_kanten": False},
            "kallor": {
                "hojd": {"kalla": "lantmateriet", "licens": "CC0-1.0"},
                "byggnader": {"kalla": "osm", "licens": "ODbL-1.0", "stangd": False},
            },
            "forberakningar": {"tillrinning": {"nar_kanten": False}},
            "lager": {"k1_rutnat": {"sha256": lager_k1.sha256, "filer": len(lager_k1.filer)}},
        }
        skriv_manifest(geo_rot, manifest)
        return f"goteborg-test@{version}"

    ref1 = _skapa_v1_geo("v1", med_hus2=False)
    ref2 = _skapa_v1_geo("v2", med_hus2=True)
    avgr = (E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0)
    res = skapa_projekt(
        kommun,
        ref=ref1,
        avgransning=avgr,
        namn="V1 Byggnadstest",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=konfig_fil,
        skriv=lambda _: None,
    )
    diff = torrkor_projektflytt(res.mapp, geo_rot, ref2, regn_mm=60.0)
    assert diff.byggnader.fore == 1
    assert diff.byggnader.efter == 2
    assert diff.byggnader.delta == 1
    assert diff.skyfall.beraknad is True


def test_flytt_oppen_till_stangd_eller_kallos_geografi_stanger_oppenhet_k38(
    tmp_path: Path,
) -> None:
    """K38 fail-closed: flytt från öppen geografi till stängd geografi eller manifest utan
    `kallor` måste skriva över `oppenhet.toml` till `oppen = false`."""
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    kommun = _kommun_konfig()

    hus1 = _hus("b-1", E0 + 10.0, N0 + 10.0)
    ref_oppen, _ = _skapa_geografi_version(geo_rot, version="v1", byggnader=(hus1,))
    # Skapa v2 utan `kallor` och med oppen_for_mcp=False (stängd / saknad källmetadata).
    m_v1, _ = las_manifest(geo_rot, ref_oppen, verifiera=False)
    m_stangd_utan_kallor = json.loads(json.dumps(m_v1))
    m_stangd_utan_kallor["version"] = "v2"
    m_stangd_utan_kallor["oppen_for_mcp"] = False
    m_stangd_utan_kallor.pop("kallor", None)
    skriv_manifest(geo_rot, m_stangd_utan_kallor)

    # Skapa v3 med lokal_fil-baskarta (alltid stängd även om oppen_for_mcp=True).
    m_lokal = json.loads(json.dumps(m_v1))
    m_lokal["version"] = "v3"
    m_lokal["oppen_for_mcp"] = True
    m_lokal["kallor"]["byggnader"] = {"kalla": "lokal_fil", "licens": "intern", "stangd": False}
    skriv_manifest(geo_rot, m_lokal)

    avgr = (E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0)
    res = skapa_projekt(
        kommun,
        ref=ref_oppen,
        avgransning=avgr,
        namn="K38 Flytt",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=konfig_fil,
        skriv=lambda _: None,
    )
    # Före flytt: öppet projekt.
    assert projekt_oppenhet(res.mapp)[0] is True

    # 1. Flytt till stängd geografi utan `kallor` -> oppenhet.toml blir stängd!
    flytta_projekt(res.mapp, geo_rot, "goteborg-test@v2", kommun=kommun, inkluder_skyfall=False)
    assert projekt_oppenhet(res.mapp)[0] is False

    # 2. Flytta tillbaka till öppen v1 -> öppet igen; sedan till lokal_fil v3 -> stängt!
    flytta_projekt(res.mapp, geo_rot, "goteborg-test@v1", kommun=kommun, inkluder_skyfall=False)
    assert projekt_oppenhet(res.mapp)[0] is True
    flytta_projekt(res.mapp, geo_rot, "goteborg-test@v3", kommun=kommun, inkluder_skyfall=False)
    assert projekt_oppenhet(res.mapp)[0] is False
