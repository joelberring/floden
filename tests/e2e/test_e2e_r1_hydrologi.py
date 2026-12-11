"""Kravdrivna E2E-tester för M-E2E-1: R1 CX23-resursbudget & Spår 1 hydrologi (F1–F4).

Täcker ekvivalensklasser (Tier 1) samt gränsvärden, hörnfall och felhantering (Tier 2)
utan nätverksanrop, utan mockad kärnfysik och med samtliga geometrier i SWEREF 99 18 00
(`EPSG:3011`) och höjder i RH 2000.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import LineString, Polygon

from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import LokalLagring
from markmodell.brytlinjer import Brytlinje
from markmodell.hinder_oppningar import (
    BYGGNAD,
    HARDGJORT,
    VATTEN,
    HinderOppningFel,
    Oppning,
    brann_in_oppningar,
)
from markmodell.rutnat import Ruta
from tests.e2e._stod import (
    REPO_ROT,
    kontrollera_a18_och_sparrar,
    mat_resursbudget_subproc,
    skriv_syntetisk_k1_v2_ruta,
)
from testsvit.k1_io import GeoTransformInfo, OppningPost, skriv_geotiff
from webb import subproc_kor
from webb.api import FlodenApiApp
from webb.asgi import STANDARD_MAX_KROPP_BYTES, FlodenAsgiApp
from webb.fel import FlodenWebbFel

_ORIG_E = -210000.0
_ORIG_N = 6413500.0


# ---------------------------------------------------------------------------
# Delade byggare för F1–F4 (syntetiska K1 v2-projekt, ASGI-anrop och baskarta)
# ---------------------------------------------------------------------------


def _skapa_minimal_k1_projekt(
    basmapp: Path,
    projekt_id: str,
    *,
    storlek: int = 32,
    upplosning_m: float = 1.0,
    mark_z: np.ndarray[Any, Any] | None = None,
    markslag: np.ndarray[Any, Any] | None = None,
    recipient_mask: np.ndarray[Any, Any] | None = None,
    byggnader: Sequence[Any] = (),
    oppningar: Sequence[Any] = (),
    regn_mm: float = 40.0,
    skyfall_metod: str = "statisk",
) -> tuple[Path, Path, Path, float, float]:
    """Skapar ett komplett syntetiskt K1 v2-geografiprojekt under `basmapp`."""
    ruta = Ruta(
        e_min_m=_ORIG_E,
        n_min_m=_ORIG_N,
        storlek_m=float(storlek) * float(upplosning_m),
        overlapp_m=0.0,
        upplosning_m=float(upplosning_m),
    )
    geo_rot = basmapp / "geo"
    proj_rot = basmapp / "projekt"
    k1_tmp = basmapp / "k1_kalla"
    skriv_syntetisk_k1_v2_ruta(
        k1_tmp / ruta.namn,
        storlek=storlek,
        upplosning_m=upplosning_m,
        origo_x=_ORIG_E,
        origo_y=_ORIG_N,
        mark_z=mark_z,
        markslag=markslag,
        recipient_mask=recipient_mask,
        byggnader=byggnader,
        oppningar=oppningar,
    )

    from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
    from webb.projektkalla import KONTRAKT_PROJEKT

    k1_lager = lagra(geo_rot, k1_tmp)
    k1_lagrad = lager_mapp(geo_rot, k1_lager.sha256)
    x0, y0, x1, y1 = ruta.yttre_bbox
    _, manifest_sha = skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": f"geo-{projekt_id}",
            "version": "v1",
            "kommun": "goteborg",
            "karna_3011": [x0, y0, x1, y1],
            "gransen_3011": [x0, y0, x1, y1],
            "lager": {"k1_rutnat": {"sha256": k1_lager.sha256}},
            "kallor": {"hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk E2E"}},
            "oppen_for_mcp": True,
        },
    )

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
                "namn": projekt_id,
                "kommun": "goteborg",
                "geografi": f"geo-{projekt_id}@v1",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": [x0 + 1.0, y0 + 1.0, x1 - 1.0, y1 - 1.0],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (pmapp / "lage-idag.json").write_text(
        json.dumps({"lage": "idag", "analyser": ["vatten.skyfall"]}),
        encoding="utf-8",
    )
    losare_id = "vatten.2d" if skyfall_metod == "2d" else "vatten.statisk_fyllning"
    params = (
        f"parametrar = {{ regn_tid_s = [0.0, 300.0], regn_mm_h = [{regn_mm}, {regn_mm}] }}\n"
        if skyfall_metod == "2d"
        else f"parametrar = {{ regn_mm = {regn_mm} }}\n"
    )
    (fdir / "skyfall.toml").write_text(
        'kontrakt = "K20/v1"\n'
        f'fraga_id = "{projekt_id}-skyfall"\n'
        'beskrivning = "Syntetiskt skyfall"\n\n'
        f'[scenarier.bas]\nbas = "{(k1_lagrad / ruta.namn).as_posix()}"\n\n'
        f'[[analyser]]\nid = "skyfall"\nlosare = "{losare_id}"\n' + params,
        encoding="utf-8",
    )
    return geo_rot, proj_rot, k1_lagrad, x0, y0


async def _anropa_asgi(
    asgi_app: FlodenAsgiApp,
    metod: str,
    path: str,
    *,
    kropp: bytes = b"",
    headers: Sequence[tuple[bytes, bytes]] = (),
    chunked_delar: Sequence[bytes] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": metod,
        "path": path,
        "query_string": b"",
        "headers": list(headers),
    }
    if chunked_delar is not None:
        delar_iter = iter(chunked_delar)
        klar = False

        async def receive() -> dict[str, Any]:
            nonlocal klar
            if klar:
                return {"type": "http.request", "body": b"", "more_body": False}
            nasta = next(delar_iter, None)
            if nasta is None:
                klar = True
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.request", "body": nasta, "more_body": True}
    else:
        skickad = False

        async def receive() -> dict[str, Any]:
            nonlocal skickad
            if not skickad:
                skickad = True
                return {"type": "http.request", "body": kropp, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

    skickade: list[dict[str, Any]] = []

    async def send(meddelande: Mapping[str, Any]) -> None:
        skickade.append(dict(meddelande))

    await asgi_app(scope, receive, send)
    start = next(m for m in skickade if m["type"] == "http.response.start")
    ut_kropp = b"".join(m.get("body", b"") for m in skickade if m["type"] == "http.response.body")
    ut_headers = {
        k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start.get("headers", ())
    }
    return int(start["status"]), ut_headers, ut_kropp


def _validera_webb_dist_budget(
    dist_mapp: Path,
    *,
    max_index_js_bytes: int = 2_500_000,
    max_vy3d_js_bytes: int = 1_000_000,
    max_css_bytes: int = 400_000,
    max_totalt_assets_bytes: int = 4_000_000,
) -> dict[str, Any]:
    """Validerar att byggd `webb/dist` har delade chunks inom CX23-budgeten."""
    if not dist_mapp.is_dir():
        raise AssertionError(f"Saknar webb/dist-katalog: {dist_mapp}")
    assets = dist_mapp / "assets"
    if not assets.is_dir():
        raise AssertionError(f"Saknar webb/dist/assets: {assets}")
    index_html = dist_mapp / "index.html"
    if not index_html.is_file():
        raise AssertionError(f"Saknar webb/dist/index.html: {index_html}")

    js_filer = {p.name: p.stat().st_size for p in assets.glob("*.js")}
    css_filer = {p.name: p.stat().st_size for p in assets.glob("*.css")}
    index_js = [n for n in js_filer if n.startswith("index-") and n.endswith(".js")]
    vy3d_js = [n for n in js_filer if n.startswith("vy3d-") and n.endswith(".js")]
    index_css = [n for n in css_filer if n.startswith("index-") and n.endswith(".css")]

    if not index_js:
        raise AssertionError("Saknar huvud-chunk index-*.js i webb/dist/assets.")
    if not vy3d_js:
        raise AssertionError("Saknar lazy-chunk vy3d-*.js i webb/dist/assets.")
    if not index_css:
        raise AssertionError("Saknar index-*.css i webb/dist/assets.")

    for namn in index_js:
        if js_filer[namn] > max_index_js_bytes:
            raise AssertionError(
                f"{namn} ({js_filer[namn]} B) överskrider budget {max_index_js_bytes} B."
            )
    for namn in vy3d_js:
        if js_filer[namn] > max_vy3d_js_bytes:
            raise AssertionError(
                f"{namn} ({js_filer[namn]} B) överskrider budget {max_vy3d_js_bytes} B."
            )
    for namn in index_css:
        if css_filer[namn] > max_css_bytes:
            raise AssertionError(
                f"{namn} ({css_filer[namn]} B) överskrider budget {max_css_bytes} B."
            )

    totalt = sum(p.stat().st_size for p in assets.iterdir() if p.is_file())
    if totalt > max_totalt_assets_bytes:
        raise AssertionError(
            f"Total asset-storlek ({totalt} B) överskrider budget {max_totalt_assets_bytes} B."
        )

    return {
        "index_js": {n: js_filer[n] for n in index_js},
        "vy3d_js": {n: js_filer[n] for n in vy3d_js},
        "index_css": {n: css_filer[n] for n in index_css},
        "totalt_assets_bytes": totalt,
    }


def _skriv_syntetisk_baskarta_zip(
    zip_fil: Path,
    *,
    hydro_poster: Sequence[tuple[Any, str]],
    bro_poster: Sequence[tuple[Any, str, str]],
    epsg: int = 3011,
) -> Path:
    """Skriver en minimal baskarta-ZIP (`.gpkg` inuti ZIP) kompatibel med `las_broar`."""
    gpkg_fil = zip_fil.with_suffix(".gpkg")
    gpkg_fil.parent.mkdir(parents=True, exist_ok=True)
    if gpkg_fil.exists():
        gpkg_fil.unlink()
    gdf_h = gpd.GeoDataFrame(
        {"typ": [t for _, t in hydro_poster]},
        geometry=[g for g, _ in hydro_poster],
        crs=f"EPSG:{epsg}",
    )
    gdf_h.to_file(gpkg_fil, driver="GPKG", layer="hydrografi_l")
    gdf_b = gpd.GeoDataFrame(
        {
            "typ": [t for _, t, _ in bro_poster],
            "idnr": [kid for _, _, kid in bro_poster],
        },
        geometry=[g for g, _, _ in bro_poster],
        crs=f"EPSG:{epsg}",
    )
    gdf_b.to_file(gpkg_fil, driver="GPKG", layer="kommunikation")
    with zipfile.ZipFile(zip_fil, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(gpkg_fil, arcname=gpkg_fil.name)
    return zip_fil


def _skriv_stadsbatch_omrade_fil(mapp: Path, bbox_3011: tuple[float, float, float, float]) -> Path:
    e0, n0, e1, n1 = bbox_3011
    fil = mapp / "omrade.gpkg"
    fil.parent.mkdir(parents=True, exist_ok=True)
    if fil.exists():
        fil.unlink()
    poly = Polygon([(e0, n0), (e1, n0), (e1, n1), (e0, n1), (e0, n0)])
    gpd.GeoDataFrame({"namn": ["e2e"]}, geometry=[poly], crs="EPSG:3011").to_file(
        fil, driver="GPKG", layer="omrade"
    )
    return fil


# ===========================================================================
# F1: R1 CX23 Performance & Resource Budget (baseline)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t1_subproc_rss_och_tid_kor_2d_lokal_troghet(tmp_path: Path) -> None:
    """F1 T1: Färsk barnprocess för `kor_2d_lokal_troghet` håller RSS < 2 200 MB och rimlig tid."""
    kod = f"""
