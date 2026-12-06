# ruff: noqa: E501
"""Paket 3.4 (R2, K10): diskstädaren skyddar körningar som rapporter och rapportjobb pekar på.

Ägaren får inte förlora något i onödan: vid tvekan (oläsbar rapportfil, trasig JSON, oläsbar
rapportmapp) skyddas mer, aldrig mindre, och torrkörningen visar exakt vad som skulle tas bort.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from floden.cli import main as cli_main
from gemensamt.lokal_diskstadare import (
    LokalDiskKonfig,
    las_lokal_disk_konfig,
    samla_skyddade_korningar,
    stada_lokal_disk,
)
from tests.gemensamt.test_lokal_diskstadare import MB, NU, _skapa_korning

GAMMAL = NU - 30.0 * 86400.0  # äldre än max_alder_dagar = 14


def _miljo(tmp_path: Path) -> tuple[Path, Path, LokalDiskKonfig]:
    cache_rot = tmp_path / "cache"
    projekt_rot = tmp_path / "lokal"
    (projekt_rot / "rapporter").mkdir(parents=True)
    konfig = LokalDiskKonfig(
        cache_rot=cache_rot,
        projekt_rot=projekt_rot,
        demo_rot=None,
        max_gb=12.0,
        max_alder_dagar=14.0,
        grace_minuter=30.0,
    )
    return cache_rot, projekt_rot / "rapporter", konfig


def _rapport(rapporter: Path, rid: str, data: object) -> Path:
    mapp = rapporter / rid
    mapp.mkdir(parents=True, exist_ok=True)
    fil = mapp / "rapport.json"
    fil.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return fil


def _k33(
    *, korningar: list[str], kartor: tuple[str, ...] = (), belagg: tuple[str, ...] = ()
) -> dict[str, object]:
    return {
        "kontrakt": "K33/v1",
        "rapport_id": "r-000000000001",
        "korningar": [{"korning_id": k, "manifest_sha256": "x"} for k in korningar],
        "kartor": [{"kart_id": f"k{i}", "korning_id": k} for i, k in enumerate(kartor)],
        "pastaenden": [{"belagg": [{"korning_id": k, "adress": "a"} for k in belagg]}],
    }


def test_gammal_korning_som_rapport_pekar_pa_overlever_stadning(tmp_path: Path) -> None:
    """Felet (R2): en 30 dagar gammal körning raderades trots att en färdig rapport bygger på den."""
    cache_rot, rapporter, konfig = _miljo(tmp_path)
    rapportens = _skapa_korning(cache_rot, "lage-idag-p1-vatten-20261101-0001", ts=GAMMAL)
    kartans = _skapa_korning(cache_rot, "api-sol-20261101-0002", ts=GAMMAL)
    belaggets = _skapa_korning(cache_rot, "mcp-rita-20261101-0003", ts=GAMMAL)
    jobbets = _skapa_korning(cache_rot, "luft-20261101-0004", ts=GAMMAL)
    fri = _skapa_korning(cache_rot, "fri-20261101-0005", ts=GAMMAL)
    _rapport(
        rapporter,
        "r-000000000001",
        _k33(
            korningar=[rapportens.name],
            kartor=(kartans.name,),
            belagg=(belaggets.name,),
        ),
    )
    (rapporter / "jobb").mkdir()
    (rapporter / "jobb" / "j-1.json").write_text(
        json.dumps({"jobb_id": "j-1", "korningar": [jobbets.name], "status": "klar"}),
        encoding="utf-8",
    )

    skyddade = samla_skyddade_korningar(konfig, nu_ts=NU)
    assert {rapportens.name, kartans.name, belaggets.name, jobbets.name} <= skyddade
    assert fri.name not in skyddade

    res = stada_lokal_disk(konfig, torrkor=False, nu_ts=NU)
    for mapp in (rapportens, kartans, belaggets, jobbets):
        assert mapp.is_dir(), f"raderade körning som en rapport pekar på: {mapp.name}"
    assert not fri.exists()
    assert res.planerade == (f"webb/korningar/{fri.name}",)
    assert set(res.skyddade_av_rapport) == {
        rapportens.name,
        kartans.name,
        belaggets.name,
        jobbets.name,
    }


def test_lru_over_12_gb_tar_inte_rapportens_korning(tmp_path: Path) -> None:
    """Även LRU-spåret (cachen över gränsen, körningen yngre än 14 dygn) skyddar rapportens körning."""
    cache_rot, rapporter, _ = _miljo(tmp_path)
    konfig = LokalDiskKonfig(
        cache_rot=cache_rot,
        projekt_rot=rapporter.parent,
        max_gb=2.5 * MB / (1024**3),
        max_alder_dagar=14.0,
        grace_minuter=30.0,
    )
    ny_ts = NU - 2 * 86400.0
    aldst = _skapa_korning(cache_rot, "aldst", ts=ny_ts - 100)
    mitten = _skapa_korning(cache_rot, "mitten", ts=ny_ts - 50)
    yngst = _skapa_korning(cache_rot, "yngst", ts=ny_ts)
    _rapport(rapporter, "r-000000000002", _k33(korningar=[aldst.name]))
    res = stada_lokal_disk(konfig, torrkor=False, nu_ts=NU)
    assert aldst.is_dir()
    assert not mitten.exists()
    assert yngst.is_dir() or not yngst.exists()
    assert f"webb/korningar/{aldst.name}" not in res.planerade


def test_torrkorning_visar_exakt_vad_som_skulle_tas_bort(tmp_path: Path) -> None:
    """Torrkörning: listan över vad som skulle raderas, och ingenting raderas."""
    cache_rot, rapporter, konfig = _miljo(tmp_path)
    skyddad = _skapa_korning(cache_rot, "skyddad", ts=GAMMAL)
    gammal_a = _skapa_korning(cache_rot, "gammal-a", ts=GAMMAL)
    gammal_b = _skapa_korning(cache_rot, "gammal-b", ts=GAMMAL)
    ny = _skapa_korning(cache_rot, "ny", ts=NU - 3600.0)
    _rapport(rapporter, "r-000000000003", _k33(korningar=[skyddad.name]))

    res = stada_lokal_disk(konfig, torrkor=True, nu_ts=NU)
    assert res.torrkor is True
    assert res.planerade == ("webb/korningar/gammal-a", "webb/korningar/gammal-b")
    assert res.skyddade_av_rapport == ("skyddad",)
    assert res.som_dict()["planerade"] == ["webb/korningar/gammal-a", "webb/korningar/gammal-b"]
    for mapp in (skyddad, gammal_a, gammal_b, ny):
        assert mapp.is_dir()


def test_cli_torrkorning_listar_planerade_poster(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cache_rot, rapporter, _ = _miljo(tmp_path)
    gammal_nu = time.time() - 30.0 * 86400.0  # CLI:n räknar med klockan
    _skapa_korning(cache_rot, "skyddad", ts=gammal_nu)
    _skapa_korning(cache_rot, "gammal", ts=gammal_nu)
    _rapport(rapporter, "r-000000000004", _k33(korningar=["skyddad"]))
    rc = cli_main(
        [
            "lagring",
            "stada",
            "--alla",
            "--torrkor",
            "--cache-rot",
            str(cache_rot),
            "--projekt-rot",
            str(rapporter.parent),
            "--konfig",
            str(tmp_path / "saknas.toml"),
        ]
    )
    ut = capsys.readouterr().out
    assert rc == 0
    assert "webb/korningar/gammal" in ut
    assert "skyddad" in ut and "rapport" in ut
    assert (cache_rot / "webb" / "korningar" / "gammal").is_dir()


@pytest.mark.parametrize("slag", ["trasig_json", "oläsbar"])
def test_tvekan_om_rapportfilen_skyddar_och_varnar(tmp_path: Path, slag: str) -> None:
    cache_rot, rapporter, konfig = _miljo(tmp_path)
    namnd = _skapa_korning(cache_rot, "namnd-i-trasig-fil", ts=GAMMAL)
    annan = _skapa_korning(cache_rot, "annan", ts=GAMMAL)
    fil = rapporter / "r-000000000005" / "rapport.json"
    fil.parent.mkdir()
    if slag == "trasig_json":
        fil.write_text('{"korningar": [{"korning_id": "namnd-i-trasig-fil"', encoding="utf-8")
    else:
        fil.write_bytes(b"\xff\xfe\x00 inte utf-8")
    res = stada_lokal_disk(konfig, torrkor=False, nu_ts=NU)
    assert namnd.is_dir()
    if slag == "trasig_json":
        # Id:t i texten skyddas; körningar som inte nämns kan städas som förut.
        assert not annan.exists()
        assert any("Ogiltig JSON" in v for v in res.varningar)
    else:
        # Okänt innehåll: ingen körning raderas.
        assert annan.is_dir()
        assert res.per_kategori["korningar"]["antal_raderade"] == 0
        assert any("Oläsbar fil" in v for v in res.varningar)


def _blockera(monkeypatch: pytest.MonkeyPatch, spärrad: Path) -> None:
    """Gör `spärrad` oläsbar som `chmod 0` för en vanlig användare, oberoende av root: att lista
    mappen, och att stat:a eller läsa något i den, ger PermissionError (som `pathlib` i Python 3.12)."""
    sparr = spärrad.resolve() if spärrad.exists() else spärrad

    def inuti(p: Path) -> bool:
        try:
            ap = Path(os.path.abspath(p))
        except (TypeError, ValueError):
            return False
        return ap != sparr and ap.is_relative_to(sparr)

    def lista(p: Path) -> bool:
        return Path(os.path.abspath(p)) == sparr or inuti(p)

    def fel(p: Path) -> PermissionError:
        return PermissionError(13, "Permission denied", str(p))

    for namn, villkor in (
        ("is_file", inuti),
        ("is_dir", inuti),
        ("exists", inuti),
        ("is_symlink", inuti),
        ("stat", inuti),
        ("lstat", inuti),
        ("read_text", inuti),
        ("read_bytes", inuti),
        ("open", inuti),
        ("iterdir", lista),
        ("glob", lista),
        ("rglob", lista),
    ):
        orig = getattr(Path, namn)

        def ersatt(
            self: Path, *a: object, _orig: object = orig, _v: object = villkor, **kw: object
        ) -> object:
            if _v(self):  # type: ignore[operator]
                raise fel(self)
            return _orig(self, *a, **kw)  # type: ignore[operator]

        monkeypatch.setattr(Path, namn, ersatt)


@pytest.mark.parametrize("torrkor", [True, False])
def test_oläsbar_rapportmapp_skyddar_alla_korningar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, torrkor: bool
) -> None:
    """Rättighetsfel i rapportmappen (som i CI med chmod 0): inget undantag, ingen radering, varning."""
    cache_rot, rapporter, konfig = _miljo(tmp_path)
    a = _skapa_korning(cache_rot, "a", ts=GAMMAL)
    _rapport(rapporter, "r-000000000010", _k33(korningar=["finns-inte"]))
    _blockera(monkeypatch, rapporter)
    res = stada_lokal_disk(konfig, torrkor=torrkor, nu_ts=NU)
    monkeypatch.undo()
    assert a.is_dir()
    assert res.planerade == ()
    assert "a" in res.skyddade_av_rapport
    assert any("alla körningar skyddas" in v for v in res.varningar), res.varningar


def test_oläsbar_mapp_under_projektroten_skyddar_alla_korningar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Också andra delar av städaren som läser samma rot (lage-idag/scenarier) är konservativa."""
    cache_rot, rapporter, konfig = _miljo(tmp_path)
    a = _skapa_korning(cache_rot, "a", ts=GAMMAL)
    p1 = rapporter.parent / "projekt" / "p1"
    p1.mkdir(parents=True)
    (p1 / "lage-idag.json").write_text('{"korning_id": "a"}', encoding="utf-8")
    _blockera(monkeypatch, p1)
    res = stada_lokal_disk(konfig, torrkor=False, nu_ts=NU)
    monkeypatch.undo()
    assert a.is_dir()
    assert any("mapp under projektroten gick inte att läsa" in v for v in res.varningar), res.varningar


