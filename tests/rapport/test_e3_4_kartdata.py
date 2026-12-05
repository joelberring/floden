# ruff: noqa: E501
"""Paket 3.4 (R1): kontrollen jämför kartans data, inte bildpunkter.

En ändrad ritning (ny driftsättning, ändrad teckenförklaring) får inte fälla en rapport vars kartor
bygger på oförändrad data i körningen. Ändrad data, en utbytt bildfil eller en bild som inte är den
som ritades ska fortfarande stoppa exporten.
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from PIL import Image

import floden_mcp.karna_api as karna_api
import rapport.figurer as figurer
from tests.demovarld.test_demo import Demo
from tests.rapport.test_skissrapport import Miljo

SPAR = "sparbarhet"


@pytest.fixture(scope="module")
def m(demo: Demo, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Miljo]:
    yield Miljo(demo, tmp_path_factory.mktemp("rapport_e3_4"))


def _vand_bildpunkt_png(png: bytes) -> bytes:
    with Image.open(io.BytesIO(png)) as im:
        rgb = im.convert("RGB")
    b, h = rgb.size
    # Längst ner till höger: där teckenförklaring och sidfot ligger, inte i själva kartan.
    x, y = b - 3, h - 3
    px = rgb.getpixel((x, y))
    assert isinstance(px, tuple)
    rgb.putpixel((x, y), (255 - px[0], 255 - px[1], 255 - px[2]))
    buf = io.BytesIO()
    rgb.save(buf, format="PNG")
    return buf.getvalue()


def _andrad_ritning(monkeypatch: pytest.MonkeyPatch) -> None:
    """Som en ny driftsättning där bara ritningen ändrats (t.ex. teckenförklaringen)."""

    def omslag(fn: Callable[..., tuple[bytes, dict[str, Any]]]) -> Callable[..., Any]:
        def ny(*a: Any, **kw: Any) -> tuple[bytes, dict[str, Any]]:
            png, meta = fn(*a, **kw)
            return _vand_bildpunkt_png(png), meta

        return ny

    monkeypatch.setattr(karna_api, "rendera_karta", omslag(karna_api.rendera_karta))
    monkeypatch.setattr(
        karna_api, "_rendera_karta_med_vatten", omslag(karna_api._rendera_karta_med_vatten)
    )
    orig_troskel = figurer.rendera_skyfall_troskelkarta

    def troskel(*a: Any, **kw: Any) -> Any:
        duk = orig_troskel(*a, **kw)
        b, h = duk.size
        px = duk.getpixel((b - 3, h - 3))
        duk.putpixel((b - 3, h - 3), tuple(255 - c for c in px[:3]) + tuple(px[3:]))
        return duk

    monkeypatch.setattr(figurer, "rendera_skyfall_troskelkarta", troskel)


def _rapport(m: Miljo) -> Any:
    r = m.full_rapport()
    m.rt.andra_installningar(r.rapport_id, {"skyfall_troskel_m": 0.2})
    return m.rt.hamta(r.rapport_id)


def test_andrad_ritning_faller_inte_rapporten(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    """R1: samma data, annan ritning -> kontrollen godkänner och exporten går."""
    r = _rapport(m)
    assert any(k.typ == "troskel" for k in r.kartor)
    assert {"bas", "scenario", "skillnad"} <= {k.typ for k in r.kartor}
    assert m.rt.kontrollera(r.rapport_id)["godkand"] is True
    _andrad_ritning(monkeypatch)
    # Ritningen har verkligen ändrats: samma anrop ger nu en annan bild.
    k0 = next(k for k in r.kartor if k.typ == "bas")
    png, _ = m.tjanst.karta(
        k0.korning_id,
        k0.analys,
        typ=k0.typ,
        scenario=k0.scenario,
        roll=k0.meta.get("roll"),
        utsnitt=k0.meta.get("utsnitt"),
        max_px=560,
        rubrik=k0.meta.get("rubrik"),
        kodversion=k0.meta.get("kodversion"),
    )
    assert hashlib.sha256(png).hexdigest() != k0.png_sha256
    assert m.fel(r, SPAR) == []
    pdf = m.rt.exportera(r.rapport_id, "pdf")
    assert pdf.read_bytes().startswith(b"%PDF-")


def test_andrad_data_stoppar_exporten(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ändrat raster i körningen (alla karttyper, även tröskelkartan) stoppar."""
    r = _rapport(m)
    orig = m.app.fragor.lager_raster

    def andrat(kid: str, lager_id: str) -> dict[str, Any]:
        d = dict(orig(kid, lager_id))
        d["raster"] = d["raster"] + 0.01
        return d

    monkeypatch.setattr(m.app.fragor, "lager_raster", andrat)
    fel = m.fel(r, SPAR)
    for k in r.kartor:
        assert any(k.kart_id in f and "data" in f for f in fel), (k.kart_id, fel)


