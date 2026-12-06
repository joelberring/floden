# ruff: noqa: E501
"""Paket 3.4 (R1): kontrollen jämför kartans data, inte bildpunkter, när avtrycket är signerat.

En ändrad ritning (ny driftsättning, ändrad teckenförklaring) får inte fälla en rapport vars kartor
bygger på oförändrad data i körningen, så länge kartans avtryck är signerat med serverns hemlighet.
Ändrad data, en utbytt bild (också när rapport.json skrivits om), ett borttaget, ändrat eller flyttat
avtryck och fel hemlighet ska stoppa exporten. Utan giltig signatur är kontrollen som före 3.4.
"""

from __future__ import annotations

import hashlib
import hmac
import io
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from PIL import Image

import floden_mcp.karna_api as karna_api
import rapport.figurer as figurer
import rapport.kartdata as kartdata
from tests.demovarld.test_demo import Demo
from tests.rapport.test_skissrapport import Miljo

SPAR = "sparbarhet"
HEMLIGHET = "FLODEN_NYCKELHEMLIGHET"
INTE_LIKADANT = "ritas inte likadant ur körningen i dag"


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


def _signerad(m: Miljo, monkeypatch: pytest.MonkeyPatch, hemlighet: str = "hemlighet-a") -> Any:
    monkeypatch.setenv(HEMLIGHET, hemlighet)
    r = _rapport(m)
    assert all(isinstance(k.meta["kartdata"].get("signatur"), str) for k in r.kartor)
    return r


def _bytt_bild(m: Miljo, r: Any, i: int = 0) -> str:
    """Byter kartans bildfil mot en annan bild; ger den nya bildens sha256."""
    fil = m.rt.arkiv.rapportmapp(r.rapport_id) / r.kartor[i].fil
    ny = _vand_bildpunkt_png(fil.read_bytes())
    fil.write_bytes(ny)
    return hashlib.sha256(ny).hexdigest()


def _fel_for(m: Miljo, r: Any, kart_id: str) -> list[str]:
    return [f for f in m.fel(r, SPAR) if kart_id in f]