def test_oläsbar_rapportfil_skyddar_alla_korningar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_rot, rapporter, konfig = _miljo(tmp_path)
    a = _skapa_korning(cache_rot, "a", ts=GAMMAL)
    fil = _rapport(rapporter, "r-000000000011", _k33(korningar=["annan"]))
    orig = Path.read_text

    def las(self: Path, *x: object, **kw: object) -> str:
        if self == fil:
            raise PermissionError(13, "Permission denied", str(self))
        return orig(self, *x, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", las)
    res = stada_lokal_disk(konfig, torrkor=False, nu_ts=NU)
    monkeypatch.undo()
    assert a.is_dir()
    assert any("Oläsbar fil (rapport r-000000000011)" in v for v in res.varningar)


def test_oläsbar_rapport_rot_utanfor_projektroten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_rot, _rapporter, _ = _miljo(tmp_path)
    a = _skapa_korning(cache_rot, "a", ts=GAMMAL)
    annan = tmp_path / "annanstans" / "rapporter"
    annan.mkdir(parents=True)
    konfig = LokalDiskKonfig(cache_rot=cache_rot, projekt_rot=None, rapport_rot=annan)
    _blockera(monkeypatch, annan.parent)
    res = stada_lokal_disk(konfig, torrkor=False, nu_ts=NU)
    monkeypatch.undo()
    assert a.is_dir()
    assert any("alla körningar skyddas" in v for v in res.varningar), res.varningar


def test_rapportmapp_som_symlank_skyddar_alla_korningar(tmp_path: Path) -> None:
    cache_rot, rapporter, _ = _miljo(tmp_path)
    a = _skapa_korning(cache_rot, "a", ts=GAMMAL)
    verklig = tmp_path / "verkliga_rapporter"
    verklig.mkdir()
    lank = tmp_path / "lank"
    lank.symlink_to(verklig)
    konfig = LokalDiskKonfig(cache_rot=cache_rot, projekt_rot=None, rapport_rot=lank)
    res = stada_lokal_disk(konfig, torrkor=False, nu_ts=NU)
    assert a.is_dir()
    assert any("symlänk" in v for v in res.varningar)


def test_trasig_referens_varnar(tmp_path: Path) -> None:
    cache_rot, rapporter, konfig = _miljo(tmp_path)
    _skapa_korning(cache_rot, "finns", ts=GAMMAL)
    _rapport(rapporter, "r-000000000006", _k33(korningar=["finns", "borta-sedan-tidigare"]))
    res = stada_lokal_disk(konfig, torrkor=True, nu_ts=NU)
    assert "finns" in res.skyddade_av_rapport
    assert any("borta-sedan-tidigare" in v and "trasig referens" in v for v in res.varningar)


def test_rapport_skapad_under_stadningen_skyddar_i_sista_sekunden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skyddet prövas igen omedelbart före raderingen, som skyddet för aktiva körningar."""
    import gemensamt.lokal_diskstadare as lds

    cache_rot, rapporter, konfig = _miljo(tmp_path)
    mapp = _skapa_korning(cache_rot, "blir-rapportens", ts=GAMMAL)
    orig = lds._korning_ar_aktiv_nu

    def och_skapa_rapport(m: Path, rot: Path) -> bool:
        _rapport(rapporter, "r-000000000007", _k33(korningar=[m.name]))
        return orig(m, rot)

    monkeypatch.setattr(lds, "_korning_ar_aktiv_nu", och_skapa_rapport)
    res = stada_lokal_disk(konfig, torrkor=False, nu_ts=NU)
    assert mapp.is_dir()
    assert any("rapport pekar på" in v for v in res.varningar)


def test_rapportmapp_ur_konfig_och_miljo(tmp_path: Path) -> None:
    k = las_lokal_disk_konfig({"webb": {"rapportmapp": "x/rapp"}}, miljo={})
    assert k.rapport_rot == Path("x/rapp")
    k2 = las_lokal_disk_konfig(None, miljo={"FLODEN_LOKAL_DISK_RAPPORT_ROT": str(tmp_path)})
    assert k2.rapport_rot == tmp_path
    k3 = las_lokal_disk_konfig(None, miljo={})
    assert k3.rapport_rot is None and k3.projekt_rot == Path("data/lokal")


def test_ingen_rapportmapp_varnar_i_handlaget(tmp_path: Path) -> None:
    """Granskning punkt 3: rapporter på annan plats skyddas inte, men städaren varnar."""
    cache_rot = tmp_path / "cache"
    projekt_rot = tmp_path / "lokal"
    projekt_rot.mkdir()
    a = _skapa_korning(cache_rot, "a", ts=GAMMAL)
    konfig = LokalDiskKonfig(cache_rot=cache_rot, projekt_rot=projekt_rot)
    res = stada_lokal_disk(konfig, torrkor=True, nu_ts=NU)
    assert any("Ingen rapportmapp hittades" in v for v in res.varningar), res.varningar
    assert res.planerade == ("webb/korningar/a",)
    assert a.is_dir()


def test_ingen_rapportmapp_i_automatlaget_raderar_inga_korningar(tmp_path: Path) -> None:
    """Automatisk städning utan läsbar rapportmapp: konservativt, inga körningar raderas."""
    from drift.auto_stadare import las_auto_stadare_konfig

    cache_rot = tmp_path / "cache"
    projekt_rot = tmp_path / "lokal"
    projekt_rot.mkdir()
    a = _skapa_korning(cache_rot, "a", ts=GAMMAL)
    auto = las_auto_stadare_konfig(
        None, miljo={}, cache_rot=cache_rot, projekt_rot=projekt_rot, demo_rot=tmp_path / "x"
    )
    assert auto.disk_konfig.kraver_rapportmapp is True
    res = stada_lokal_disk(auto.disk_konfig, torrkor=False, nu_ts=NU)
    assert a.is_dir()
    assert res.per_kategori["korningar"]["antal_raderade"] == 0
    assert any("raderar inga körningar" in v for v in res.varningar)
    # När rapportmappen finns städas oskyddade körningar som förut.
    (projekt_rot / "rapporter").mkdir()
    res2 = stada_lokal_disk(auto.disk_konfig, torrkor=False, nu_ts=NU)
    assert not a.exists()
    assert not any("Ingen rapportmapp" in v for v in res2.varningar)


def test_automatisk_stadning_loggar_varningstexterna(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Granskning punkt 2: varningarna och antalet rapportskyddade körningar syns i loggen."""
    import logging

    from drift.auto_stadare import AutoDiskStadare

    cache_rot, rapporter, konfig = _miljo(tmp_path)
    _skapa_korning(cache_rot, "a", ts=GAMMAL)
    _skapa_korning(cache_rot, "b", ts=GAMMAL)
    (rapporter / "r-000000000009").mkdir()
    (rapporter / "r-000000000009" / "rapport.json").write_bytes(b"\xff\xfe trasig")
    stadare = AutoDiskStadare(konfig, stadare_fn=lambda k: stada_lokal_disk(k, nu_ts=NU))
    with caplog.at_level(logging.INFO, logger="drift.auto_stadare"):
        res = stadare.kor_ett_svep()
    assert res is not None
    assert (cache_rot / "webb" / "korningar" / "a").is_dir()
    text = caplog.text
    assert "av rapport: 2" in text
    assert "Oläsbar fil (rapport r-000000000009); alla körningar skyddas." in text


@pytest.mark.parametrize(
    "fall", ["ingen_rapportmapp", "olasbar_mapp", "symlank", "trasig_json", "olasbar_projektmapp", "rapport_rot_utanfor"]
)
def test_resultatet_har_inga_absoluta_sokvagar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fall: str
) -> None:
    """Resultatet lämnas ut över HTTP/MCP (`utv_disk_stada`, webbens städväg): inga serversökvägar."""
    cache_rot, rapporter, konfig = _miljo(tmp_path)
    _skapa_korning(cache_rot, "a", ts=GAMMAL)
    _skapa_korning(cache_rot, "b", ts=GAMMAL)
    _rapport(rapporter, "r-000000000020", _k33(korningar=["b", "saknas"]))
    if fall == "ingen_rapportmapp":
        import shutil

        shutil.rmtree(rapporter)
    elif fall == "olasbar_mapp":
        _blockera(monkeypatch, rapporter)
    elif fall == "symlank":
        lank = tmp_path / "lank"
        lank.symlink_to(rapporter)
        konfig = LokalDiskKonfig(cache_rot=cache_rot, projekt_rot=None, rapport_rot=lank)
    elif fall == "trasig_json":
        (rapporter / "r-000000000021").mkdir()
        (rapporter / "r-000000000021" / "rapport.json").write_text('{"b', encoding="utf-8")
    elif fall == "olasbar_projektmapp":
        p1 = rapporter.parent / "projekt" / "p1"
        p1.mkdir(parents=True)
        _blockera(monkeypatch, p1)
    else:
        annan = tmp_path / "annan" / "rapporter"
        annan.mkdir(parents=True)
        konfig = LokalDiskKonfig(cache_rot=cache_rot, projekt_rot=None, rapport_rot=annan)
        _blockera(monkeypatch, annan)
    for torrkor in (True, False):
        res = stada_lokal_disk(konfig, torrkor=torrkor, nu_ts=NU)
        text = json.dumps(res.som_dict(), ensure_ascii=False)
        assert res.varningar, fall
        assert str(tmp_path) not in text, text
        assert "/tmp" not in text and str(Path.home()) not in text, text
        assert "p1" not in text, text  # projektmappens namn (kan vara ett projektnamn)
    monkeypatch.undo()
