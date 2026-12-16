# ruff: noqa: F811
"""Webb-API för vind räknad i webbläsaren (`webb.luft_webgpu_api`, KL3/v1).

Ett litet geografiprojekt med en luftfråga: plan → jobb → uppladdning → körning. Fälten som
laddas upp är påhittade (`tests.luft.klienthjalp`); GPU-kärnan prövas i `tests/luft/`.
"""

from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.utredning import las_fraga
from luft.klientfalt import BERAKNINGSPLATS_KLIENT, KONTRAKT_KL3, bytes_till_jobb, jobbnyckel
from luft.wgpu_lbm import shader_sha256
from tests.konto.conftest import Miljo
from tests.konto.conftest import miljo as konto_miljo  # noqa: F401
from tests.luft.klienthjalp import syntetisk_uppladdning
from tests.webb.test_cad_buller_api import _SyntetiskGeoV8
from webb.luft_webgpu_api import (
    FLODEN_MAX_LUFT_KLIENT_CELLER_ENV,
    ar_klientfalt_uppladdning,
    ar_klientplan,
    max_klientfalt_bytes,
)

FRAGA_ID = "kvarteret-v8-luft"


def _luftfraga(geo: _SyntetiskGeoV8, *, klient: bool = True) -> Path:
    vader = geo.pmapp / "vader.csv"
    with vader.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["tid", "vindriktning_grad", "vindhastighet_m_s"])
        for h in range(48):
            w.writerow([f"2026-01-01T{h % 24:02d}:00", 0.0 if h % 2 == 0 else 180.0, 4.0])
    par = (
        "dx_m = 5.0, riktningar = 2, genomstromningar = 0.3, buffert_uppstroms_m = 20.0, "
        "buffert_nedstroms_m = 40.0, buffert_sidor_m = 20.0"
    )
    if klient:
        mapp = geo.app.kartverktyg.luft_klientfalt_mapp().resolve()
        par += f', backend = "klient", klientfalt = {json.dumps(str(mapp))}'
    fil = geo.pmapp / "fragor" / "luft.toml"
    fil.write_text(
        'kontrakt = "K20/v1"\n'
        f'fraga_id = "{FRAGA_ID}"\n'
        'beskrivning = "Vindkomfort Kvarteret V8"\n\n'
        '[scenarier.bas]\nbas = "../k1_vatten"\n\n'
        '[[analyser]]\nid = "vindkomfort"\nlosare = "luft.vindkomfort"\n'
        f"parametrar = {{ {par} }}\n"
        'indata = { vader = "../vader.csv" }\n',
        encoding="utf-8",
    )
    return fil


def _ref(geo: _SyntetiskGeoV8, fil: Path) -> str:
    for ref, f in geo.app.fragor._fragefiler().items():  # noqa: SLF001
        if f.resolve() == fil.resolve():
            return str(ref)
    raise AssertionError("frågan hittades inte")


def test_sokvagarna_kanns_igen() -> None:
    bas = "/api/projekt/p1/luft/webgpu"
    assert ar_klientfalt_uppladdning("POST", f"{bas}/jobb/{'a' * 64}")
    assert not ar_klientfalt_uppladdning("GET", f"{bas}/jobb/{'a' * 64}")
    assert not ar_klientfalt_uppladdning("POST", f"{bas}/plan")
    assert ar_klientplan("POST", f"{bas}/plan")
    assert not ar_klientplan("POST", "/api/projekt/p1/luft/plan")
    assert max_klientfalt_bytes() > 24 * 1_000_000


