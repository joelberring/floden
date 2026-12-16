# ruff: noqa: F811
"""Webb-API för 3D-modeller (`webb.modell3d_api`): uppladdning, lagerroller, import och RBAC."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import Point, Polygon

from lapp.cad_bim import K50Byggnad, exportera_3d_glb, importera_gpkg_till_k50
from lapp.modell3d import roll_for_lager
from tests.konto.conftest import Miljo
from tests.konto.conftest import miljo as konto_miljo  # noqa: F401
from tests.webb.test_cad_buller_api import E0, N0, _SyntetiskGeoV8
from webb.asgi import FlodenAsgiApp
from webb.modell3d_api import (
    FLODEN_MAX_3D_IMPORT_MB_ENV,
    UPPLADDNING_MAX_ALDER_S,
    ar_3d_uppladdning,
    lagerregler_fran_val,
    max_3d_import_bytes,
)


def _glb(tmp_path: Path, *, georef: bool = True) -> bytes:
    hus = K50Byggnad(
        "hus",
        Polygon([(E0 + 10, N0 + 10), (E0 + 30, N0 + 10), (E0 + 30, N0 + 22), (E0 + 10, N0 + 22)]),
        15.0,
        10.0,
    )
    hojd = np.full((40, 40), 10.0, dtype=np.float32)
    fil = tmp_path / "modell.glb"
    exportera_3d_glb(
        fil, hojd_raster_m=hojd, transform=(1.0, 0.0, E0, 0.0, -1.0, N0 + 40.0), byggnader=[hus]
    )
    data = fil.read_bytes()
    if georef:
        return data
    # Ta bort georeferensen ur asset.extras (JSON-delen får samma längd med blanksteg).
    langd = int.from_bytes(data[12:16], "little")
    dok = json.loads(data[20 : 20 + langd])
    dok["asset"].pop("extras", None)
    ny = json.dumps(dok).encode().ljust(langd, b" ")
    return data[:20] + ny + data[20 + langd :]


def test_lagerregler_exakta_och_barn_fore_foralder() -> None:
    regler = lagerregler_fran_val(
        {"Byggnader": "byggnad", "Byggnader::Fönster": "ignorera", "Träd [gamla]*": "trad"}
    )
    assert roll_for_lager("Byggnader::Fönster", regler) == "ignorera"
    assert roll_for_lager("Byggnader", regler) == "byggnad"
    assert roll_for_lager("Byggnader::Tak", regler) == "byggnad"  # förälderns roll via nivån
    assert roll_for_lager("Träd [gamla]*", regler) == "trad"
    assert roll_for_lager("Träd g", regler) is None  # inga glob-tecken släpps igenom


def test_storleksgrans_och_tunga_sokvagar(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ar_3d_uppladdning("POST", "/api/projekt/p1/cad/3d/las?filnamn=a.glb")
    assert not ar_3d_uppladdning("POST", "/api/projekt/p1/cad/3d/importera")
    assert not ar_3d_uppladdning("POST", "/api/projekt/p1/cad/importera")
    assert max_3d_import_bytes() == 300 * 1024 * 1024
    monkeypatch.setenv(FLODEN_MAX_3D_IMPORT_MB_ENV, "1")
    assert max_3d_import_bytes() == 1024 * 1024
    assert FlodenAsgiApp._ar_tung_berakning("POST", "/api/projekt/p1/cad/3d/las")
    assert FlodenAsgiApp._ar_tung_berakning("POST", "/api/projekt/p1/cad/3d/importera")
    assert not FlodenAsgiApp._ar_tung_berakning("GET", "/api/projekt/p1/cad/3d/a/modell.gpkg")


def test_asgi_slapper_igenom_stor_3d_men_inte_annat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLODEN_MAX_3D_IMPORT_MB_ENV, "2")
    asgi = FlodenAsgiApp.__new__(FlodenAsgiApp)
    asgi.max_kropp_bytes = 1024 * 1024
    kropp = b"x" * (1536 * 1024)

    async def las(grans: int | None) -> tuple[object, object, object]:
        delar = [kropp]

        async def receive() -> dict[str, object]:
            return {"type": "http.request", "body": delar.pop() if delar else b""}

        return await asgi._las_kropp(receive, {"content-length": str(len(kropp))}, grans)

    _, status, _ = asyncio.run(las(None))
    assert status == 413
    ok, status, _ = asyncio.run(las(max_3d_import_bytes()))
    assert status is None and ok == kropp


def test_3d_import_i_tva_steg_rbac_och_resultatfiler(tmp_path: Path, konto_miljo: Miljo) -> None:
    geo = _SyntetiskGeoV8(tmp_path, konto_miljo)
    pid = geo.projekt_id
    las_url = f"/api/projekt/{pid}/cad/3d/las?filnamn=modell.glb"
    imp_url = f"/api/projekt/{pid}/cad/3d/importera"
    glb = _glb(tmp_path)

    # RBAC: oinloggad 401, läsare 403, utomstående 403.
    assert geo.http_raw(None, "POST", las_url, glb)[0] == 401
    assert geo.http("bo", "POST", las_url, glb)[0] == 403
    assert geo.http("di", "POST", las_url, glb)[0] == 403
    st, fel = geo.http("anna", "POST", f"/api/projekt/{pid}/cad/3d/las?filnamn=a.dwg", glb)
    assert st == 400 and ".3dm" in fel["fel"]
    st, fel = geo.http("anna", "POST", las_url, b"inte en glb")
    assert st == 400 and "kan inte läsas" in fel["fel"]

    # Steg 1: lagren listas med förslag; inget översätts.
    st, las = geo.http("anna", "POST", las_url, glb)
    assert st == 200, las
    assert las["format"] == "floden-import3d-las/v1"
    assert las["filtyp"] == "glb"
    assert las["georeferens"]["kalla"] == "fil (asset.extras)"
    namn = {lag["namn"]: lag for lag in las["lager"]}
    assert set(namn) == {"terrang", "byggnader"}
    assert namn["terrang"]["forslag"] == "terrang"
    upp_id = las["uppladdning_id"]

    # Fel i steg 2 ger 400/404 och inga tysta förval.
    st, fel = geo.http("anna", "POST", imp_url, {"uppladdning_id": upp_id})
    assert st == 400 and "roller" in fel["fel"]
    alla_ign = {
        "uppladdning_id": upp_id,
        "roller": {"terrang": "ignorera", "byggnader": "ignorera"},
    }
    st, fel = geo.http("anna", "POST", imp_url, alla_ign)
    assert st == 400 and "ignorera" in fel["fel"]
    st, fel = geo.http(
        "anna", "POST", imp_url, {"uppladdning_id": "0" * 16, "roller": {"a": "trad"}}
    )
    assert st == 404
    assert geo.http("bo", "POST", imp_url, {"uppladdning_id": upp_id})[0] == 403

    # Steg 2: filens georeferens, hus till ritlagret, terräng och modell att hämta.
    kropp = {
        "uppladdning_id": upp_id,
        "roller": {"terrang": "terrang", "byggnader": "byggnad"},
        "georeferens": {"lage": "fil"},
        "upplosning_m": 1.0,
    }
    st, svar = geo.http("anna", "POST", imp_url, kropp)
    assert st == 200, svar
    assert svar["format"] == "floden-cad-import/v1"
    assert svar["antal_per_typ"]["byggnader"] == 1
    hus = [f for f in svar["features"] if f["properties"]["roll"] == "byggnad"]
    assert hus[0]["properties"]["byggnadshojd_m"] == pytest.approx(15.0, abs=1e-3)
    assert hus[0]["properties"]["z_bas_rh2000_m"] == pytest.approx(10.0, abs=1e-3)
    rapport = svar["import3d"]
    assert rapport["terrang"]["upplosning_m"] == 1.0
    assert set(rapport["nedladdningar"]) == {"gpkg", "terrang"}

    st, h, gpkg = geo.http_raw("bo", "GET", rapport["nedladdningar"]["gpkg"])
    assert st == 200 and "modell-modell.gpkg" in h["content-disposition"]
    ut = tmp_path / "hamtad.gpkg"
    ut.write_bytes(gpkg)
    assert len(importera_gpkg_till_k50(ut).byggnader) == 1
    st, _, tif = geo.http_raw("anna", "GET", rapport["nedladdningar"]["terrang"])
    assert st == 200 and tif[:2] in (b"II", b"MM")
    assert geo.http_raw("di", "GET", rapport["nedladdningar"]["terrang"])[0] == 403
    st, _ = geo.http("anna", "GET", f"/api/projekt/{pid}/cad/3d/{upp_id}/meta.json")
    assert st == 404


def test_3d_import_origo_och_kontrollpunkter(tmp_path: Path, konto_miljo: Miljo) -> None:
    geo = _SyntetiskGeoV8(tmp_path, konto_miljo)
    pid = geo.projekt_id
    glb = _glb(tmp_path, georef=False)
    st, las = geo.http("anna", "POST", f"/api/projekt/{pid}/cad/3d/las?filnamn=m.glb", glb)
    assert st == 200 and las["georeferens"] is None
    roller = {"terrang": "terrang", "byggnader": "byggnad"}
    imp_url = f"/api/projekt/{pid}/cad/3d/importera"
    bas = {"uppladdning_id": las["uppladdning_id"], "roller": roller}

    st, fel = geo.http("anna", "POST", imp_url, {**bas, "georeferens": {"lage": "fil"}})
    assert st == 400 and "georeferens" in fel["fel"]

    # Exporten centrerar modellen kring ett origo; ett angivet origo flyttar den dit.
    st, svar = geo.http(
        "anna",
        "POST",
        imp_url,
        {**bas, "georeferens": {"lage": "angiven", "ursprung_e_m": 1000, "ursprung_n_m": 2000}},
    )
    assert st == 200, svar
    assert svar["import3d"]["georeferens"]["kalla"] == "angiven"
    assert svar["import3d"]["georeferens"]["ursprung_z_m"] == 0.0

    # Kontrollpunkter kräver träd i modellen (här finns inga) och en Z.
    pkt = gpd.GeoDataFrame(geometry=[Point(E0, N0)], crs="EPSG:3011")
    kp_fil = tmp_path / "kp.gpkg"
    pkt.to_file(kp_fil, driver="GPKG")
    kp = {"filnamn": "kp.gpkg", "innehall_base64": base64.b64encode(kp_fil.read_bytes()).decode()}
    st, fel = geo.http(
        "anna",
        "POST",
        imp_url,
        {**bas, "georeferens": {"lage": "kontrollpunkter", "kontrollpunkter": kp}},
    )
    assert st == 400 and "ursprung_z_m" in fel["fel"]
    st, fel = geo.http(
        "anna",
        "POST",
        imp_url,
        {
            **bas,
            "georeferens": {"lage": "kontrollpunkter", "ursprung_z_m": 0, "kontrollpunkter": kp},
        },
    )
    assert st == 400 and "inga träd" in fel["fel"]


def test_gamla_uppladdningar_stadas(tmp_path: Path, konto_miljo: Miljo) -> None:
    geo = _SyntetiskGeoV8(tmp_path, konto_miljo)
    pid = geo.projekt_id
    glb = _glb(tmp_path)
    url = f"/api/projekt/{pid}/cad/3d/las?filnamn=m.glb"
    st, forsta = geo.http("anna", "POST", url, glb)
    assert st == 200
    mapp = next(geo.app._cachemapp_sokvag.glob(f"import3d/*/{forsta['uppladdning_id']}"))
    gammal = time.time() - UPPLADDNING_MAX_ALDER_S - 60
    os.utime(mapp, (gammal, gammal))
    assert geo.http("anna", "POST", url, glb)[0] == 200
    assert not mapp.exists()
    st, fel = geo.http(
        "anna",
        "POST",
        f"/api/projekt/{pid}/cad/3d/importera",
        {"uppladdning_id": forsta["uppladdning_id"], "roller": {"byggnader": "byggnad"}},
    )
    assert st == 404 and "Välj filen igen" in fel["fel"]


def test_3d_terrang_till_forslaget_med_kantkontroll(tmp_path: Path, konto_miljo: Miljo) -> None:
    from karna import ritlager as rl
    from karna.k9_till_k1 import markhojd_till_hojdyta
    from karna.scenario import Andring
    from lapp.hojdraster import avkoda_hojdraster

    geo = _SyntetiskGeoV8(tmp_path, konto_miljo)
    pid = geo.projekt_id
    las_url = f"/api/projekt/{pid}/cad/3d/las?filnamn=m.glb"
    st, las = geo.http("anna", "POST", las_url, _glb(tmp_path))
    assert st == 200, las
    upp_id = las["uppladdning_id"]
    terr_url = f"/api/projekt/{pid}/cad/3d/{upp_id}/terrang"

    # Utan import finns ingen terräng; bara byggnader ger heller ingen.
    st, fel = geo.http("anna", "POST", terr_url, {})
    assert st == 404 and "Terräng" in fel["fel"]
    kropp = {
        "uppladdning_id": upp_id,
        "roller": {"terrang": "terrang", "byggnader": "byggnad"},
        "georeferens": {"lage": "fil"},
        "upplosning_m": 1.0,
    }
    assert geo.http("anna", "POST", f"/api/projekt/{pid}/cad/3d/importera", kropp)[0] == 200

    assert geo.http("bo", "POST", terr_url, {})[0] == 403
    st, fel = geo.http("anna", "POST", terr_url, {"skarv_m": 500})
    assert st == 400 and "skarv_m" in fel["fel"]

    # Terrängen (10 m) och projektets mark (10 m) möts utan skillnad vid kanten.
    st, svar = geo.http("anna", "POST", terr_url, {})
    assert st == 200, svar
    assert svar["format"] == "floden-import3d-terrang/v1"
    assert svar["skarv_m"] == 10.0
    assert svar["kant"]["punkter"] >= 10
    assert svar["kant"]["median_m"] == pytest.approx(0.0, abs=0.02)
    f = svar["feature"]
    assert f["properties"]["roll"] == "mark"
    assert f["properties"]["terrang"]["skarv_m"] == 10.0
    z, _ = avkoda_hojdraster(f["properties"]["terrang"])
    assert np.nanmax(np.abs(z - 10.0)) < 0.011

    # Z-justering syns i kantens skillnad; före-värdet står kvar för jämförelse.
    st, svar = geo.http("anna", "POST", terr_url, {"z_justering_m": 0.5, "skarv_m": 4})
    assert st == 200, svar
    assert svar["kant"]["median_m"] == pytest.approx(0.5, abs=0.02)
    assert svar["kant_fore_justering"]["median_m"] == pytest.approx(0.0, abs=0.02)

    # Featuren går som ritad markyta genom K50 -> K9 -> K3.
    doc = {
        "kontrakt": rl.KONTRAKT,
        "objekt": [
            {
                "objekt_id": "terr",
                "lager_id": "mark",
                "geometri": svar["feature"]["geometry"],
                "egenskaper": {"terrang": svar["feature"]["properties"]["terrang"]},
            }
        ],
    }
    k9 = rl.oversatt(rl.kontrollera_dokument(doc)).k9
    assert [a["typ"] for a in k9] == ["markhojd"]
    yta = markhojd_till_hojdyta(Andring.fran_dict(k9[0]))
    assert yta.terrang is not None and yta.terrang["skarv_m"] == 4.0