import numpy as np
from markmodell.hinder_oppningar import BYGGNAD, HARDGJORT
from testsvit.k1_io import GeoTransformInfo
from tvad.lokal_troghet import kor_2d_lokal_troghet

hojd, bredd = 100, 100
mark_z = np.tile(np.linspace(5.0, 2.0, bredd, dtype=np.float32), (hojd, 1))
markslag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
markslag[40:55, 40:55] = BYGGNAD
mark_z[40:55, 40:55] = np.float32(15.0)
geo = GeoTransformInfo(bredd, hojd, {_ORIG_E}, {_ORIG_N + 100.0}, 1.0, 1.0, 3011, "float32")
res = kor_2d_lokal_troghet(
    mark_z, markslag, geo, [0.0, 300.0], [30.0, 30.0], anvand_rust=False
)
assert res.volymfel_rel < 1e-10, res.volymfel_rel
assert float(np.nanmax(res.max_djup_m)) > 0.0
"""
    utfall = mat_resursbudget_subproc(kod, cwd=tmp_path)
    assert utfall["returncode"] == 0, utfall["stderr"]
    assert utfall["rss_topp_mb"] is not None and utfall["rss_topp_mb"] < 2200.0
    assert utfall["tid_barn_s"] is not None and utfall["tid_barn_s"] < 30.0


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t1_subproc_rss_och_tid_bygg_sankgraf(tmp_path: Path) -> None:
    """F1 T1: Färsk barnprocess för `bygg_sankgraf` + `statisk_fyllning` håller RSS < 2 200 MB."""
    kod = f"""
import numpy as np
from markmodell.hinder_oppningar import BYGGNAD, HARDGJORT
from sankgraf.fyllning import statisk_fyllning
from sankgraf.hierarki import bygg_sankgraf
from testsvit.k1_io import GeoTransformInfo

hojd, bredd = 120, 120
z = np.full((hojd, bredd), 10.0, dtype=np.float32)
z[20:50, 20:50] = np.float32(8.5)
z[70:95, 70:95] = np.float32(9.0)
osak = np.full((hojd, bredd), 0.02, dtype=np.float32)
slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
slag[55:65, 55:65] = BYGGNAD
z[55:65, 55:65] = np.float32(18.0)
geo = GeoTransformInfo(bredd, hojd, {_ORIG_E}, {_ORIG_N + 120.0}, 1.0, 1.0, 3011, "float32")
graf = bygg_sankgraf(z, osak, slag, geo, anvand_rust=False)
res = statisk_fyllning(graf, 0.05)
assert res.volymfel_rel < 1e-12, res.volymfel_rel
"""
    utfall = mat_resursbudget_subproc(kod, cwd=tmp_path)
    assert utfall["returncode"] == 0, utfall["stderr"]
    assert utfall["rss_topp_mb"] is not None and utfall["rss_topp_mb"] < 2200.0
    assert utfall["tid_barn_s"] is not None and utfall["tid_barn_s"] < 30.0


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t1_subproc_rss_och_tid_kor_varmestress_analys(tmp_path: Path) -> None:
    """F1 T1: Barnprocess för `kor_varmestress_analys` håller RSS < 2 200 MB och tid < 30 s."""
    geo_rot, proj_rot, _, _, _ = _skapa_minimal_k1_projekt(
        tmp_path / "utci_bud", "p-utci", storlek=32
    )
    kod = f"""
from pathlib import Path
from webb.api import FlodenApiApp
from webb.gyf_utci import kor_varmestress_analys

bas = Path({str(tmp_path / 'utci_bud')!r})
app = FlodenApiApp(
    testsvit_rot=Path({str(REPO_ROT / 'testsvit')!r}),
    konfig_fil=Path({str(REPO_ROT / 'config.toml')!r}),
    fragemappar=[],
    cachemapp=bas / "cache",
    korningsmapp=bas / "korningar",
    kartverktygsmapp=bas / "kv",
    geomapp=Path({str(geo_rot)!r}),
    projektmapp=Path({str(proj_rot)!r}),
    datamappar=[bas],
)
try:
    svar = kor_varmestress_analys(app.kartverktyg, app.projekt, {{"omrade_id": "p-utci"}})
    assert svar["format"] == "floden-varmestress-webb/v1"
    assert isinstance(svar["utci_medel_c"], float)
finally:
    app.stang()