def test_plan_jobb_uppladdning_och_korning(tmp_path: Path, konto_miljo: Miljo) -> None:
    geo = _SyntetiskGeoV8(tmp_path, konto_miljo)
    pid = geo.projekt_id
    bas = f"/api/projekt/{pid}/luft/webgpu"
    fil = _luftfraga(geo)
    ref = _ref(geo, fil)

    # Läge och inställning: läsare får läsa, bara utredare ändra, utomstående ingenting.
    assert geo.http_raw(None, "GET", bas)[0] == 401
    assert geo.http("di", "GET", bas)[0] == 403
    st, lage = geo.http("bo", "GET", bas)
    assert st == 200 and lage["vind"] == "server" and lage["kontrakt"] == KONTRAKT_KL3
    assert lage["shader_sha256"] == shader_sha256()
    assert geo.http("bo", "POST", f"{bas}/vind", {"vind": "klient"})[0] == 403
    assert geo.http("anna", "POST", f"{bas}/vind", {"vind": "moln"})[0] == 400
    st, lage = geo.http("anna", "POST", f"{bas}/vind", {"vind": "klient"})
    assert st == 200 and lage["vind"] == "klient"

    # Inställningen skrivs in i frågor som kartverktyget skapar (bara luftens LBM-analyser).
    innehall: dict[str, Any] = {
        "analyser": [
            {"id": "v", "losare": "luft.vindkomfort", "parametrar": {"dx_m": 4.0}},
            {"id": "s", "losare": "luft.halt", "parametrar": {"metod": "snabbvind"}},
            {"id": "d", "losare": "dagsljus.vsc"},
        ]
    }
    geo.app.kartverktyg._tillampa_luft_vind(pid, innehall)  # noqa: SLF001
    v, s, d = innehall["analyser"]
    assert v["parametrar"]["backend"] == "klient"
    assert Path(v["parametrar"]["klientfalt"]) == geo.app.kartverktyg.luft_klientfalt_mapp()
    assert "backend" not in s["parametrar"] and "parametrar" not in d

    # Plan: ett jobb per vindriktning, inget räknat än.
    assert geo.http("bo", "POST", f"{bas}/plan", {"ref": ref})[0] == 403
    assert geo.http("anna", "POST", f"{bas}/plan", {})[0] == 400
    assert geo.http("anna", "POST", f"{bas}/plan", {"ref": "finns-inte"})[0] == 404
    st, plan = geo.http("anna", "POST", f"{bas}/plan", {"ref": ref})
    assert st == 200, plan
    assert plan["antal"] == 2 and plan["aterstar"] == 2
    assert [j["riktning_grad"] for j in plan["jobb"]] == [0.0, 180.0]
    for j in plan["jobb"]:
        assert j["celler"] == j["nx"] * j["ny"] * j["nz"] and j["steg"] > 0
        assert j["scenarier"] == ["bas"] and j["klar"] is False

    # Körningen säger vad som saknas i stället för att räkna på servern.
    fraga = las_fraga(fil)
    cache = ResultatCache(tmp_path / "egen-cache")
    with pytest.raises(Exception, match="KLIENTFALT_SAKNAS"):
        kor_utredning(fraga, cache, tmp_path / "ut0")

    # Jobbet hämtas som gzip; bara projekt som planerat det når det.
    nycklar = [j["nyckel"] for j in plan["jobb"]]
    assert geo.http_raw("di", "GET", f"{bas}/jobb/{nycklar[0]}")[0] == 403
    assert geo.http_raw("anna", "GET", f"{bas}/jobb/{'0' * 64}")[0] == 404
    assert geo.http_raw("anna", "GET", f"{bas}/jobb/inte-en-nyckel")[0] in (400, 404)
    jobb = {}
    for nyckel in nycklar:
        st, huvud, kropp = geo.http_raw("bo", "GET", f"{bas}/jobb/{nyckel}")
        assert st == 200 and huvud["content-encoding"] == "gzip"
        assert "private" in huvud["cache-control"]
        j, n = bytes_till_jobb(gzip.decompress(kropp))
        assert n == nyckel == jobbnyckel(j)
        jobb[nyckel] = j

    # Uppladdning: läsare får inte, trasigt fält avvisas, godkänt fält sparas en gång.
    bra = syntetisk_uppladdning(jobb[nycklar[0]], nycklar[0])
    url0 = f"{bas}/jobb/{nycklar[0]}"
    assert geo.http("bo", "POST", url0, gzip.compress(bra))[0] == 403
    st, fel = geo.http("anna", "POST", url0, gzip.compress(bra[:-8]))
    assert st == 422 and "fel storlek" in fel["fel"]
    assert geo.http("anna", "POST", url0, b"")[0] == 400
    st, svar = geo.http("anna", "POST", url0, gzip.compress(bra))
    assert st == 200 and svar["klar"] is True and svar["fanns"] is False
    st, svar2 = geo.http("anna", "POST", url0, bra)  # okomprimerat går också
    assert st == 200 and svar2["fanns"] is True and svar2["sha256"] == svar["sha256"]
    st, plan = geo.http("anna", "POST", f"{bas}/plan", {"ref": ref})
    assert plan["aterstar"] == 1 and [j["klar"] for j in plan["jobb"]] == [True, False]
    url1 = f"{bas}/jobb/{nycklar[1]}"
    andra = syntetisk_uppladdning(jobb[nycklar[1]], nycklar[1])
    st, _ = geo.http("anna", "POST", url1, gzip.compress(andra))
    assert st == 200
    assert geo.http("anna", "POST", f"{bas}/plan", {"ref": ref})[1]["aterstar"] == 0

    # Nu går körningen, och resultatet säger var vinden räknades.
    kor_utredning(fraga, cache, tmp_path / "ut")
    sam = json.loads((tmp_path / "ut" / "sammanstallning.json").read_text(encoding="utf-8"))
    (post,) = [j for j in sam["jobb"] if j["analys"] == "vindkomfort"]
    mv = post["matvarden"]
    assert mv["berakningsplats"] == BERAKNINGSPLATS_KLIENT
    assert [k["nyckel"] for k in mv["klientfalt"]] == nycklar
    assert mv["klientfalt"][0]["sha256"] == svar["sha256"]
    assert any("användarens webbläsare (WebGPU" in v for v in post["varningar"])
    assert (tmp_path / "ut" / "vindkomfort" / "bas" / "forstarkning.tif").is_file()