def test_andrad_ritning_faller_inte_rapporten(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    """R1: samma data, annan ritning, giltig signatur -> kontrollen godkänner och exporten går."""
    r = _signerad(m, monkeypatch)
    assert any(k.typ == "troskel" for k in r.kartor)
    assert {"bas", "scenario", "skillnad"} <= {k.typ for k in r.kartor}
    assert m.rt.kontrollera(r.rapport_id)["godkand"] is True
    _andrad_ritning(monkeypatch)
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
    assert hashlib.sha256(png).hexdigest() != k0.png_sha256  # ritningen har verkligen ändrats
    assert m.fel(r, SPAR) == []
    assert m.rt.exportera(r.rapport_id, "pdf").read_bytes().startswith(b"%PDF-")


def test_utan_hemlighet_ritas_kartan_om_som_forut(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ingen hemlighet: ingen signatur, kontrollen är exakt som före 3.4 (bildpunktskänslig)."""
    monkeypatch.delenv(HEMLIGHET, raising=False)
    r = _rapport(m)
    assert all("signatur" not in k.meta.get("kartdata", {}) for k in r.kartor)
    assert m.fel(r, SPAR) == []
    _andrad_ritning(monkeypatch)
    fel = m.fel(r, SPAR)
    assert all(any(k.kart_id in f and INTE_LIKADANT in f for f in fel) for k in r.kartor), fel


def test_andrad_data_stoppar_exporten(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ändrat raster i körningen (alla karttyper, även tröskelkartan) stoppar, också med signatur."""
    r = _signerad(m, monkeypatch)
    orig = m.app.fragor.lager_raster

    def andrat(kid: str, lager_id: str) -> dict[str, Any]:
        d = dict(orig(kid, lager_id))
        d["raster"] = d["raster"] + 0.01
        return d

    monkeypatch.setattr(m.app.fragor, "lager_raster", andrat)
    fel = m.fel(r, SPAR)
    for k in r.kartor:
        assert any(k.kart_id in f and "rastrets värden" in f for f in fel), (k.kart_id, fel)


def test_andrade_byggnader_stoppar(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    """Byggnaderna som ritas i kartan är kartans data: ändras de stoppas kartan."""
    r = _signerad(m, monkeypatch)
    orig = m.tjanst._resultat

    def andrat(kid: str) -> dict[str, Any]:
        res = dict(orig(kid))
        byg = dict(res["byggnader"])
        byg["scenarier"] = {s: [] for s in byg["scenarier"]}
        res["byggnader"] = byg
        return res

    monkeypatch.setattr(m.tjanst, "_resultat", andrat)
    fel = m.fel(r, SPAR)
    assert any("byggnaderna" in f for f in fel), fel


def test_utbytt_bild_med_bada_hasharna_omskrivna_stoppas(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Granskarens attack 1: ny bild, `png_sha256` och `meta.kartdata.png_sha256` omskrivna."""
    r = _signerad(m, monkeypatch)
    ny_sha = _bytt_bild(m, r)
    assert any("filen har ändrats" in f for f in _fel_for(m, r, r.kartor[0].kart_id))

    def skriv_om(d: dict[str, Any]) -> None:
        d["kartor"][0]["png_sha256"] = ny_sha
        d["kartor"][0]["meta"]["kartdata"]["png_sha256"] = ny_sha

    m.andra(r, skriv_om)
    assert any(INTE_LIKADANT in f for f in _fel_for(m, r, r.kartor[0].kart_id))


def test_borttaget_avtryck_och_utbytt_bild_stoppas(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Granskarens attack 2: avtrycket borttaget, ny bild och `png_sha256` omskriven."""
    r = _signerad(m, monkeypatch)
    ny_sha = _bytt_bild(m, r)

    def skriv_om(d: dict[str, Any]) -> None:
        d["kartor"][0]["png_sha256"] = ny_sha
        d["kartor"][0]["meta"].pop("kartdata")

    m.andra(r, skriv_om)
    assert any(INTE_LIKADANT in f for f in _fel_for(m, r, r.kartor[0].kart_id))


@pytest.mark.parametrize("slag", ["borttaget", "andrad_signatur", "annan_karta", "annan_rapport"])
def test_ogiltigt_avtryck_ger_omritning(
    m: Miljo, monkeypatch: pytest.MonkeyPatch, slag: str
) -> None:
    """Utan giltig signatur ritas kartan om: med ändrad ritning stoppas den (som på main)."""
    r = _signerad(m, monkeypatch)
    annan = _rapport(m) if slag == "annan_rapport" else None

    def andra(d: dict[str, Any]) -> None:
        k0 = d["kartor"][0]
        if slag == "borttaget":
            k0["meta"].pop("kartdata")
        elif slag == "andrad_signatur":
            sig = k0["meta"]["kartdata"]["signatur"]
            k0["meta"]["kartdata"]["signatur"] = ("0" if sig[0] != "0" else "1") + sig[1:]
        elif slag == "annan_karta":
            k1 = d["kartor"][1]
            k0["meta"]["kartdata"] = k1["meta"]["kartdata"]
            k0["png_sha256"] = k1["png_sha256"]
            k0["fil"] = k1["fil"]
        else:
            assert annan is not None
            # Samma körning, samma karta, samma data: bara rapport-id skiljer i signaturen.
            ak = next(k for k in annan.kartor if k.kart_id == k0["kart_id"])
            assert ak.meta["kartdata"]["sha256"] == k0["meta"]["kartdata"]["sha256"]
            k0["meta"]["kartdata"] = ak.meta["kartdata"]

    m.andra(r, andra)
    _andrad_ritning(monkeypatch)
    assert any(INTE_LIKADANT in f for f in _fel_for(m, r, r.kartor[0].kart_id))


def test_fel_hemlighet_ger_omritning_och_bytt_hemlighet_med_gammal_kvar_godtas(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _signerad(m, monkeypatch, "hemlighet-a")
    _andrad_ritning(monkeypatch)
    monkeypatch.setenv(HEMLIGHET, "hemlighet-b")
    fel = m.fel(r, SPAR)
    assert all(any(k.kart_id in f and INTE_LIKADANT in f for f in fel) for k in r.kartor), fel
    # Byte enligt docs/DRIFT.md: ny först, gammal efter komma -> gamla signaturer gäller.
    monkeypatch.setenv(HEMLIGHET, "hemlighet-b,hemlighet-a")
    assert m.fel(r, SPAR) == []


@pytest.mark.parametrize("kort", ["a", "ab", "1234567"])
def test_kort_hemlighet_ger_ingen_signatur_och_godtas_inte(
    m: Miljo, monkeypatch: pytest.MonkeyPatch, kort: str
) -> None:
    """Kortare än `konto.nycklar.MIN_LANGD`: signaturen skulle gå att gissa fram offline."""
    monkeypatch.setenv(HEMLIGHET, kort)
    r = _rapport(m)
    assert all("signatur" not in k.meta["kartdata"] for k in r.kartor)
    # Kommaseparerat: en kort del ger ingen nyckel, den långa fungerar.
    monkeypatch.setenv(HEMLIGHET, f"{kort},hemlighet-a")
    r2 = _rapport(m)
    assert all(isinstance(k.meta["kartdata"].get("signatur"), str) for k in r2.kartor)
    # En signatur gjord med den korta hemligheten godtas inte, ens när den är rätt beräknad.
    monkeypatch.setenv(HEMLIGHET, "hemlighet-a")
    k = r2.kartor[0]
    innehall = dict(
        rapport_id=r2.rapport_id, kart_id=k.kart_id, korning_id=k.korning_id, lager_id=k.meta.get("lager_id", ""),
        typ=k.typ, analys=k.analys, scenario=k.scenario, png_sha256="x", avtryck=k.meta["kartdata"],
    )  # fmt: skip
    falsk = hmac.new(
        hmac.new(kort.encode(), b"floden-kartdata-v1", hashlib.sha256).digest(),
        kartdata._signaturinnehall(**innehall),
        hashlib.sha256,
    ).hexdigest()
    monkeypatch.setenv(HEMLIGHET, kort)
    assert kartdata.signatur_stammer(falsk, innehall) is False
    assert kartdata.signera(innehall) is None


def test_hemligheten_hamnar_inte_i_rapporten(m: Miljo, monkeypatch: pytest.MonkeyPatch) -> None:
    r = _signerad(m, monkeypatch, "en-hemlighet-som-inte-far-synas")
    text = (m.rt.arkiv.rapportmapp(r.rapport_id) / "rapport.json").read_text(encoding="utf-8")
    assert "en-hemlighet-som-inte-far-synas" not in text


def test_aldre_karta_utan_avtryck_ar_bildpunktskanslig_som_forut(
    m: Miljo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rapporter från före 3.4 saknar avtryck: ändrad ritning stoppar, som på main (känd följd)."""
    r = _signerad(m, monkeypatch)

    def som_aldre(d: dict[str, Any]) -> None:
        for k in d["kartor"]:
            k["meta"].pop("kartdata", None)
            k["meta"].pop("kodversion", None)

    m.andra(r, som_aldre)
    assert m.fel(r, SPAR) == []
    _andrad_ritning(monkeypatch)
    fel = m.fel(r, SPAR)
    assert all(any(k.kart_id in f and INTE_LIKADANT in f for f in fel) for k in r.kartor), fel