"""
    utfall = mat_resursbudget_subproc(kod, cwd=tmp_path)
    assert utfall["returncode"] == 0, utfall["stderr"]
    assert utfall["rss_topp_mb"] is not None and utfall["rss_topp_mb"] < 2200.0
    assert utfall["tid_barn_s"] is not None and utfall["tid_barn_s"] < 30.0


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t1_asgi_halsa_och_samtidighetsgrans_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1 T1: `FlodenAsgiApp` svarar 200 på `/api/halsa` och respekterar max 2 samtidiga jobb."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    monkeypatch.setenv("FLODEN_EXEKUTOR", "process")
    api_app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    asgi_app = FlodenAsgiApp(api_app, ko_timeout_s=0.5)
    assert asgi_app.max_samtidiga_berakningar == 2

    async def _kor() -> None:
        h_st, _, h_body = await _anropa_asgi(asgi_app, "GET", "/api/halsa")
        assert h_st == 200
        h_json = json.loads(h_body.decode("utf-8"))
        assert h_json["status"] == "ok"
        assert h_json["exekutor"] == "process"
        assert float(h_json["minne_rss_mb"]) > 0.0
        assert float(h_json["disk_ledig_gb"]) >= 0.0

        s1, s2 = await asyncio.gather(
            _anropa_asgi(asgi_app, "POST", "/api/kor", kropp=b"{}"),
            _anropa_asgi(asgi_app, "POST", "/api/analys/sankor", kropp=b"{}"),
        )
        assert s1[0] != 503 and s2[0] != 503

    try:
        asyncio.run(_kor())
    finally:
        api_app.stang()


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t1_webb_dist_assets_chunk_budget() -> None:
    """F1 T1: Byggd `webb/dist/assets/` håller `index-*.js` / `vy3d-*.js`-uppdelning inom budget."""
    rapport = _validera_webb_dist_budget(REPO_ROT / "webb" / "dist")
    assert rapport["index_js"]
    assert rapport["vy3d_js"]
    assert rapport["index_css"]
    assert rapport["totalt_assets_bytes"] > 0


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t1_subproc_kor_tradpinning_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """F1 T1: `subproc_kor` tvingar BLAS/OpenMP/VECLIB till exakt 1 tråd i barnprocessen."""
    for nyckel in subproc_kor.BARN_TRAD_ENV:
        monkeypatch.setenv(nyckel, "8")

    barnmiljo = subproc_kor.bygg_barnmiljo()
    for nyckel, forv in subproc_kor.BARN_TRAD_ENV.items():
        assert barnmiljo[nyckel] == forv

    ut_fil = tmp_path / "env_barn.json"
    kod = (
        "import json, os; "
        f"keys = {list(subproc_kor.BARN_TRAD_ENV)!r}; "
        f"open({str(ut_fil)!r}, 'w').write(json.dumps({{k: os.environ.get(k) for k in keys}}))"
    )
    res = subproc_kor.overvaka_barnprocess([sys.executable, "-c", kod], max_tid_s=10.0)
    assert res.returkod == 0
    observerat = json.loads(ut_fil.read_text(encoding="utf-8"))
    assert observerat == {
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
    }


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t1_a18_radgrans_och_sparrar_intakta() -> None:
    """F1 T1: A18 (< 2 000 rader) och låsta buller-/metodspärrar är helt intakta."""
    status = kontrollera_a18_och_sparrar(REPO_ROT)
    assert status["a18_ok"] is True, (status["overtramp_api"], status["overtramp_ts"])
    assert status["sparrar_ok"] is True
    assert status["nord2000_konform"] is False
    assert status["rapport_sparrad"] is False
    assert status["alla_metoder_skiss"] is True
    assert len(status["metodstatusar"]) == 18


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t2_asgi_503_retry_after_vid_tredje_samtidiga_tung_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1 T2: 3:e samtidiga tunga POST när 2 körs avvisas med HTTP 503 + `Retry-After`."""
    monkeypatch.setenv("FLODEN_MAX_SAMTIDIGA_BERAKNINGAR", "2")
    api_app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    orig = api_app.hantera_http
    lock = threading.Lock()
    inne = 0
    tva_inne = threading.Event()
    slapp = threading.Event()

    def _sparr(
        metod: str, sokvag: str, rubriker: Mapping[str, str], las_kropp: Callable[[], bytes]
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        nonlocal inne
        if metod == "POST" and not slapp.is_set():
            with lock:
                inne += 1
                if inne >= 2:
                    tva_inne.set()
            try:
                slapp.wait(timeout=10.0)
            finally:
                with lock:
                    inne -= 1
        return orig(metod, sokvag, rubriker, las_kropp)

    monkeypatch.setattr(api_app, "hantera_http", _sparr)
    asgi_app = FlodenAsgiApp(api_app, ko_timeout_s=0.05)

    async def _kor() -> None:
        t1 = asyncio.create_task(_anropa_asgi(asgi_app, "POST", "/api/kor", kropp=b"{}"))
        t2 = asyncio.create_task(_anropa_asgi(asgi_app, "POST", "/api/analys/sankor", kropp=b"{}"))
        try:
            deadline = time.monotonic() + 5.0
            while not tva_inne.is_set():
                assert time.monotonic() < deadline
                await asyncio.sleep(0.01)

            st_h, _, _ = await _anropa_asgi(asgi_app, "GET", "/api/halsa")
            assert st_h == 200

            st3, hdr3, body3 = await _anropa_asgi(
                asgi_app, "POST", "/api/analys/intervall", kropp=b"{}"
            )
            assert st3 == 503, (st3, body3)
            assert int(hdr3["retry-after"]) > 0
            assert json.loads(body3.decode("utf-8"))["status_kod"] == 503
        finally:
            slapp.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert r1[0] != 503 and r2[0] != 503

    try:
        asyncio.run(_kor())
    finally:
        api_app.stang()


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t2_asgi_413_vid_kropp_over_25_mb(tmp_path: Path) -> None:
    """F1 T2: HTTP-kropp > 25 MB (både via `Content-Length` och strömmad chunk) ger HTTP 413."""
    api_app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    asgi_default = FlodenAsgiApp(api_app)
    asgi_liten = FlodenAsgiApp(api_app, max_kropp_bytes=128)

    async def _kor() -> None:
        for_stor = str(STANDARD_MAX_KROPP_BYTES + 1).encode("ascii")
        st1, _, b1 = await _anropa_asgi(
            asgi_default,
            "POST",
            "/api/kor",
            kropp=b"{}",
            headers=[(b"content-length", for_stor)],
        )
        assert st1 == 413
        assert json.loads(b1.decode("utf-8"))["status_kod"] == 413

        st2, _, b2 = await _anropa_asgi(
            asgi_liten,
            "POST",
            "/api/kor",
            chunked_delar=[b"a" * 80, b"b" * 80],
        )
        assert st2 == 413
        assert json.loads(b2.decode("utf-8"))["status_kod"] == 413

    try:
        asyncio.run(_kor())
    finally:
        api_app.stang()


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t2_celltak_avvisning_4_miljoner_och_nedsampling_360k(tmp_path: Path) -> None:
    """F1 T2: > 4 000 000 celler avvisas fail-fast; > 360 000 nedsamplas deterministiskt."""
    from webb.gyf_utci import (
        MAX_VARMESTRESS_CELLER,
        kor_gyf_analys,
        kor_varmestress_analys,
    )

    # 1) 2001x2001 = 4 004 001 celler (> 4 000 000) med komprimerad K1 v2 -> fail-fast i O(1) RAM
    stor_mapp = tmp_path / "stor_4m"
    geo_rot, proj_rot, _, _, _ = _skapa_minimal_k1_projekt(
        stor_mapp,
        "p-4m",
        storlek=2001,
        upplosning_m=1.0,
        mark_z=np.full((2001, 2001), 5.0, dtype=np.float32),
        markslag=np.full((2001, 2001), HARDGJORT, dtype=np.uint8),
    )
    app_4m = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[],
        cachemapp=stor_mapp / "cache",
        korningsmapp=stor_mapp / "kor",
        kartverktygsmapp=stor_mapp / "kv",
        geomapp=geo_rot,
        projektmapp=proj_rot,
        datamappar=[stor_mapp],
    )
    try:
        with pytest.raises(FlodenWebbFel) as exc_gyf:
            kor_gyf_analys(app_4m.kartverktyg, app_4m.projekt, {"omrade_id": "p-4m"})
        assert exc_gyf.value.status_kod == 400
        assert "4000000" in str(exc_gyf.value)

        with pytest.raises(FlodenWebbFel) as exc_utci:
            kor_varmestress_analys(app_4m.kartverktyg, app_4m.projekt, {"omrade_id": "p-4m"})
        assert exc_utci.value.status_kod == 400
        assert "4000000" in str(exc_utci.value)
    finally:
        app_4m.stang()

    # 2) > 360 000 celler i projektfönstret (604x604 med 1 m marginal -> 602x602 = 362 404)
    assert MAX_VARMESTRESS_CELLER == 360_000
    geo_n, proj_n, _, _, _ = _skapa_minimal_k1_projekt(
        tmp_path / "nedsamp", "p-360k", storlek=604, upplosning_m=1.0
    )
    app_n = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "nedsamp" / "cache",
        korningsmapp=tmp_path / "nedsamp" / "kor",
        kartverktygsmapp=tmp_path / "nedsamp" / "kv",
        geomapp=geo_n,
        projektmapp=proj_n,
        datamappar=[tmp_path / "nedsamp"],
    )
    try:
        svar = kor_varmestress_analys(app_n.kartverktyg, app_n.projekt, {"omrade_id": "p-360k"})
        assert svar["geometri"]["cellstorlek_m"] == pytest.approx(2.0)
        assert any("nedsamplades" in str(v).lower() for v in svar["varningar"])
    finally:
        app_n.stang()


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t2_subproc_kor_ogiltig_timeout_och_trasig_spec(tmp_path: Path) -> None:
    """F1 T2: Noll/negativ timeout eller trasig `subproc_kor`-spec avvisas tydligt."""
    with pytest.raises(ValueError):
        subproc_kor.overvaka_barnprocess([sys.executable, "-c", "pass"], max_tid_s=0.0)
    with pytest.raises(ValueError):
        subproc_kor.overvaka_barnprocess([sys.executable, "-c", "pass"], max_tid_s=-5.0)
    with pytest.raises(ValueError):
        subproc_kor.overvaka_barnprocess([sys.executable, "-c", "pass"], max_ram_mb=0.0)
    assert subproc_kor.inre_tidsgrans_s(0.0) is None

    trasig = tmp_path / "trasig_spec.json"
    trasig.write_text("{ogiltig json", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "webb.subproc_kor", "--spec-fil", str(trasig)],
        cwd=str(REPO_ROT),
        env=subproc_kor.bygg_barnmiljo(),
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert proc.returncode != 0


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.target_milestone("baseline")
def test_f1_t2_webb_dist_saknad_och_oversized_chunk_grans(tmp_path: Path) -> None:
    """F1 T2: Budgetkontrollen fångar saknade/överstora chunks och `index.html`-länkar finns."""
    saknad_dist = tmp_path / "saknad_dist"
    with pytest.raises(AssertionError, match="webb/dist"):
        _validera_webb_dist_budget(saknad_dist)

    falsk_dist = tmp_path / "falsk_dist"
    (falsk_dist / "assets").mkdir(parents=True)
    (falsk_dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (falsk_dist / "assets" / "index-abc.js").write_bytes(b"x" * 100)
    (falsk_dist / "assets" / "vy3d-abc.js").write_bytes(b"y" * 200)
    (falsk_dist / "assets" / "index-abc.css").write_bytes(b"z" * 50)
    with pytest.raises(AssertionError, match="överskrider budget"):
        _validera_webb_dist_budget(falsk_dist, max_index_js_bytes=50)

    riktig_dist = REPO_ROT / "webb" / "dist"
    html = (riktig_dist / "index.html").read_text(encoding="utf-8")
    lankade = re.findall(r"assets/[A-Za-z0-9_.\-]+\.(?:js|css)", html)
    assert lankade, "index.html måste länka till byggda JS/CSS-tillgångar"
    for rel in lankade:
        assert (riktig_dist / rel).is_file(), f"Bruten tillgångslänk i index.html: {rel}"


# ===========================================================================
# F2: Spår 1 Deterministic Open Recipients (M1)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t1_randanslutet_vatten_blir_oppen_recipient_och_hav_nod() -> None:
    """F2 T1: Vatten (`markslag=8`) som når ytterranden blir öppen recipient & `HAV_NOD_ID`."""
    from kommuner.vattenytor import vattenytor_for_rutor_med_diagnos
    from sankgraf.avrinningsnat import fyll_och_riktning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.typer import HAV_NOD_ID

    ruta = Ruta(_ORIG_E, _ORIG_N, 32.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((32, 32), 3.0, dtype=np.float32)
    z[12:20, 16:32] = np.float32(-2.0)  # kanal som når östra ytterranden
    strand = [
        np.array(
            [
                [_ORIG_E + 16.0, _ORIG_N + 12.0, 0.0],
                [_ORIG_E + 32.0, _ORIG_N + 12.0, 0.0],
                [_ORIG_E + 32.0, _ORIG_N + 20.0, 0.0],
                [_ORIG_E + 16.0, _ORIG_N + 20.0, 0.0],
                [_ORIG_E + 16.0, _ORIG_N + 12.0, 0.0],
            ],
            dtype=np.float64,
        )
    ]
    rec_ut: list[np.ndarray[Any, Any]] = []
    vat_res, diagnos = vattenytor_for_rutor_med_diagnos(
        [(ruta, z)], strand, marginal_m=0.2, max_avstand_m=2.0, recipient_ut=rec_ut
    )
    vmask, vniva = vat_res[0]
    assert np.any(vmask)
    assert len(diagnos) == 1 and diagnos[0].ar_recipient is True
    assert np.array_equal(rec_ut[0], vmask)

    mark_z = np.where(vmask, vniva, z)
    slag = np.where(vmask, np.uint8(VATTEN), np.uint8(HARDGJORT))
    geo = GeoTransformInfo(32, 32, _ORIG_E, _ORIG_N + 32.0, 1.0, 1.0, 3011, "float32")
    flow_to, _ = fyll_och_riktning(
        mark_z.astype(np.float64), np.ones((32, 32), dtype=bool), recipient_mask=rec_ut[0]
    )
    assert np.all(flow_to[rec_ut[0].ravel()] == HAV_NOD_ID)

    graf = bygg_sankgraf(
        mark_z, np.full((32, 32), 0.02, dtype=np.float32), slag, geo, recipient_mask=rec_ut[0]
    )
    assert np.all(graf.cell_till_nod[rec_ut[0]] == HAV_NOD_ID)


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t1_stor_inlandssjo_minst_2500_m2_blir_oppen_recipient() -> None:
    """F2 T1: Innesluten sjö `>= 2 500 m²` (50×50 m) utan randkontakt klassas som recipient."""
    from kommuner.vattenytor import (
        STANDARD_RECIPIENT_MIN_YTA_M2,
        vattenytor_for_rutor_med_diagnos,
    )

    assert pytest.approx(2500.0) == STANDARD_RECIPIENT_MIN_YTA_M2
    ruta = Ruta(_ORIG_E, _ORIG_N, 70.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((70, 70), 5.0, dtype=np.float32)
    z[10:60, 10:60] = np.float32(1.0)  # 50x50 = 2 500 m² inre vattenyta utan randkontakt
    strand = [
        np.array(
            [
                [_ORIG_E + 10.0, _ORIG_N + 10.0, 2.0],
                [_ORIG_E + 60.0, _ORIG_N + 10.0, 2.0],
                [_ORIG_E + 60.0, _ORIG_N + 60.0, 2.0],
                [_ORIG_E + 10.0, _ORIG_N + 60.0, 2.0],
                [_ORIG_E + 10.0, _ORIG_N + 10.0, 2.0],
            ],
            dtype=np.float64,
        )
    ]
    rec_ut: list[np.ndarray[Any, Any]] = []
    vat_res, diagnos = vattenytor_for_rutor_med_diagnos(
        [(ruta, z)], strand, marginal_m=0.2, max_avstand_m=2.0, recipient_ut=rec_ut
    )
    assert len(diagnos) == 1
    assert diagnos[0].yta_m2 == pytest.approx(2500.0)
    assert diagnos[0].ar_recipient is True
    assert np.array_equal(rec_ut[0], vat_res[0][0])


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t1_utpekat_huvudvattendrag_blir_oppen_recipient() -> None:
    """F2 T1: Utpekat huvudvattendrag (`< 2 500 m²`, ingen randkontakt) blir öppen recipient."""
    from kommuner.vattenytor import vattenytor_for_rutor_med_diagnos

    ruta = Ruta(_ORIG_E, _ORIG_N, 40.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((40, 40), 4.0, dtype=np.float32)
    z[15:25, 10:30] = np.float32(0.0)  # 10x20 = 200 m² (< 2 500 m²) inne i rutan
    strand = [
        np.array(
            [
                [_ORIG_E + 10.0, _ORIG_N + 15.0, 1.0],
                [_ORIG_E + 30.0, _ORIG_N + 15.0, 1.0],
                [_ORIG_E + 30.0, _ORIG_N + 25.0, 1.0],
                [_ORIG_E + 10.0, _ORIG_N + 25.0, 1.0],
                [_ORIG_E + 10.0, _ORIG_N + 15.0, 1.0],
            ],
            dtype=np.float64,
        )
    ]
    huvud = [
        np.array(
            [[_ORIG_E + 12.0, _ORIG_N + 15.0, 1.0], [_ORIG_E + 28.0, _ORIG_N + 15.0, 1.0]],
            dtype=np.float64,
        )
    ]
    rec_ut: list[np.ndarray[Any, Any]] = []
    vat_res, diagnos = vattenytor_for_rutor_med_diagnos(
        [(ruta, z)],
        strand,
        marginal_m=0.2,
        max_avstand_m=2.0,
        huvudvattendrag_linjer=huvud,
        recipient_ut=rec_ut,
    )
    assert len(diagnos) == 1
    assert diagnos[0].yta_m2 == pytest.approx(200.0)
    assert diagnos[0].ar_recipient is True
    assert np.array_equal(rec_ut[0], vat_res[0][0])


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t1_exakt_volymkonservering_med_ut_recipient_m3() -> None:
    """F2 T1: `statisk_fyllning` med `recipient_mask` ger `volymfel_rel < 1e-12`."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf

    z = np.full((24, 24), 5.0, dtype=np.float32)
    # Sluttning in mot ett inre recipienttråg (omgiven av 5 m vall så inget når ytterranden)
    for r in range(4, 20):
        z[r, 4:20] = np.float32(3.0 - 0.1 * (19 - r))
    z[14:19, 8:16] = np.float32(0.0)
    rec = np.zeros((24, 24), dtype=bool)
    rec[14:19, 8:16] = True
    slag = np.where(rec, np.uint8(VATTEN), np.uint8(HARDGJORT))
    geo = GeoTransformInfo(24, 24, _ORIG_E, _ORIG_N + 24.0, 1.0, 1.0, 3011, "float32")

    graf = bygg_sankgraf(
        z, np.full((24, 24), 0.01, dtype=np.float32), slag, geo, recipient_mask=rec
    )
    res = statisk_fyllning(graf, 0.05)
    assert res.volymfel_rel < 1e-12
    assert res.ut_recipient_m3 > 0.0
    assert res.ut_m3 >= res.ut_recipient_m3 - 1e-12
    assert abs(res.in_m3 - (res.lagrat_m3 + res.ut_m3)) <= 1e-12 * res.in_m3


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t1_recipient_mask_none_bitidentisk_och_testsvit_18_av_18() -> None:
    """F2 T1: `recipient_mask=None` bevarar 100 % bitidentitet och `floden testsvit` 18/18."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from testsvit.ea_fall import kor_alla_ea_testfall
    from testsvit.korare import kor_testsvit

    z = np.full((20, 20), 4.0, dtype=np.float32)
    z[6:14, 6:14] = np.float32(2.5)
    osak = np.full((20, 20), 0.02, dtype=np.float32)
    slag = np.full((20, 20), HARDGJORT, dtype=np.uint8)
    geo = GeoTransformInfo(20, 20, _ORIG_E, _ORIG_N + 20.0, 1.0, 1.0, 3011, "float32")

    g_def = bygg_sankgraf(z, osak, slag, geo)
    g_none = bygg_sankgraf(z, osak, slag, geo, recipient_mask=None)
    assert np.array_equal(g_def.cell_till_nod, g_none.cell_till_nod)
    r_def = statisk_fyllning(g_def, 0.1)
    r_none = statisk_fyllning(g_none, 0.1, recipient_mask=None)
    assert np.array_equal(r_def.djup_m, r_none.djup_m)
    assert r_def.ut_m3 == r_none.ut_m3
    assert r_none.ut_recipient_m3 == 0.0

    a_res, _ = kor_testsvit(str(REPO_ROT / "testsvit"))
    ea_res, _ = kor_alla_ea_testfall()
    alla = [*a_res, *ea_res]
    assert len(alla) == 18
    assert all(r.godkand for r in alla)
    for r in a_res:
        if r.fall.typ != "skelett":
            assert r.volymfel_rel is not None and r.volymfel_rel < 1e-6


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t2_isolerad_smadamm_under_2500_m2_forblir_sluten_sanka_och_svammar_over() -> None:
    """F2 T2: Damm `< 2 500 m²` (100 m²) utan randanslutning blir sluten sänka och svämmar över."""
    from kommuner.vattenytor import vattenytor_for_rutor_med_diagnos
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf

    ruta = Ruta(_ORIG_E, _ORIG_N, 32.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((32, 32), 2.0, dtype=np.float32)
    z[11:21, 11:21] = np.float32(0.5)  # 10x10 = 100 m² (< 2 500 m²)
    z[0, :] = z[-1, :] = z[:, 0] = z[:, -1] = np.float32(3.0)
    z[15, 21:32] = np.float32(2.0)  # överfallsränna österut vid z = 2,0 m
    strand = [
        np.array(
            [
                [_ORIG_E + 11.0, _ORIG_N + 11.0, 1.0],
                [_ORIG_E + 21.0, _ORIG_N + 11.0, 1.0],
                [_ORIG_E + 21.0, _ORIG_N + 21.0, 1.0],
                [_ORIG_E + 11.0, _ORIG_N + 21.0, 1.0],
                [_ORIG_E + 11.0, _ORIG_N + 11.0, 1.0],
            ],
            dtype=np.float64,
        )
    ]
    rec_ut: list[np.ndarray[Any, Any]] = []
    vat_res, diagnos = vattenytor_for_rutor_med_diagnos(
        [(ruta, z)], strand, marginal_m=0.2, max_avstand_m=2.0, recipient_ut=rec_ut
    )
    vmask, vniva = vat_res[0]
    assert np.count_nonzero(vmask) == 100
    assert diagnos[0].ar_recipient is False
    assert not np.any(rec_ut[0])

    mark_z = np.where(vmask, vniva, z)
    mark_z[10:22, 10:22] = np.where(vmask[10:22, 10:22], np.float32(1.0), mark_z[10:22, 10:22])
    # Sänkt bassängkant 1,05 m kring dammen så att 0,25 m regn fyller och svämmar över
    mark_z[10:22, 10:22] = np.where(vmask[10:22, 10:22], np.float32(1.0), np.float32(1.05))
    slag = np.where(vmask, np.uint8(VATTEN), np.uint8(HARDGJORT))
    geo = GeoTransformInfo(32, 32, _ORIG_E, _ORIG_N + 32.0, 1.0, 1.0, 3011, "float32")
    graf = bygg_sankgraf(
        mark_z, np.full((32, 32), 0.01, dtype=np.float32), slag, geo, recipient_mask=rec_ut[0]
    )
    res = statisk_fyllning(graf, 0.25)
    assert res.ut_recipient_m3 == 0.0
    assert float(np.max(res.djup_m[~vmask])) > 0.0


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t2_gransvarde_2499_m2_mot_2500_m2_recipient() -> None:
    """F2 T2: Exakt ytgräns `2 499 m²` (ej recipient) mot `2 500 m²` (öppen recipient)."""
    from kommuner.vattenytor import vattenytor_for_rutor_med_diagnos

    ruta = Ruta(_ORIG_E, _ORIG_N, 70.0, overlapp_m=0.0, upplosning_m=1.0)
    strand = [
        np.array(
            [
                [_ORIG_E + 10.0, _ORIG_N + 10.0, 2.0],
                [_ORIG_E + 60.0, _ORIG_N + 10.0, 2.0],
                [_ORIG_E + 60.0, _ORIG_N + 60.0, 2.0],
                [_ORIG_E + 10.0, _ORIG_N + 60.0, 2.0],
                [_ORIG_E + 10.0, _ORIG_N + 10.0, 2.0],
            ],
            dtype=np.float64,
        )
    ]

    z_2500 = np.full((70, 70), 5.0, dtype=np.float32)
    z_2500[10:60, 10:60] = np.float32(0.0)  # exakt 2 500 celler = 2 500 m²
    rec_2500: list[np.ndarray[Any, Any]] = []
    _, diag_2500 = vattenytor_for_rutor_med_diagnos(
        [(ruta, z_2500)], strand, marginal_m=0.2, max_avstand_m=2.0, recipient_ut=rec_2500
    )
    assert diag_2500[0].antal_celler == 2500
    assert diag_2500[0].ar_recipient is True

    z_2499 = z_2500.copy()
    z_2499[10, 10] = np.float32(5.0)  # exakt 2 499 celler = 2 499 m²
    rec_2499: list[np.ndarray[Any, Any]] = []
    _, diag_2499 = vattenytor_for_rutor_med_diagnos(
        [(ruta, z_2499)], strand, marginal_m=0.2, max_avstand_m=2.0, recipient_ut=rec_2499
    )
    assert diag_2499[0].antal_celler == 2499
    assert diag_2499[0].ar_recipient is False
    assert not np.any(rec_2499[0])


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t2_torr_ruta_noll_regn_med_recipient() -> None:
    """F2 T2: Torr körning (`0 mm` regn) med öppen recipient ger exakt 0 i volym och djup."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from tvad.lokal_troghet import kor_2d_lokal_troghet

    z = np.full((16, 16), 3.0, dtype=np.float32)
    z[:, 12:] = np.float32(0.0)
    rec = np.zeros((16, 16), dtype=bool)
    rec[:, 12:] = True
    slag = np.where(rec, np.uint8(VATTEN), np.uint8(HARDGJORT))
    geo = GeoTransformInfo(16, 16, _ORIG_E, _ORIG_N + 16.0, 1.0, 1.0, 3011, "float32")

    graf = bygg_sankgraf(
        z, np.full((16, 16), 0.01, dtype=np.float32), slag, geo, recipient_mask=rec
    )
    st = statisk_fyllning(graf, 0.0)
    assert st.in_m3 == 0.0 and st.ut_m3 == 0.0 and st.ut_recipient_m3 == 0.0
    assert st.volymfel_rel == 0.0 and float(np.max(st.djup_m)) == 0.0

    r2d = kor_2d_lokal_troghet(
        z,
        markslag=slag,
        geo=geo,
        regn_tid_s=[0.0, 60.0],
        regn_intensitet_mm_h=[0.0, 0.0],
        recipient_mask=rec,
    )
    assert r2d.in_m3 == 0.0 and r2d.ut_m3 == 0.0 and r2d.volymfel_rel == 0.0
    assert float(np.nanmax(r2d.max_djup_m)) == 0.0


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t2_hojd_recipient_vattenniva_rh2000_ger_bakvatten_med_volymbalans() -> None:
    """F2 T2: Höjd `recipient_vattenniva_rh2000_m=+1.8` i `losare_2d` ger kustbakvatten."""
    from tvad.lokal_troghet import kor_2d_lokal_troghet

    z = np.full((20, 24), 5.0, dtype=np.float32)
    z[:, 0:6] = np.float32(0.0)  # recipient (älv/hamn)
    z[:, 6:8] = np.float32(1.2)  # låg kajkant (+1,2 m < +1,8 m)
    z[:, 8:14] = np.float32(1.4)  # låglänt gata (+1,4 m < +1,8 m)
    rec = np.zeros((20, 24), dtype=bool)
    rec[:, 0:6] = True
    slag = np.where(rec, np.uint8(VATTEN), np.uint8(HARDGJORT))
    geo = GeoTransformInfo(24, 20, _ORIG_E, _ORIG_N + 20.0, 1.0, 1.0, 3011, "float32")

    res = kor_2d_lokal_troghet(
        z,
        slag,
        geo,
        [0.0, 120.0],
        [0.0, 0.0],
        oppna_rander=False,
        recipient_mask=rec,
        recipient_vattenniva_rh2000_m=1.8,
    )
    assert res.rand_in_m3 > 0.0
    assert float(np.nanmax(res.max_djup_m[:, 8:14])) > 0.1
    assert res.volymfel_rel < 1e-10


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.target_milestone("M1")
def test_f2_t2_felaktig_recipient_mask_form_ger_tydligt_fel() -> None:
    """F2 T2: Felformad `recipient_mask` kastar tydligt fel (aldrig tyst trunkering)."""
    from sankgraf.avrinningsnat import fyll_och_riktning
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.typer import SankGrafFel
    from tvad.lokal_troghet import TvadFel, kor_2d_lokal_troghet

    z = np.full((16, 16), 3.0, dtype=np.float32)
    osak = np.full((16, 16), 0.01, dtype=np.float32)
    slag = np.full((16, 16), HARDGJORT, dtype=np.uint8)
    geo = GeoTransformInfo(16, 16, _ORIG_E, _ORIG_N + 16.0, 1.0, 1.0, 3011, "float32")
    fel_rec = np.zeros((8, 8), dtype=bool)

    with pytest.raises(ValueError, match="recipient_mask"):
        fyll_och_riktning(
            z.astype(np.float64), np.ones((16, 16), dtype=bool), recipient_mask=fel_rec
        )
    with pytest.raises((ValueError, SankGrafFel), match="recipient_mask"):
        bygg_sankgraf(z, osak, slag, geo, recipient_mask=fel_rec)

    graf = bygg_sankgraf(z, osak, slag, geo)
    with pytest.raises((ValueError, SankGrafFel), match="recipient_mask"):
        statisk_fyllning(graf, 0.05, recipient_mask=fel_rec)
    with pytest.raises((ValueError, TvadFel), match="recipient_mask"):
        kor_2d_lokal_troghet(z, slag, geo, [0.0, 60.0], [10.0, 10.0], recipient_mask=fel_rec)


# ===========================================================================
# F3: Spår 1 Automatic Bridge Openings & Water Continuity (M1)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t1_goteborg_toml_parsar_filpaket_baskarta_broar() -> None:
    """F3 T1: `[filpaket.baskarta.broar]` i `data/kommuner/goteborg.toml` parsas strikt."""
    from kommuner.konfig import las_kommun

    gbg = las_kommun("goteborg", rot=REPO_ROT)
    assert gbg.filpaket is not None and gbg.filpaket.baskarta is not None
    broar = gbg.filpaket.baskarta.broar
    assert broar is not None
    assert broar.recipient_min_yta_m2 == pytest.approx(2500.0)
    assert broar.min_bredd_m >= 2.0
    assert broar.max_spann_m >= 50.0
    assert broar.vatten_avstand_m > 0.0
    assert re.compile(broar.lager_monster)
    assert re.compile(broar.objekt_monster)
    assert re.compile(broar.huvudvattendrag_monster)


@pytest.mark.tier1
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t1_automatisk_bro_oppning_genereras_dar_bro_korsar_kanal(tmp_path: Path) -> None:
    """F3 T1: `las_broar` + `skapa_bro_oppningar` skapar `baskarta_bro`-passage."""
    from kommuner.konfig import las_kommun
    from kommuner.vattenytor import las_broar, skapa_bro_oppningar, vattenytor_for_rutor

    gbg = las_kommun("goteborg", rot=REPO_ROT)
    assert gbg.filpaket is not None and gbg.filpaket.baskarta is not None
    broar_cfg = gbg.filpaket.baskarta.broar
    assert broar_cfg is not None

    e0, n0 = _ORIG_E, _ORIG_N
    canal_left = LineString([(e0 + 12.0, n0, 0.0), (e0 + 12.0, n0 + 40.0, 0.0)])
    canal_right = LineString([(e0 + 28.0, n0, 0.0), (e0 + 28.0, n0 + 40.0, 0.0)])
    bro_poly = Polygon(
        [
            (e0 + 10.0, n0 + 17.0),
            (e0 + 30.0, n0 + 17.0),
            (e0 + 30.0, n0 + 23.0),
            (e0 + 10.0, n0 + 23.0),
        ]
    )
    zip_fil = _skriv_syntetisk_baskarta_zip(
        tmp_path / "baskarta.zip",
        hydro_poster=[(canal_left, "Strandlinje"), (canal_right, "Strandlinje")],
        bro_poster=[(bro_poly, "Brofäste", "bro-1")],
    )
    bbox = (e0, n0, e0 + 40.0, n0 + 40.0)
    spann, _, _ = las_broar([zip_fil], broar_cfg, bbox_publicering=bbox, epsg_publicering=3011)
    assert len(spann) == 1

    ruta = Ruta(e0, n0, 40.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((40, 40), 3.0, dtype=np.float32)
    z[:, 12:28] = np.float32(-1.5)
    strand = [
        np.array(canal_left.coords, dtype=np.float64),
        np.array(canal_right.coords, dtype=np.float64),
    ]
    vmask, vniva = vattenytor_for_rutor(
        [(ruta, z)], strand, marginal_m=0.2, max_avstand_m=2.0, bro_span=spann
    )[0]
    oppningar = skapa_bro_oppningar(spann, [(ruta, vmask, vniva)])
    assert len(oppningar) == 1
    opp = oppningar[0]
    assert opp.typ == "passage"
    assert opp.kalla == "baskarta_bro"
    assert opp.bredd_m >= broar_cfg.min_bredd_m
    assert opp.botten_rh2000 == pytest.approx(0.0, abs=0.05)


@pytest.mark.tier1
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t1_nmd_hardgjort_klipper_inte_vatten_under_brospann() -> None:
    """F3 T1: NMD `HARDGJORT (51/52/53)` över brobana klipper inte `VATTEN=8` under bron."""
    from scipy import ndimage

    from kommuner.vattenytor import BroSpan, vattenytor_for_rutor

    ruta = Ruta(_ORIG_E, _ORIG_N, 40.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((40, 40), 3.0, dtype=np.float32)
    z[:, 15:25] = np.float32(-1.5)
    nmd = np.full((40, 40), 61, dtype=np.uint8)
    nmd[17:23, :] = 51  # NMD hårdgjort över brodäck korsar kanalen (rader 17..23)

    strand = [
        np.array([[_ORIG_E + 15.0, _ORIG_N, 0.0], [_ORIG_E + 15.0, _ORIG_N + 40.0, 0.0]]),
        np.array([[_ORIG_E + 25.0, _ORIG_N, 0.0], [_ORIG_E + 25.0, _ORIG_N + 40.0, 0.0]]),
    ]
    utan_bro, _ = vattenytor_for_rutor(
        [(ruta, z)], strand, marginal_m=0.2, max_avstand_m=2.0, nmd_per_ruta=[nmd]
    )[0]
    _, n_utan = ndimage.label(utan_bro)
    assert n_utan == 2, "Utan BroSpan ska NMD 51 ha klippt kanalen i två delar"

    span = BroSpan(
        linje=((_ORIG_E + 20.0, _ORIG_N + 15.0), (_ORIG_E + 20.0, _ORIG_N + 25.0)),
        bredd_m=10.0,
        fotavtryck_xy=(
            (_ORIG_E + 14.0, _ORIG_N + 16.0),
            (_ORIG_E + 26.0, _ORIG_N + 16.0),
            (_ORIG_E + 26.0, _ORIG_N + 24.0),
            (_ORIG_E + 14.0, _ORIG_N + 24.0),
        ),
    )
    med_bro, _ = vattenytor_for_rutor(
        [(ruta, z)], strand, marginal_m=0.2, max_avstand_m=2.0, nmd_per_ruta=[nmd], bro_span=[span]
    )[0]
    _, n_med = ndimage.label(med_bro)
    assert n_med == 1, "Med BroSpan måste vattenmasken förbli en sammanhängande kanal"


@pytest.mark.tier1
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t1_obruten_kanalstromning_genom_brooppning_noll_overflode_pa_land() -> None:
    """F3 T1: Kontinuerlig kanalströmning genom `baskarta_bro`-öppning utan landöversvämning."""
    from sankgraf.hierarki import _applicera_oppningar
    from tvad.lokal_troghet import kor_2d_lokal_troghet
    from tvad.uppstroms_inflode import RandInflode, RandInflodesPunkt

    hojd, bredd = 24, 36
    z = np.full((hojd, bredd), 2.0, dtype=np.float32)  # torr landbank på +2,0 m
    z[9:15, :] = np.float32(-1.0)  # kanal längs mittbandet
    z[9:15, 16:20] = np.float32(2.5)  # vägbank/brodäck som blockerar kanalen
    slag = np.full((hojd, bredd), HARDGJORT, dtype=np.uint8)
    slag[9:15, :] = np.uint8(VATTEN)
    slag[9:15, 16:20] = np.uint8(BYGGNAD)
    geo = GeoTransformInfo(bredd, hojd, _ORIG_E, _ORIG_N + hojd, 1.0, 1.0, 3011, "float32")

    bro_opp = OppningPost(
        typ="passage",
        bredd_m=6.0,
        botten_rh2000=-1.0,
        kalla="baskarta_bro",
        koordinater=((_ORIG_E + 14.0, _ORIG_N + 12.0), (_ORIG_E + 22.0, _ORIG_N + 12.0)),
    )
    eff_z, eff_slag = _applicera_oppningar(z, slag, geo, [bro_opp])
    rec = np.zeros((hojd, bredd), dtype=bool)
    rec[9:15, -3:] = True

    inflode = RandInflode(
        punkter=tuple(
            RandInflodesPunkt(
                rad=r,
                kol=0,
                tid_s=(0.0, 120.0),
                q_m3_s=(0.08, 0.08),
                sida="vast",
            )
            for r in range(9, 15)
        ),
        metod="manuell",
    )
    res = kor_2d_lokal_troghet(
        eff_z,
        eff_slag,
        geo,
        [0.0, 120.0],
        [0.0, 0.0],
        oppna_rander=False,
        recipient_mask=rec,
        rand_inflode=inflode,
    )
    assert (
        float(np.nanmax(res.max_djup_m[9:15, 22:30])) > 0.02
    ), "Flödet måste nå kanalen nedströms bron"
    assert float(np.nanmax(res.max_djup_m[:6, :])) == 0.0
    assert float(np.nanmax(res.max_djup_m[18:, :])) == 0.0
    assert res.volymfel_rel < 1e-10


@pytest.mark.tier1
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t1_oppningar_gpkg_roundtrip_i_sankgraf(tmp_path: Path) -> None:
    """F3 T1: `oppningar.gpkg` med `baskarta_bro` läses tillbaka i `sankgraf` och bränns in."""
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.typer import las_oppningar_fran_gpkg
    from vatten.blaytor import las_k1

    opp = Oppning(
        typ="passage",
        bredd_m=4.0,
        botten_rh2000=0.5,
        kalla="baskarta_bro",
        linje=((_ORIG_E + 10.0, _ORIG_N + 16.0), (_ORIG_E + 22.0, _ORIG_N + 16.0)),
    )
    z = np.full((32, 32), 4.0, dtype=np.float32)
    slag = np.full((32, 32), HARDGJORT, dtype=np.uint8)
    ruta_mapp = skriv_syntetisk_k1_v2_ruta(
        tmp_path / "k1_bro", storlek=32, mark_z=z, markslag=slag, oppningar=[opp]
    )
    inlasta = las_oppningar_fran_gpkg(ruta_mapp / "oppningar.gpkg")
    assert len(inlasta) == 1
    assert inlasta[0].typ == "passage"
    assert inlasta[0].kalla == "baskarta_bro"
    assert inlasta[0].bredd_m == pytest.approx(4.0)
    assert inlasta[0].botten_rh2000 == pytest.approx(0.5)

    k1 = las_k1(
        {
            "mark": ruta_mapp / "mark.tif",
            "osakerhet": ruta_mapp / "osakerhet.tif",
            "markslag": ruta_mapp / "markslag.tif",
            "oppningar": ruta_mapp / "oppningar.gpkg",
        }
    )
    graf = bygg_sankgraf(k1.mark_z, k1.osakerhet_z, k1.markslag, k1.geo, oppningar=k1.oppningar)
    assert float(np.min(graf.mark_z)) == pytest.approx(0.5)


@pytest.mark.tier2
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t2_torr_landviadukt_skapar_ingen_spurious_vattenbro(tmp_path: Path) -> None:
    """F3 T2: Brofäste över torr väg långt från hydrografi skapar ingen vattenbro."""
    from kommuner.konfig import las_kommun
    from kommuner.vattenytor import las_broar

    gbg = las_kommun("goteborg", rot=REPO_ROT)
    assert gbg.filpaket is not None and gbg.filpaket.baskarta is not None
    broar_cfg = gbg.filpaket.baskarta.broar
    assert broar_cfg is not None

    e0, n0 = _ORIG_E, _ORIG_N
    canal = LineString([(e0 + 5.0, n0, 0.0), (e0 + 5.0, n0 + 80.0, 0.0)])
    torr_viadukt = Polygon(
        [
            (e0 + 50.0, n0 + 30.0),
            (e0 + 70.0, n0 + 30.0),
            (e0 + 70.0, n0 + 36.0),
            (e0 + 50.0, n0 + 36.0),
        ]
    )
    zip_fil = _skriv_syntetisk_baskarta_zip(
        tmp_path / "torr_viadukt.zip",
        hydro_poster=[(canal, "Strandlinje")],
        bro_poster=[(torr_viadukt, "Brofäste", "viadukt-1")],
    )
    spann, _, _ = las_broar(
        [zip_fil],
        broar_cfg,
        bbox_publicering=(e0, n0, e0 + 80.0, n0 + 80.0),
        epsg_publicering=3011,
    )
    assert spann == []


@pytest.mark.tier2
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t2_smal_1_cells_brooppning_bevarar_4_samband() -> None:
    """F3 T2: Smal 1-cells diagonal/ortogonal broöppning bevarar 4-sammanhängande flödespassage."""
    from scipy import ndimage

    ruta = Ruta(_ORIG_E, _ORIG_N, 16.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((16, 16), 5.0, dtype=np.float32)
    slag = np.full((16, 16), HARDGJORT, dtype=np.uint8)
    slag[:, 6:10] = BYGGNAD
    z[:, 6:10] = np.float32(15.0)
    opp = Oppning(
        typ="passage",
        bredd_m=0.5,
        botten_rh2000=1.0,
        kalla="baskarta_bro",
        linje=((_ORIG_E + 4.5, _ORIG_N + 6.5), (_ORIG_E + 11.5, _ORIG_N + 9.5)),
    )
    ny_z, ny_slag = brann_in_oppningar(z, slag, ruta, [opp])
    passerbar = (ny_z <= 1.05) & (ny_slag != BYGGNAD)
    lbl, _ = ndimage.label(passerbar)  # 4-sammanhängande!
    assert lbl[9, 4] > 0 and lbl[6, 11] == lbl[9, 4]


@pytest.mark.tier2
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t2_nollbredd_eller_utanfor_ruta_bro_hanteras_utan_krasch() -> None:
    """F3 T2: Nollbredd ger tydligt fel; broöppning utanför ruta hanteras mjukt utan krasch."""
    from kommuner.vattenytor import BroSpan, vattenytor_for_rutor

    with pytest.raises(HinderOppningFel):
        Oppning(
            typ="passage",
            bredd_m=0.0,
            botten_rh2000=0.0,
            kalla="baskarta_bro",
            linje=((_ORIG_E, _ORIG_N), (_ORIG_E + 10.0, _ORIG_N)),
        )

    ruta = Ruta(_ORIG_E, _ORIG_N, 16.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((16, 16), 2.0, dtype=np.float32)
    slag = np.full((16, 16), HARDGJORT, dtype=np.uint8)
    opp_utanfor = Oppning(
        typ="passage",
        bredd_m=4.0,
        botten_rh2000=-1.0,
        kalla="baskarta_bro",
        linje=((_ORIG_E - 200.0, _ORIG_N), (_ORIG_E - 180.0, _ORIG_N)),
    )
    ny_z, ny_slag = brann_in_oppningar(z, slag, ruta, [opp_utanfor])
    assert np.array_equal(ny_z, z) and np.array_equal(ny_slag, slag)

    span_utanfor = BroSpan(
        linje=((_ORIG_E - 200.0, _ORIG_N), (_ORIG_E - 180.0, _ORIG_N)),
        bredd_m=4.0,
        fotavtryck_xy=(
            (_ORIG_E - 200.0, _ORIG_N - 2.0),
            (_ORIG_E - 180.0, _ORIG_N - 2.0),
            (_ORIG_E - 180.0, _ORIG_N + 2.0),
            (_ORIG_E - 200.0, _ORIG_N + 2.0),
        ),
    )
    vmask, _ = vattenytor_for_rutor(
        [(ruta, z)], [], marginal_m=0.2, max_avstand_m=2.0, bro_span=[span_utanfor]
    )[0]
    assert not np.any(vmask)


@pytest.mark.tier2
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t2_flera_efterfoljande_broar_langs_samma_kanal() -> None:
    """F3 T2: Tre konsekutiva broar längs samma kanal bevarar obruten vattenkontinuitet."""
    from scipy import ndimage

    from kommuner.vattenytor import BroSpan, skapa_bro_oppningar, vattenytor_for_rutor

    ruta = Ruta(_ORIG_E, _ORIG_N, 60.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((60, 60), 3.0, dtype=np.float32)
    z[:, 25:35] = np.float32(-1.5)
    nmd = np.full((60, 60), 61, dtype=np.uint8)
    spann: list[BroSpan] = []
    for n_mid in (12.0, 30.0, 48.0):
        r0, r1 = int(60 - n_mid - 2), int(60 - n_mid + 2)
        nmd[r0:r1, :] = 51
        spann.append(
            BroSpan(
                linje=(
                    (_ORIG_E + 30.0, _ORIG_N + n_mid - 5.0),
                    (_ORIG_E + 30.0, _ORIG_N + n_mid + 5.0),
                ),
                bredd_m=10.0,
                fotavtryck_xy=(
                    (_ORIG_E + 24.0, _ORIG_N + n_mid - 3.0),
                    (_ORIG_E + 36.0, _ORIG_N + n_mid - 3.0),
                    (_ORIG_E + 36.0, _ORIG_N + n_mid + 3.0),
                    (_ORIG_E + 24.0, _ORIG_N + n_mid + 3.0),
                ),
            )
        )
    strand = [
        np.array([[_ORIG_E + 25.0, _ORIG_N, 0.0], [_ORIG_E + 25.0, _ORIG_N + 60.0, 0.0]]),
        np.array([[_ORIG_E + 35.0, _ORIG_N, 0.0], [_ORIG_E + 35.0, _ORIG_N + 60.0, 0.0]]),
    ]
    vmask, vniva = vattenytor_for_rutor(
        [(ruta, z)], strand, marginal_m=0.2, max_avstand_m=2.0, nmd_per_ruta=[nmd], bro_span=spann
    )[0]
    _, antal_komp = ndimage.label(vmask)
    assert antal_komp == 1
    oppningar = skapa_bro_oppningar(spann, [(ruta, vmask, vniva)])
    assert len(oppningar) == 3
    assert all(o.kalla == "baskarta_bro" and o.typ == "passage" for o in oppningar)


@pytest.mark.tier2
@pytest.mark.feature("F3")
@pytest.mark.target_milestone("M1")
def test_f3_t2_motstridig_nmd_och_brytlinje_under_bro() -> None:
    """F3 T2: Motstridig NMD 51 och brytlinje över brodäck blockerar inte vattenkontinuiteten."""
    from scipy import ndimage

    from kommuner.vattenytor import BroSpan, skapa_bro_oppningar, vattenytor_for_rutor

    ruta = Ruta(_ORIG_E, _ORIG_N, 32.0, overlapp_m=0.0, upplosning_m=1.0)
    z = np.full((32, 32), 3.0, dtype=np.float32)
    z[:, 12:20] = np.float32(-1.0)
    nmd = np.full((32, 32), 61, dtype=np.uint8)
    nmd[14:18, :] = 51  # motstridig hårdgjord NMD över kanalen
    bryt = Brytlinje(
        typ="kantsten",
        hojd_m=0.25,
        punkter=((_ORIG_E + 10.0, _ORIG_N + 16.0), (_ORIG_E + 22.0, _ORIG_N + 16.0)),
        kalla="test",
    )
    span = BroSpan(
        linje=((_ORIG_E + 16.0, _ORIG_N + 11.0), (_ORIG_E + 16.0, _ORIG_N + 21.0)),
        bredd_m=8.0,
        fotavtryck_xy=(
            (_ORIG_E + 11.0, _ORIG_N + 13.0),
            (_ORIG_E + 21.0, _ORIG_N + 13.0),
            (_ORIG_E + 21.0, _ORIG_N + 19.0),
            (_ORIG_E + 11.0, _ORIG_N + 19.0),
        ),
    )
    strand = [
        np.array([[_ORIG_E + 12.0, _ORIG_N, 0.0], [_ORIG_E + 12.0, _ORIG_N + 32.0, 0.0]]),
        np.array([[_ORIG_E + 20.0, _ORIG_N, 0.0], [_ORIG_E + 20.0, _ORIG_N + 32.0, 0.0]]),
    ]
    vmask, vniva = vattenytor_for_rutor(
        [(ruta, z)],
        strand,
        marginal_m=0.2,
        max_avstand_m=2.0,
        nmd_per_ruta=[nmd],
        barriar_linjer=[np.array([list(p) + [0.5] for p in bryt.punkter], dtype=np.float64)],
        bro_span=[span],
    )[0]
    _, antal_komp = ndimage.label(vmask)
    assert antal_komp == 1
    opp = skapa_bro_oppningar([span], [(ruta, vmask, vniva)])
    assert len(opp) == 1
    slag = np.where(vmask, np.uint8(VATTEN), np.uint8(HARDGJORT))
    z_efter, _ = brann_in_oppningar(np.where(vmask, vniva, z), slag, ruta, opp)
    assert float(np.max(z_efter[14:18, 13:19])) <= opp[0].botten_rh2000 + 1e-4


# ===========================================================================
# F4: Spår 1 P1–P3 & Excavation Water Exclusion + @v6 Carry-over (M1)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t1_detektera_lagpunkter_utesluter_vatten_och_recipient() -> None:
    """F4 T1: `detektera_lagpunkter` utesluter `markslag=8`/recipient så `P1–P3` hamnar på gata."""
    from rapport.belaggskalla import detektera_lagpunkter

    hojd, bredd = 80, 80
    geo = GeoTransformInfo(bredd, hojd, _ORIG_E, _ORIG_N + hojd, 1.0, 1.0, 3011, "float32")
    mark_z = np.full((hojd, bredd), 2.0, dtype=np.float32)
    mark_z[:, :15] = np.float32(-0.4)
    vatten_mask = np.zeros((hojd, bredd), dtype=bool)
    vatten_mask[:, :15] = True

    djup = np.zeros((hojd, bredd), dtype=np.float64)
    djup[:, :15] = 1.20  # djupt vatten i kanal får aldrig bli P1
    djup[15, 35] = 0.45
    djup[50, 35] = 0.30
    djup[50, 70] = 0.20

    lagpunkter = detektera_lagpunkter(djup, geo, vatten_mask=vatten_mask, mark_z=mark_z)
    assert [p.id for p in lagpunkter] == ["P1", "P2", "P3"]
    for lp in lagpunkter:
        assert not vatten_mask[lp.rad, lp.kol]
        assert lp.markhojd_rh2000_m == pytest.approx(2.0)
    assert [p.djup_m for p in lagpunkter] == pytest.approx([0.45, 0.30, 0.20])


@pytest.mark.tier1
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t1_detektera_schakt_artefakt_utesluter_vatten_och_recipient() -> None:
    """F4 T1: `detektera_schakt_artefakt` flaggar aldrig kanalbotten under `-1 m` i vattenmask."""
    from rapport.belaggskalla import detektera_schakt_artefakt

    geo = GeoTransformInfo(32, 32, _ORIG_E, _ORIG_N + 32.0, 1.0, 1.0, 3011, "float32")
    mark_z = np.full((32, 32), 2.0, dtype=np.float32)
    mark_z[:, :10] = np.float32(-2.5)
    vatten_mask = np.zeros((32, 32), dtype=bool)
    vatten_mask[:, :10] = True
    djup = np.zeros((32, 32), dtype=np.float64)
    djup[:, :10] = 1.0

    assert detektera_schakt_artefakt(djup, mark_z, geo, vatten_mask=vatten_mask) is None

    # Lägg till en verklig torr byggschakt på land (ska flaggas)
    mark_z[20:24, 20:24] = np.float32(-1.5)
    djup[20:24, 20:24] = 0.35
    schakt = detektera_schakt_artefakt(djup, mark_z, geo, vatten_mask=vatten_mask)
    assert schakt is not None
    assert schakt.antal_celler == 16
    assert schakt.max_djup_m == pytest.approx(0.35)


@pytest.mark.tier1
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t1_skissrapport_och_belaggskalla_skickar_vatten_mask(tmp_path: Path) -> None:
    """F4 T1: `FlodenBelaggKalla` + `RapportTjanst` hämtar `vatten_mask` & `recipient.tif`."""
    from rapport.belaggskalla import FlodenBelaggKalla

    storlek = 40
    z = np.full((storlek, storlek), 2.5, dtype=np.float32)
    z[:, :10] = np.float32(-2.0)  # djup kanal under -1 m RH 2000
    z[12:30, 16:34] = np.float32(2.0)  # dräneringsyta mot gatusänka
    z[18:24, 22:28] = np.float32(1.2)  # djup gatusänka på torr mark (> 0,15 m vattendjup)
    slag = np.full((storlek, storlek), HARDGJORT, dtype=np.uint8)
    slag[:, :10] = np.uint8(VATTEN)
    rec = np.zeros((storlek, storlek), dtype=bool)
    rec[:, :10] = True

    geo_rot, proj_rot, _, _, _ = _skapa_minimal_k1_projekt(
        tmp_path / "rap_vm",
        "p-vattenmask",
        storlek=storlek,
        mark_z=z,
        markslag=slag,
        recipient_mask=rec,
        regn_mm=120.0,
        skyfall_metod="statisk",
    )
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=REPO_ROT / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "rap_vm" / "cache",
        korningsmapp=tmp_path / "rap_vm" / "kor",
        kartverktygsmapp=tmp_path / "rap_vm" / "kv",
        geomapp=geo_rot,
        projektmapp=proj_rot,
        rapportmapp=tmp_path / "rap_vm" / "rapporter",
        datamappar=[tmp_path / "rap_vm"],
    )
    try:
        kid = "k-f4-vattenmask"
        app.fragor.kor_synkront("skyfall", kid, projekt_id="p-vattenmask")
        rt = app.rapportjobb.rt
        tjanst = rt.tjanst
        belagg = rt.kalla
        assert isinstance(belagg, FlodenBelaggKalla)
        res = app.fragor.resultat(kid)
        la = next(x for x in res["lager"] if x["roll"] == "max_djup")
        vm = tjanst._vatten_mask_for_lager(kid, la, (storlek, storlek))  # noqa: SLF001
        assert vm is not None and np.array_equal(vm, rec)

        lps = belagg.skyfall_lagpunkter(kid, "skyfall", "bas", mark_z=z)
        assert lps, "Ska hitta P1 på den översvämmade gatan"
        for lp in lps:
            assert not rec[lp.rad, lp.kol], f"Lågpunkt {lp.id} hamnade i vatten!"
            assert lp.markhojd_rh2000_m is not None and lp.markhojd_rh2000_m > 0.0

        rap = rt.skapa(projekt="p-vattenmask", amne="skyfall", korningar=[kid], ai_stod=False)
        assert rap.rapport_id and len(rap.kartor) >= 1
    finally:
        app.stang()


@pytest.mark.tier1
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t1_stadsbatch_ateranvand_horisont_fran_v5_till_v6_hoppar_over_fas2(
    tmp_path: Path,
) -> None:
    """F4 T1: `stadsbatch` med `horisont_fran_version='v5'` hoppar över Fas 2 i `@v6`."""
    from dagsljus.exempelkvarter import bygg_ruta, rektangel
    from geografi.stadsbatch import StadsbatchKonfig, kor_stadsbatch
    from markmodell.k1_skrivare import skriv_oppningar_gpkg

    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    omrade_fil = _skriv_stadsbatch_omrade_fil(
        tmp_path, (_ORIG_E + 5.0, _ORIG_N + 5.0, _ORIG_E + 95.0, _ORIG_N + 95.0)
    )
    ruta = Ruta(_ORIG_E, _ORIG_N, 100.0, overlapp_m=0.0, upplosning_m=5.0)
    hus = [
        rektangel(
            ruta.e_min_m + 20.0,
            ruta.e_min_m + 35.0,
            ruta.n_min_m + 20.0,
            ruta.n_min_m + 35.0,
            12.0,
            "h1",
        )
    ]
    k1_v5_rot = tmp_path / "k1_v5"
    bygg_ruta(
        k1_v5_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, hus, upplosning_m=ruta.upplosning_m
    )

    k1_v6_rot = tmp_path / "k1_v6"
    mapp_v6 = bygg_ruta(
        k1_v6_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, hus, upplosning_m=ruta.upplosning_m
    )
    rec = np.zeros(ruta.form_rc, dtype=np.uint8)
    rec[:, :2] = 1
    skriv_geotiff(
        mapp_v6 / "recipient.tif",
        rec,
        x_min=ruta.e_min_m,
        y_max=ruta.n_min_m + ruta.storlek_m,
        pixelstorlek=ruta.upplosning_m,
    )
    opp = Oppning(
        typ="passage",
        bredd_m=4.0,
        botten_rh2000=0.0,
        kalla="baskarta_bro",
        linje=((ruta.e_min_m + 4.0, ruta.n_min_m + 4.0), (ruta.e_min_m + 8.0, ruta.n_min_m + 4.0)),
    )
    skriv_oppningar_gpkg(mapp_v6 / "oppningar.gpkg", [opp], ruta)

    bas_kw: dict[str, Any] = dict(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO_ROT,
    )
    r_v5 = kor_stadsbatch(
        StadsbatchKonfig(**bas_kw, version="v5", k1_kalla_rot=k1_v5_rot),
        objektlagring=lagring,
        skriv=lambda _: None,
    )
    assert r_v5.horisont_byggda == r_v5.antal_rutor and r_v5.horisont_hoppade == 0

    r_v6 = kor_stadsbatch(
        StadsbatchKonfig(
            **bas_kw, version="v6", k1_kalla_rot=k1_v6_rot, horisont_fran_version="v5"
        ),
        objektlagring=lagring,
        skriv=lambda _: None,
    )
    assert r_v6.k1_byggda == r_v6.antal_rutor
    assert r_v6.sankgraf_byggda == r_v6.antal_rutor
    assert r_v6.horisont_byggda == 0
    assert r_v6.horisont_hoppade == r_v6.antal_rutor


@pytest.mark.tier1
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t1_v6_bevarar_bitidentisk_horisont_npz_sha256_nar_bara_recipient_och_oppning_andras(
    tmp_path: Path,
) -> None:
    """F4 T1: `@v6` bevarar bitidentisk `horisont.npz` SHA-256 när bara hydrologifiler ändras."""
    from dagsljus.exempelkvarter import bygg_ruta, rektangel
    from geografi.s3_sync import horisont_s3_nyckel
    from geografi.stadsbatch import StadsbatchKonfig, kor_stadsbatch

    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    omrade_fil = _skriv_stadsbatch_omrade_fil(
        tmp_path, (_ORIG_E + 5.0, _ORIG_N + 5.0, _ORIG_E + 95.0, _ORIG_N + 95.0)
    )
    ruta = Ruta(_ORIG_E, _ORIG_N, 100.0, overlapp_m=0.0, upplosning_m=5.0)
    hus = [
        rektangel(
            ruta.e_min_m + 20.0,
            ruta.e_min_m + 35.0,
            ruta.n_min_m + 20.0,
            ruta.n_min_m + 35.0,
            12.0,
            "h1",
        )
    ]
    k1_v5_rot = tmp_path / "k1_v5"
    bygg_ruta(
        k1_v5_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, hus, upplosning_m=ruta.upplosning_m
    )

    k1_v6_rot = tmp_path / "k1_v6"
    mapp_v6 = bygg_ruta(
        k1_v6_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, hus, upplosning_m=ruta.upplosning_m
    )
    rec = np.zeros(ruta.form_rc, dtype=np.uint8)
    rec[:, :2] = 1
    skriv_geotiff(
        mapp_v6 / "recipient.tif",
        rec,
        x_min=ruta.e_min_m,
        y_max=ruta.n_min_m + ruta.storlek_m,
        pixelstorlek=ruta.upplosning_m,
    )

    bas_kw: dict[str, Any] = dict(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO_ROT,
    )
    r_v5 = kor_stadsbatch(
        StadsbatchKonfig(**bas_kw, version="v5", k1_kalla_rot=k1_v5_rot),
        objektlagring=lagring,
        skriv=lambda _: None,
    )
    rid = r_v5.rutor[0].rut_id
    dl_v5 = tmp_path / "hor_v5.npz"
    lagring.ladda_ner_fil(horisont_s3_nyckel("goteborg", rid, "horisont.npz"), dl_v5)
    sha_v5_npz = sha256_fil(dl_v5)

    r_v6 = kor_stadsbatch(
        StadsbatchKonfig(
            **bas_kw, version="v6", k1_kalla_rot=k1_v6_rot, horisont_fran_version="v5"
        ),
        objektlagring=lagring,
        skriv=lambda _: None,
    )
    assert r_v6.rutor[0].k1_sha256 != r_v5.rutor[0].k1_sha256
    assert r_v6.rutor[0].horisont_sha256 == r_v5.rutor[0].horisont_sha256

    dl_v6 = tmp_path / "hor_v6.npz"
    lagring.ladda_ner_fil(horisont_s3_nyckel("goteborg", rid, "horisont.npz"), dl_v6)
    assert sha256_fil(dl_v6) == sha_v5_npz


@pytest.mark.tier2
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t2_alla_oversvammade_celler_i_vatten_ger_tom_p1_p3_lista() -> None:
    """F4 T2: Om alla celler >= 0,15 m ligger i vattenmasken returneras `[]` (aldrig kanalcell)."""
    from rapport.belaggskalla import detektera_lagpunkter

    geo = GeoTransformInfo(32, 32, _ORIG_E, _ORIG_N + 32.0, 1.0, 1.0, 3011, "float32")
    vatten = np.zeros((32, 32), dtype=bool)
    vatten[:, :12] = True
    djup = np.full((32, 32), 0.02, dtype=np.float64)
    djup[:, :12] = 0.85

    assert detektera_lagpunkter(djup, geo, vatten_mask=vatten) == []


@pytest.mark.tier2
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t2_p1_p3_gransvarden_min_avstand_30m_och_min_djup_0_15m() -> None:
    """F4 T2: Gränsvärden `min_djup_m=0.15` och `min_avstand_m=30.0` följs exakt."""
    from rapport.belaggskalla import detektera_lagpunkter

    geo = GeoTransformInfo(80, 40, _ORIG_E, _ORIG_N + 40.0, 1.0, 1.0, 3011, "float32")
    djup = np.zeros((40, 80), dtype=np.float64)
    djup[20, 10] = 0.40  # P1
    djup[10, 10] = 0.30  # 10 m från P1 (< 30 m -> ska filtreras bort)
    djup[20, 40] = 0.150  # exakt 30,0 m från P1 och exakt 0,15 m -> ska bli P2
    djup[20, 75] = 0.149  # < 0,15 m -> ska filtreras bort

    lps = detektera_lagpunkter(djup, geo, min_djup_m=0.15, min_avstand_m=30.0)
    assert [(p.id, p.kol, round(p.djup_m, 3)) for p in lps] == [
        ("P1", 10, 0.40),
        ("P2", 40, 0.15),
    ]


@pytest.mark.tier2
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t2_djup_kanal_minus_2m_intill_grund_0_16m_gatosanka() -> None:
    """F4 T2: Djup `-2,0 m`-kanal intill grund `0,16 m` gatusänka väljer gatan och ej schakt."""
    from rapport.belaggskalla import detektera_lagpunkter, detektera_schakt_artefakt

    geo = GeoTransformInfo(32, 32, _ORIG_E, _ORIG_N + 32.0, 1.0, 1.0, 3011, "float32")
    mark_z = np.full((32, 32), 1.5, dtype=np.float32)
    mark_z[:, :10] = np.float32(-2.0)
    vatten = np.zeros((32, 32), dtype=bool)
    vatten[:, :10] = True
    djup = np.zeros((32, 32), dtype=np.float64)
    djup[:, :10] = 2.50
    djup[16, 12] = 0.16

    lps = detektera_lagpunkter(djup, geo, vatten_mask=vatten, mark_z=mark_z)
    assert len(lps) == 1 and lps[0].id == "P1"
    assert lps[0].kol == 12 and lps[0].djup_m == pytest.approx(0.16)
    assert detektera_schakt_artefakt(djup, mark_z, geo, vatten_mask=vatten) is None


@pytest.mark.tier2
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t2_saknad_kallversion_i_ateranvand_horisont_ger_explicit_fel(tmp_path: Path) -> None:
    """F4 T2: Saknad eller ogiltig källversion i `horisont_fran_version` kastar `StadsbatchFel`."""
    from dagsljus.exempelkvarter import bygg_ruta
    from geografi.stadsbatch import StadsbatchFel, StadsbatchKonfig, kor_stadsbatch

    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    omrade_fil = _skriv_stadsbatch_omrade_fil(
        tmp_path, (_ORIG_E + 5.0, _ORIG_N + 5.0, _ORIG_E + 95.0, _ORIG_N + 95.0)
    )

    def _bygg(ruta: Ruta, ut_rot: Path) -> Path:
        return bygg_ruta(
            ut_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, [], upplosning_m=ruta.upplosning_m
        )

    for bad_ver in ("v99", "ogiltig"):
        konfig = StadsbatchKonfig(
            kommun_id="goteborg",
            geografi_id="goteborg-centrum",
            version="v6",
            geo_rot=geo_rot,
            enhet="cpu",
            rutstorlek_m=100.0,
            upplosning_m=5.0,
            azimutriktningar=16,
            hojd_max_m=15.0,
            h_min_grader=10.0,
            dagsljus_cell_m=5.0,
            omrade_fil=omrade_fil,
            kommun_rot=REPO_ROT,
            horisont_fran_version=bad_ver,
        )
        with pytest.raises(StadsbatchFel):
            kor_stadsbatch(konfig, objektlagring=lagring, k1_rutbyggare=_bygg, skriv=lambda _: None)


@pytest.mark.tier2
@pytest.mark.feature("F4")
@pytest.mark.target_milestone("M1")
def test_f4_t2_andrad_byggnader_gpkg_invaliderar_horisont_carry_over(tmp_path: Path) -> None:
    """F4 T2: Ändrad `byggnader.gpkg` på en ruta måste ogiltigförklara horisont-carry-over."""
    from dagsljus.exempelkvarter import bygg_ruta, rektangel
    from geografi.stadsbatch import StadsbatchKonfig, kor_stadsbatch

    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    omrade_fil = _skriv_stadsbatch_omrade_fil(
        tmp_path, (_ORIG_E + 5.0, _ORIG_N + 5.0, _ORIG_E + 95.0, _ORIG_N + 95.0)
    )
    ruta = Ruta(_ORIG_E, _ORIG_N, 100.0, overlapp_m=0.0, upplosning_m=5.0)
    hus_v5 = [
        rektangel(
            ruta.e_min_m + 20.0,
            ruta.e_min_m + 35.0,
            ruta.n_min_m + 20.0,
            ruta.n_min_m + 35.0,
            12.0,
            "h1",
        )
    ]
    hus_v6 = [
        *hus_v5,
        rektangel(
            ruta.e_min_m + 55.0,
            ruta.e_min_m + 75.0,
            ruta.n_min_m + 55.0,
            ruta.n_min_m + 75.0,
            24.0,
            "h2",
        ),
    ]
    k1_v5_rot = tmp_path / "k1_v5"
    bygg_ruta(
        k1_v5_rot,
        ruta.e_min_m,
        ruta.n_min_m,
        ruta.storlek_m,
        hus_v5,
        upplosning_m=ruta.upplosning_m,
    )
    k1_v6_rot = tmp_path / "k1_v6"
    bygg_ruta(
        k1_v6_rot,
        ruta.e_min_m,
        ruta.n_min_m,
        ruta.storlek_m,
        hus_v6,
        upplosning_m=ruta.upplosning_m,
    )

    bas_kw: dict[str, Any] = dict(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        omrade_fil=omrade_fil,
        kommun_rot=REPO_ROT,
    )
    r_v5 = kor_stadsbatch(
        StadsbatchKonfig(**bas_kw, version="v5", k1_kalla_rot=k1_v5_rot),
        objektlagring=lagring,
        skriv=lambda _: None,
    )
    v5_hor_sha = r_v5.rutor[0].horisont_sha256

    r_v6 = kor_stadsbatch(
        StadsbatchKonfig(
            **bas_kw, version="v6", k1_kalla_rot=k1_v6_rot, horisont_fran_version="v5"
        ),
        objektlagring=lagring,
        skriv=lambda _: None,
    )
    assert r_v6.horisont_byggda == r_v6.antal_rutor
    assert r_v6.rutor[0].horisont_sha256 != v5_hor_sha