def test_for_stort_rutnat_avvisas(
    tmp_path: Path, konto_miljo: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    geo = _SyntetiskGeoV8(tmp_path, konto_miljo)
    fil = _luftfraga(geo)
    monkeypatch.setenv(FLODEN_MAX_LUFT_KLIENT_CELLER_ENV, "1000")
    st, fel = geo.http(
        "anna", "POST", f"/api/projekt/{geo.projekt_id}/luft/webgpu/plan", {"ref": _ref(geo, fil)}
    )
    assert st == 422 and "över gränsen 1000" in fel["fel"]


def test_fraga_utan_klientbackend_ger_tom_plan(tmp_path: Path, konto_miljo: Miljo) -> None:
    geo = _SyntetiskGeoV8(tmp_path, konto_miljo)
    fil = _luftfraga(geo, klient=False)
    st, plan = geo.http(
        "anna", "POST", f"/api/projekt/{geo.projekt_id}/luft/webgpu/plan", {"ref": _ref(geo, fil)}
    )
    assert st == 200 and plan["antal"] == 0 and plan["jobb"] == []


def test_forbered_skriver_fragan_for_laget_idag_och_planerar(
    tmp_path: Path, konto_miljo: Miljo
) -> None:
    """Det webben gör före `kor`: frågan skrivs som körningen skriver den, inget startas."""
    geo = _SyntetiskGeoV8(tmp_path, konto_miljo)
    _luftfraga(geo, klient=False)  # projektets luftmall, utan klientbackend
    pid = geo.projekt_id
    bas = f"/api/projekt/{pid}/luft/webgpu"
    kropp = {"analyser": ["luft.vindkomfort", "vatten.skyfall"]}
    assert geo.http("bo", "POST", f"{bas}/forbered", kropp)[0] == 403
    assert geo.http("anna", "POST", f"{bas}/forbered", {"analyser": "luft"})[0] == 400

    # Vinden räknas på servern: inget att göra i webbläsaren.
    st, svar = geo.http("anna", "POST", f"{bas}/forbered", kropp)
    assert st == 200 and svar["vind"] == "server" and svar["antal"] == 0 and svar["refs"] == []

    assert geo.http("anna", "POST", f"{bas}/vind", {"vind": "klient"})[0] == 200
    st, svar = geo.http("anna", "POST", f"{bas}/forbered", kropp)
    assert st == 200, svar
    assert svar["vind"] == "klient" and len(svar["refs"]) == 1
    assert svar["antal"] == 2 and svar["aterstar"] == 2
    # Samma fråga som `kor` sedan startar: samma nycklar vid planering av referensen.
    st, plan = geo.http("anna", "POST", f"{bas}/plan", {"ref": svar["refs"][0]})
    assert st == 200
    assert [j["nyckel"] for j in plan["jobb"]] == [j["nyckel"] for j in svar["jobb"]]
    fraga = json.loads(
        geo.app.fragor._fragefiler()[svar["refs"][0]].read_text(encoding="utf-8")  # noqa: SLF001
    )
    (analys,) = fraga["analyser"]
    assert analys["parametrar"]["backend"] == "klient"