def test_andrade_byggnader_stoppar(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Byggnaderna som ritas i kartan är kartans data: ändras de stoppas kartan."""
    r = _rapport(m)
    orig = m.tjanst._resultat

    def andrat(kid: str) -> dict[str, Any]:
        res = dict(orig(kid))
        byg = dict(res["byggnader"])
        byg["scenarier"] = {s: [] for s in byg["scenarier"]}
        res["byggnader"] = byg
        return res

    monkeypatch.setattr(m.tjanst, "_resultat", andrat)
    fel = m.fel(r, SPAR)
    assert any("byggnader" in f for f in fel), fel


def test_utbytt_bild_stoppas(m: Miljo) -> None:
    """En bild som inte är den som ritades ur datan stoppas, även om sha256 i rapporten skrivits om."""
    r = _rapport(m)
    fil = m.rt.arkiv.rapportmapp(r.rapport_id) / r.kartor[0].fil
    ny = _vand_bildpunkt_png(fil.read_bytes())
    fil.write_bytes(ny)
    assert any("filen har ändrats" in f for f in m.fel(r, SPAR))

    def skriv_om(d: dict[str, Any]) -> None:
        d["kartor"][0]["png_sha256"] = hashlib.sha256(ny).hexdigest()

    m.andra(r, skriv_om)
    fel = m.fel(r, SPAR)
    assert any(r.kartor[0].kart_id in f and "inte den som ritades" in f for f in fel), fel


def test_aldre_karta_utan_dataavtryck_klarar_andrad_ritning(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rapporter från före 3.4 saknar dataavtryck: oförändrad bild, oförändrat manifest och
    körningens resultatfiler som stämmer med sina K0-manifest räcker, även när ritningen ändrats."""
    r = _rapport(m)

    def som_aldre(d: dict[str, Any]) -> None:
        for k in d["kartor"]:
            k["meta"].pop("kartdata", None)
            k["meta"].pop("kodversion", None)

    m.andra(r, som_aldre)
    _andrad_ritning(monkeypatch)
    assert m.fel(r, SPAR) == []


def test_aldre_karta_med_andrad_resultatfil_stoppas(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Äldre karta: en resultatfil som inte stämmer med sitt K0-manifest stoppar (när bilden inte
    längre går att rita likadant)."""
    r = _rapport(m)

    def som_aldre(d: dict[str, Any]) -> None:
        for k in d["kartor"]:
            k["meta"].pop("kartdata", None)
            k["meta"].pop("kodversion", None)

    m.andra(r, som_aldre)
    _andrad_ritning(monkeypatch)
    import json
    from pathlib import Path

    utmapp = m.rt.kalla.utmapp(r.kartor[0].korning_id)
    k_bas = next(k for k in r.kartor if k.typ == "bas")
    res = m.tjanst._resultat(k_bas.korning_id)
    la = next(x for x in res["lager"] if x["id"] == k_bas.lager_id)
    rel = la["geotiff"][0]["url"].split("/fil/", 1)[1]
    tif = Path(utmapp) / rel
    run = tif.parent / "run.json"
    orig = run.read_text(encoding="utf-8")
    d = json.loads(orig)
    for p in d["utdata"]:
        if p.get("fil") == tif.name:
            p["sha256"] = "0" * 64
    run.write_text(json.dumps(d), encoding="utf-8")
    try:
        fel = m.fel(r, SPAR)
        assert any(k_bas.kart_id in f for f in fel), fel
    finally:
        run.write_text(orig, encoding="utf-8")
