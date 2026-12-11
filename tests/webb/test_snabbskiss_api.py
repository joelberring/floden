# ruff: noqa: E501, F811
"""Tester för K51 snabbskiss-API (`GET /api/kartverktyg/<projekt>/snabbskiss/dagsljus`)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio

from benchmark.provfall import fran_b64
from dagsljus.floden_losare import (
    _mosaik,
    _radie_m,
    _solpositioner_per_datum,
)
from dagsljus.ruta import bygg_mosaik, fonster_koordinater, mitt_3011
from dagsljus.solposition import lat_lon_fran_3011
from floden_mcp.oppenhet import Oppenhet, OppenhetNekad
from karna.analyslosare import LosarKontext, hamta_losare
from karna.korplan import _inom_fokus
from karna.rutscenario import Ruta, materialisera_scenario
from tests.kommuner.test_skapa import geo  # noqa: F401
from tests.konto.conftest import miljo  # noqa: F401
from tests.webb.conftest import Demo, demo  # noqa: F401
from tests.webb.test_kartverktyg import Kv
from tests.webb.test_skapa_projekt import BO, Varld, skapa, v  # noqa: F401
from webb import snabbskiss
from webb.api import FlodenApiApp
from webb.projektkalla import projekt_oppenhet

P = "/api/kartverktyg/demokvarteret"


def _hus(
    x0: float,
    y0: float,
    b: float = 12.0,
    d: float = 10.0,
    hojd: float = 25.0,
    aid: str = "nytt-hus-1",
) -> dict[str, Any]:
    return {
        "typ": "byggnad_ny",
        "andring_id": aid,
        "geometri": {
            "type": "Polygon",
            "coordinates": [[[x0, y0], [x0 + b, y0], [x0 + b, y0 + d], [x0, y0 + d], [x0, y0]]],
        },
        "egenskaper": {"hojd_m": hojd},
    }


def _byggnad_bort(byggnad: dict[str, Any], aid: str = "riven-1") -> dict[str, Any]:
    return {
        "typ": "byggnad_bort",
        "andring_id": aid,
        "geometri": None,
        "egenskaper": {"byggnads_id": byggnad["id"]},
    }


def test_demokvarteret_k51_bitidentisk_f32(demo: Any, tmp_path: Path) -> None:
    snabbskiss.rensa_snabbskiss_cache()
    kv = Kv(demo, tmp_path)
    st, _, raw = kv.anrop("GET", f"{P}/snabbskiss/dagsljus")
    assert st == 200, raw.decode("utf-8", errors="replace")
    d = json.loads(raw)

    assert d["format"] == "floden-snabbskiss-dagsljus/v1"
    assert d["projekt"] == "demokvarteret"
    assert d["scenario"] == "nulage"
    assert d["analys"] == "sol"
    assert d["markning"] == snabbskiss.MARKNING
    assert d["berakningsplats"] == "klient_webgpu_f32"
    assert d["verifierad_f64"] is False
    assert d["dataklass"] == "oppet"
    assert isinstance(d["kodversion"], str) and d["kodversion"]

    z_f32 = fran_b64(d["z_m"])
    terr_f32 = fran_b64(d["terrang_m"])
    sol_h_f32 = fran_b64(d["sol_hojd_rad"])
    sol_az_f32 = fran_b64(d["sol_azimut_rad"])

    assert z_f32.dtype == np.dtype("<f4")
    assert z_f32.shape == (d["ny"], d["nx"])
    r0, r1, c0, c1 = d["fonster"]
    assert terr_f32.dtype == np.dtype("<f4")
    assert terr_f32.shape == (r1 - r0, c1 - c0)

    kalla = kv.app.kartverktyg.kalla("demokvarteret")
    mall = kalla.mallar["dagsljus"]
    analys = next(a for a in mall.fraga.analyser if a.id == "sol")
    losare = hamta_losare(analys.losare)
    par = losare.validera_parametrar(analys.parametrar)
    cell_m = float(par["cellstorlek_m"])

    assert d["cell_m"] == pytest.approx(cell_m)
    assert d["rmax_celler"] == pytest.approx(_radie_m(par) / cell_m)
    assert d["n_riktningar"] == int(par["azimutriktningar"])
    assert d["datum"] == list(par["datum"])
    assert d["steg_h"] == pytest.approx(float(par["steg_min"]) / 60.0 / len(par["datum"]))

    # Solbana exakt i <f4
    e_mitt, n_mitt = mitt_3011(
        (d["vast_m"] + c0 * cell_m, d["nord_m"] - r0 * cell_m),
        (r1 - r0, c1 - c0),
        cell_m,
    )
    lat, lon = lat_lon_fran_3011(e_mitt, n_mitt)
    per_dag = _solpositioner_per_datum(
        list(par["datum"]),
        lat,
        lon,
        float(par["steg_min"]),
        refraktion=bool(par["refraktion"]),
        start_timme=float(par.get("start_timme", 0.0)),
        slut_timme=float(par.get("slut_timme", 24.0)),
    )
    ref_h = np.asarray(np.concatenate([h for h, _ in per_dag]), dtype="<f4")
    ref_az = np.asarray(np.concatenate([a for _, a in per_dag]), dtype="<f4")
    assert sol_h_f32.tobytes() == ref_h.tobytes()
    assert sol_az_f32.tobytes() == ref_az.tobytes()

    # Jämför höjdmatrisen bit-identiskt i <f4 mot dagsljus.floden_losare._mosaik
    # för varje fokusruta i demokvarteret.
    scen_obj = materialisera_scenario(mall.fraga.scenarier[mall.fore_id], kv.app.fragor.cache())
    radie = float(losare.paverkansradie_m(par) or 0.0)
    fokus_rutor = [r for r in scen_obj.rutor if _inom_fokus(r, analys.fokus)]
    assert len(fokus_rutor) == 9

    for fr in fokus_rutor:
        grannar = scen_obj.grannar(fr, radie)
        kontext = LosarKontext(
            utmapp=tmp_path,
            scenario=scen_obj,
            parametrar=par,
            indata={},
            beroenden={},
            ruta=fr,
            grannar=grannar,
            fokus=analys.fokus,
        )
        mos_ref = _mosaik(kontext)
        ref_z = np.asarray(mos_ref.falt.z_m, dtype="<f4")

        dc = round((mos_ref.falt.x_min_m - d["vast_m"]) / cell_m)
        dr = round((d["nord_m"] - mos_ref.falt.y_max_m) / cell_m)
        # Jämför överlappet mellan K51-mosaiken och lösarens rut-mosaik: måste vara exakt bit-identiskt.
        kr0 = max(0, dr)
        kr1 = min(d["ny"], dr + ref_z.shape[0])
        kc0 = max(0, dc)
        kc1 = min(d["nx"], dc + ref_z.shape[1])
        assert z_f32[kr0:kr1, kc0:kc1].tobytes() == ref_z[kr0 - dr : kr1 - dr, kc0 - dc : kc1 - dc].tobytes()

        assert mos_ref.falt.terrang_z_m is not None
        rr0, rr1, rc0, rc1 = mos_ref.fonster
        fx_m, fy_m = fonster_koordinater(mos_ref)
        tr = round((d["nord_m"] - fy_m) / cell_m) - r0
        tc = round((fx_m - d["vast_m"]) / cell_m) - c0
        assert (
            terr_f32[tr : tr + (rr1 - rr0), tc : tc + (rc1 - rc0)].tobytes()
            == np.asarray(mos_ref.falt.terrang_z_m[rr0:rr1, rc0:rc1], dtype="<f4").tobytes()
        )


def test_demokvarteret_sparat_scenario_och_byggnad_bort(demo: Any, tmp_path: Path) -> None:
    snabbskiss.rensa_snabbskiss_cache()
    kv = Kv(demo, tmp_path)
    st, _, raw_info = kv.anrop("GET", P)
    assert st == 200
    info = json.loads(raw_info)
    fx0, fy0, fx1, fy1 = info["fokus"]

    def _i_fokus(b: dict[str, Any]) -> tuple[float, float] | None:
        pts = b["ring"]
        mx = sum(p[0] for p in pts) / len(pts)
        my = sum(p[1] for p in pts) / len(pts)
        if fx0 + 2.0 <= mx <= fx1 - 2.0 and fy0 + 2.0 <= my <= fy1 - 2.0:
            return (mx, my)
        return None

    byggnad, (mx_bort, my_bort) = next(
        (b, p) for b in info["byggnader"] if (p := _i_fokus(b)) is not None
    )

    st_bas, _, raw_bas = kv.anrop("GET", f"{P}/snabbskiss/dagsljus?scenario=nulage&analys=sol")
    assert st_bas == 200
    d_bas = json.loads(raw_bas)
    z_bas = fran_b64(d_bas["z_m"])
    terr_bas = fran_b64(d_bas["terrang_m"])

    nytt_hus = _hus(fx0 + 20.0, fy0 + 20.0, b=14.0, d=12.0, hojd=28.0)
    andringar = [nytt_hus, _byggnad_bort(byggnad)]
    st_spara, _, raw_sp = kv.anrop(
        "POST",
        f"{P}/scenarier",
        {"namn": "Skiss test", "andringar": andringar},
    )
    assert st_spara == 200, raw_sp.decode("utf-8", errors="replace")
    slug = json.loads(raw_sp)["slug"]

    st_efter, _, raw_efter = kv.anrop(
        "GET",
        f"{P}/snabbskiss/dagsljus?scenario={slug}&analys=soltimmar_mark",
    )
    assert st_efter == 200, raw_efter.decode("utf-8", errors="replace")
    d_efter = json.loads(raw_efter)
    assert d_efter["scenario"] == slug
    assert d_efter["analys"] == "sol"

    z_efter = fran_b64(d_efter["z_m"])
    terr_efter = fran_b64(d_efter["terrang_m"])
    assert terr_efter.tobytes() == terr_bas.tobytes()

    cell_m = float(d_efter["cell_m"])
    r0, r1, c0, c1 = d_efter["fonster"]
    col_ny = int((fx0 + 26.0 - d_efter["vast_m"]) / cell_m)
    rad_ny = int((d_efter["nord_m"] - (fy0 + 26.0)) / cell_m)
    assert r0 <= rad_ny < r1 and c0 <= col_ny < c1
    assert z_efter[rad_ny, col_ny] >= terr_efter[rad_ny - r0, col_ny - c0] + 27.5

    # På den rivna byggnadens punkt inom fokus återställs markhöjden mot terrang_m.
    col_bort = int((mx_bort - d_efter["vast_m"]) / cell_m)
    rad_bort = int((d_efter["nord_m"] - my_bort) / cell_m)
    assert r0 <= rad_bort < r1 and c0 <= col_bort < c1
    assert z_bas[rad_bort, col_bort] > terr_efter[rad_bort - r0, col_bort - c0] + 2.0
    assert z_efter[rad_bort, col_bort] == pytest.approx(
        terr_efter[rad_bort - r0, col_bort - c0],
        abs=0.5,
    )


def test_geografi_behorighet_oppet_och_stangt_samt_k38(v: Varld) -> None:
    snabbskiss.rensa_snabbskiss_cache()
    # 1. Stängt geografi-projekt (Lantmäteriets härledda data = oppen=False -> internt)
    st, sk = skapa(v, "anna", "Haga stangt", v.inre(marginal=10, storlek=60))
    assert st == 201, sk
    pid_stangt = sk["projekt_id"]

    # Bjud in Bo som enbart `lasare` och logga in honom på nytt så rollen tillämpas.
    v.reg.bjud_in(v.konton["anna"], pid_stangt, "bo@example.test", "lasare")
    bo_w = v.miljo.webblasare()
    assert bo_w.logga_in(v.miljo.idp, BO)[0] == 302
    v.webb["bo"] = bo_w

    # Behörighetsordning:
    # - oinloggad -> 401
    assert v.http(None, "GET", f"/api/kartverktyg/{pid_stangt}/snabbskiss/dagsljus")[0] == 401
    # - inloggad + okänt projekt -> 404 (före 403!)
    assert v.http("anna", "GET", "/api/kartverktyg/okant-projekt-xyz/snabbskiss/dagsljus")[0] == 404
    # - inloggad utan roll i projektet -> 403
    assert v.http("di", "GET", f"/api/kartverktyg/{pid_stangt}/snabbskiss/dagsljus")[0] == 403

    # - inloggad med roll `lasare` på STÄNGT projekt -> 200
    st_bo, d_stangt = v.http("bo", "GET", f"/api/kartverktyg/{pid_stangt}/snabbskiss/dagsljus")
    assert st_bo == 200, d_stangt
    assert d_stangt["format"] == "floden-snabbskiss-dagsljus/v1"
    assert d_stangt["dataklass"] == "internt"
    assert d_stangt["berakningsplats"] == "klient_webgpu_f32"
    assert d_stangt["verifierad_f64"] is False
    z_st = fran_b64(d_stangt["z_m"])
    assert z_st.shape == (d_stangt["ny"], d_stangt["nx"])
    assert "terrang_m" in d_stangt

    # Okänt scenario / okänd eller ostödd analys -> 404
    assert v.http("bo", "GET", f"/api/kartverktyg/{pid_stangt}/snabbskiss/dagsljus?scenario=finns_inte")[0] == 404
    assert v.http("bo", "GET", f"/api/kartverktyg/{pid_stangt}/snabbskiss/dagsljus?analys=vsc")[0] == 404
    assert v.http("bo", "GET", f"/api/kartverktyg/{pid_stangt}/snabbskiss/dagsljus?analys=okand")[0] == 404

    # K38-invariant: projektmappens oppenhet.toml och MCP:s Oppenhet vägrar fortfarande stängt projekt!
    kalla_stangt = v.app.kartverktyg.kalla(pid_stangt)
    assert kalla_stangt.mapp is not None
    assert projekt_oppenhet(kalla_stangt.mapp)[0] is False
    with pytest.raises(OppenhetNekad):
        Oppenhet(v.rot).kontrollera_sokvag(kalla_stangt.mapp)

    # 2. Öppet geografi-projekt (oppen=true, CC0-1.0 -> dataklass="oppet")
    st2, sk2 = skapa(v, "anna", "Haga oppet", v.inre(marginal=15, storlek=50))
    assert st2 == 201, sk2
    pid_oppet = sk2["projekt_id"]
    kalla_oppet = v.app.kartverktyg.kalla(pid_oppet)
    assert kalla_oppet.mapp is not None
    (kalla_oppet.mapp / "oppenhet.toml").write_text(
        'oppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    st_anna, d_oppet = v.http("anna", "GET", f"/api/kartverktyg/{pid_oppet}/snabbskiss/dagsljus")
    assert st_anna == 200, d_oppet
    assert d_oppet["dataklass"] == "oppet"


def test_storlekssparr_422_och_lru_cache(
    demo: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snabbskiss.rensa_snabbskiss_cache()
    kv = Kv(demo, tmp_path)

    # Normal gräns -> 200 och cacheträff på andra anropet
    st1, _, raw1 = kv.anrop("GET", f"{P}/snabbskiss/dagsljus")
    assert st1 == 200
    st2, _, raw2 = kv.anrop("GET", f"{P}/snabbskiss/dagsljus")
    assert st2 == 200 and raw1 == raw2
    assert len(snabbskiss._LRU_CACHE) == 1

    # Sänkt eller ogiltig FLODEN_MAX_DAGSLJUS_CELLER måste stoppa med HTTP 422 (CX23) även efter tidigare träff
    monkeypatch.setenv("FLODEN_MAX_DAGSLJUS_CELLER", "1000")
    st_422, _, raw_422 = kv.anrop("GET", f"{P}/snabbskiss/dagsljus")
    assert st_422 == 422, raw_422.decode("utf-8", errors="replace")
    assert json.loads(raw_422)["status"] == 422

    monkeypatch.setenv("FLODEN_MAX_DAGSLJUS_CELLER", "-5")
    st_neg, _, raw_neg = kv.anrop("GET", f"{P}/snabbskiss/dagsljus")
    assert st_neg == 422, raw_neg.decode("utf-8", errors="replace")
    assert json.loads(raw_neg)["status"] == 422

    # Trasigt sparat scenario (RitatFel i _k9_per_bas) ska ge HTTP 422, inte 500
    monkeypatch.delenv("FLODEN_MAX_DAGSLJUS_CELLER", raising=False)
    scen_mapp = kv.app.kartverktyg._scenariomapp("demokvarteret")
    scen_mapp.mkdir(parents=True, exist_ok=True)
    (scen_mapp / "trasig-k9.json").write_text(
        json.dumps(
            {
                "format": "floden-kartverktyg/v1",
                "namn": "Trasig K9",
                "andringar": [
                    {
                        "typ": "byggnad_ny",
                        "andring_id": "bad-1",
                        "geometri": {"type": "Polygon", "coordinates": [[[0.0, 0.0]]]},
                        "egenskaper": {"hojd_m": 10.0},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    st_trasig, _, raw_trasig = kv.anrop("GET", f"{P}/snabbskiss/dagsljus?scenario=trasig-k9")
    assert st_trasig == 422, raw_trasig.decode("utf-8", errors="replace")
    assert json.loads(raw_trasig)["status"] == 422

    # Begränsad LRU-cache överstiger aldrig MAX_CACHE_POSTER (2)
    st_f, _, _ = kv.anrop("GET", f"{P}/snabbskiss/dagsljus?scenario=fore")
    assert st_f == 200
    st_s, _, raw_sp = kv.anrop("POST", f"{P}/scenarier", {"namn": "Cache 3", "andringar": []})
    assert st_s == 200
    slug = json.loads(raw_sp)["slug"]
    st_3, _, _ = kv.anrop("GET", f"{P}/snabbskiss/dagsljus?scenario={slug}")
    assert st_3 == 200
    assert len(snabbskiss._LRU_CACHE) <= snabbskiss.MAX_CACHE_POSTER


def test_soltimmar_sammanhangande_och_flerruts_omsampling_max(
    demo: Demo,
    tmp_path: Path,
) -> None:
    snabbskiss.rensa_snabbskiss_cache()
    fragor_kopia = tmp_path / "fragor_kopia"
    fragor_kopia.mkdir()
    data_mapp = tmp_path / "data"
    data_mapp.mkdir()

    REPO = Path(__file__).resolve().parents[2]
    dag_fil = demo.fragor / "demo_dagsljus.toml"
    if not dag_fil.is_file():
        dag_fil = next(demo.fragor.glob("*dagsljus*.toml"))
    for p in demo.fragor.glob("*.toml"):
        shutil.copy2(p, fragor_kopia / p.name)

    kv_bas_rot = tmp_path / "kv_bas"
    kv_bas_rot.mkdir()
    kv_bas = Kv(demo, kv_bas_rot)
    kalla = kv_bas.app.kartverktyg.kalla("demokvarteret")
    mall = kalla.mallar["dagsljus"]
    fx0, fy0, fx1, fy1 = mall.fraga.analyser[0].fokus or (151200.0, 6580200.0, 151500.0, 6580500.0)
    bas_text = (fragor_kopia / dag_fil.name).read_text(encoding="utf-8")
    # Skriv absolut bas- och k9-sökväg så kopian hittar demovärldens data, och lägg till sammanhängande soltimmar.
    linjer = []
    for rad in bas_text.splitlines():
        if rad.startswith(("bas = ", "k9 = ")):
            nyckel, _, resten = rad.partition(" = ")
            if nyckel == "bas":
                linjer.append(f'bas = "{mall.bas.as_posix()}"')
            else:
                # Hoppa över extra scenarier med relativa k9-sökvägar om de pekar relativt demo.fragor
                varde = json.loads(resten)
                abs_k9 = [(demo.fragor / x).resolve().as_posix() for x in varde]
                linjer.append(f"k9 = {json.dumps(abs_k9)}")
        else:
            linjer.append(rad)
    linjer.append(
        f'\n[[analyser]]\nid = "sol_sammanhangande"\nlosare = "dagsljus.soltimmar_sammanhangande"\n'
        f"fokus = [{fx0:g}, {fy0:g}, {fx1:g}, {fy1:g}]\n"
        f'parametrar = {{ datum = ["2026-03-20"], steg_min = 10, azimutriktningar = 32, '
        f"cellstorlek_m = 2.0, hojd_max_m = 30.0, h_min_grader = 10.0 }}\n"
    )
    (fragor_kopia / dag_fil.name).write_text("\n".join(linjer), encoding="utf-8")

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[fragor_kopia],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
        datamappar=[data_mapp],
        tillat_loopback_underlag=True,
    )
    app.fragor.demomapp = demo.varld

    st_samm, _, raw_samm = app.hantera_http(
        "GET",
        f"{P}/snabbskiss/dagsljus?analys=soltimmar_sammanhangande",
        {},
        lambda: b"",
    )
    assert st_samm == 200, raw_samm.decode("utf-8", errors="replace")
    d_samm = json.loads(raw_samm)
    assert d_samm["analys"] == "sol_sammanhangande"
    assert d_samm["cell_m"] == 2.0
    assert fran_b64(d_samm["sol_hojd_rad"]).size > 0

    # Flerruts terrang_m med omsampling="max" måste matcha dagsljus.ruta.bygg_mosaik(..., "max")
    # och skilja sig från "medel" när delceller i terrang.tif varierar.
    scen_obj = materialisera_scenario(mall.fraga.scenarier[mall.fore_id], app.fragor.cache())
    kopia_rutor: list[Ruta] = []
    for idx, r in enumerate(scen_obj.rutor[:2]):
        rmapp = tmp_path / "rutor_max" / r.mapp.name
        shutil.copytree(r.mapp, rmapp)
        tfil = rmapp / "terrang.tif"
        with rasterio.open(tfil, "r+") as ds:
            arr = ds.read(1).astype(np.float32)
            arr[::2, ::2] += 6.0
            ds.write(arr, 1)
        kopia_rutor.append(
            Ruta(
                ruta_id=r.ruta_id,
                mapp=rmapp,
                x_min=r.x_min,
                y_min=r.y_min,
                x_max=r.x_max,
                y_max=r.y_max,
                hash=f"{r.hash}-max-{idx}",
            )
        )

    cell_dubbel = 2.0 * float(mall.fraga.analyser[0].parametrar.get("cellstorlek_m", 2.0))
    plan_max = snabbskiss._planera_flerruts_mosaik(
        tuple(kopia_rutor),
        (),
        cell_m=cell_dubbel,
        radie_m=20.0,
    )
    mos_max = snabbskiss._bygg_flerruts_mosaik(
        plan_max,
        cell_dubbel,
        "max",
        vegetation=False,
        nan_policy="maskera",
    )
    mos_medel = snabbskiss._bygg_flerruts_mosaik(
        plan_max,
        cell_dubbel,
        "medel",
        vegetation=False,
        nan_policy="maskera",
    )
    mos_ref_0 = bygg_mosaik(
        kopia_rutor[0].mapp,
        (kopia_rutor[1].mapp,),
        cell_dubbel,
        "max",
        vegetation=False,
        radie_m=20.0,
    )
    assert mos_max.falt.terrang_z_m is not None
    assert mos_medel.falt.terrang_z_m is not None
    assert mos_ref_0.falt.terrang_z_m is not None
    assert not np.array_equal(mos_max.falt.terrang_z_m, mos_medel.falt.terrang_z_m)
    rr0, rr1, rc0, rc1 = mos_ref_0.fonster
    ref_t = np.asarray(mos_ref_0.falt.terrang_z_m[rr0:rr1, rc0:rc1], dtype="<f4")
    # Första rutan i flerrutsmosaiken har identisk <f4 terrang_m som bygg_mosaik(..., "max")
    r_w = rr1 - rr0
    c_w = rc1 - rc0
    pl0 = next(p for p in plan_max.placeringar if p.mapp == kopia_rutor[0].mapp)
    skiss_t = np.asarray(
        mos_max.falt.terrang_z_m[pl0.dst_r0 : pl0.dst_r0 + r_w, pl0.dst_c0 : pl0.dst_c0 + c_w],
        dtype="<f4",
    )
    assert skiss_t.tobytes() == ref_t.tobytes()
