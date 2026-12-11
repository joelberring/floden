"""Enhetstester för Etapp 6A: tunna CLI-kommandon (`geografi publicera`, `projekt flytta`)
samt ordnings- och dokumentationskontrakt (`A12`, `A17`, `A18`, `A19`, `A22`/`F20`)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from floden.cli import main as floden_main
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    STATUS_ARKIVERAD,
    STATUS_PUBLICERAD,
    STATUS_UTKAST,
    lagra,
    las_manifest,
    skriv_manifest,
)
from kommuner.konfig import las_kommun
from kommuner.projekt import las_projekt, skapa_projekt
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from testsvit.k1_io import skriv_geotiff

REPO = Path(__file__).resolve().parents[2]
E0, N0 = 150_000.0, 6_580_000.0


def _skapa_geografi(
    geo_rot: Path,
    *,
    geo_id: str = "goteborg-test",
    version: str = "utkast",
    status: str = STATUS_UTKAST,
    z_offset_m: float = 0.0,
    sanka_djup_m: float = 0.4,
    byggnader: tuple[ByggnadsPost, ...] = (),
    nan_i_terrang: bool = False,
) -> tuple[str, str]:
    """Skapar en kompakt, giltig K46-geografi med K1 v2-ruta för snabba CLI-tester."""
    sida_m = 40.0
    dx = 2.0
    n = int(round(sida_m / dx))
    y_max = N0 + sida_m
    xs = E0 + (np.arange(n, dtype=np.float32) + 0.5) * dx
    ys = y_max - (np.arange(n, dtype=np.float32) + 0.5) * dx
    xx, yy = np.meshgrid(xs, ys)
    cx, cy = E0 + sida_m / 2.0, N0 + sida_m / 2.0

    dist = np.hypot(xx - cx, yy - cy)
    terr = (12.0 + z_offset_m + 0.02 * dist).astype(np.float32)
    terr[dist <= 6.0] -= np.float32(sanka_djup_m)
    if nan_i_terrang:
        # Katastrofal lucka (>= 50 % av kärnan saknar höjddata -> hård blockering i grinden)
        terr[:12, :] = np.nan

    ms = np.full((n, n), 1, dtype=np.uint8)
    osak = np.full((n, n), 0.02, dtype=np.float32)

    tmp_k1 = geo_rot / f"_tmp_{geo_id}_{version}_{z_offset_m:.2f}_{len(byggnader)}"
    rid = f"mm_{int(E0)}_{int(N0)}"
    rm = tmp_k1 / rid
    rm.mkdir(parents=True, exist_ok=True)
    kw = {"x_min": E0, "y_max": y_max, "pixelstorlek": dx}
    skriv_geotiff(rm / "mark.tif", terr, **kw)
    skriv_geotiff(rm / "terrang.tif", terr, **kw)
    skriv_geotiff(rm / "osakerhet.tif", osak, **kw)
    skriv_geotiff(rm / "markslag.tif", ms, **kw)
    skriv_byggnader_gpkg(rm / "byggnader.gpkg", byggnader, (E0, N0, E0 + sida_m, y_max))
    (rm / "recept.json").write_text(
        json.dumps({"ruta_id": rid, "k1_version": 2, "overlapp_m": 0.0}) + "\n",
        encoding="utf-8",
    )
    lager_k1 = lagra(geo_rot, tmp_k1)

    gransen = [E0, N0, E0 + sida_m, y_max]
    karna = [E0 + 4.0, N0 + 4.0, E0 + sida_m - 4.0, y_max - 4.0]
    manifest: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": geo_id,
        "version": version,
        "namn": f"Göteborg test {version}",
        "kommun": "goteborg",
        "status": status,
        "oppen_for_mcp": status == STATUS_PUBLICERAD,
        "karna_3011": karna,
        "gransen_3011": gransen,
        "buffert": {
            "vald_m": 4.0,
            "dagsljus_paverkansradie_m": 4.0,
            "tillrinning_nar_kanten": False,
        },
        "parametrar": {
            "upplosning_m": dx,
            "dagsljus_cellstorlek_m": dx,
            "dagsljus_azimutriktningar": 16,
            "hojd_max_m": 4.0,
            "h_min_grader": 10.0,
            "villkor_kontrollerade": True,
        },
        "kallor": {
            "hojd": {"kalla": "lantmateriet", "licens": "CC0-1.0"},
            "byggnader": {"kalla": "filpaket", "licens": "CC0-1.0", "stangd": False},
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


def _byggnad_i_projektet(byggnad_id: str) -> ByggnadsPost:
    return ByggnadsPost(
        byggnad_id=byggnad_id,
        polygon=(
            (E0 + 8.0, N0 + 8.0),
            (E0 + 14.0, N0 + 8.0),
            (E0 + 14.0, N0 + 14.0),
            (E0 + 8.0, N0 + 14.0),
        ),
        markhojd_rh2000=12.0,
        takhojd_rh2000=20.0,
        hojd_m=8.0,
        kalla="filpaket",
        hojdkalla="kalla_hojd",
    )


def test_cli_geografi_publicera_skapar_version_och_arkiverar_foregangare(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    geo_rot = tmp_path / "geo"
    _skapa_geografi(geo_rot, version="utkast", status=STATUS_UTKAST, z_offset_m=0.0)

    rc1 = floden_main(
        [
            "geografi",
            "publicera",
            "goteborg-test",
            "--georot",
            str(geo_rot),
        ]
    )
    ut1 = capsys.readouterr()
    assert rc1 == 0, ut1.err
    m1, sha1 = las_manifest(geo_rot, "goteborg-test@v1", verifiera=True)
    assert m1["status"] == STATUS_PUBLICERAD
    assert "sankgraf_k2" in m1["lager"]
    assert "horisont" in m1["lager"]
    assert "goteborg-test@v1" in ut1.out
    assert sha1 in ut1.out
    assert "Arkiverade tidigare versioner: inga" in ut1.out

    # Uppdatera utkastet och publicera v2 via --json; v1 ska arkiveras med oförändrad manifest-SHA.
    _skapa_geografi(geo_rot, version="utkast", status=STATUS_UTKAST, z_offset_m=0.35)
    rc2 = floden_main(
        [
            "geografi",
            "publicera",
            "goteborg-test",
            "--georot",
            str(geo_rot),
            "--ingen-forberakning",
            "--json",
        ]
    )
    ut2 = capsys.readouterr()
    assert rc2 == 0, ut2.err
    data2 = json.loads(ut2.out)
    assert data2["ref"] == "goteborg-test@v2"
    assert data2["version"] == "v2"
    assert data2["status"] == STATUS_PUBLICERAD
    assert data2["arkiverade_versioner"] == ["v1"]

    m2, sha2 = las_manifest(geo_rot, "goteborg-test@v2", verifiera=True)
    assert data2["manifest_sha256"] == sha2
    assert m2["status"] == STATUS_PUBLICERAD

    m1_efter, sha1_efter = las_manifest(geo_rot, "goteborg-test@v1", verifiera=True)
    assert sha1_efter == sha1
    assert m1_efter["status"] == STATUS_ARKIVERAD


def test_cli_geografi_publicera_stoppar_nan_hal_och_saknat_utkast(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    geo_rot = tmp_path / "geo"
    geo_rot.mkdir()

    # Saknat utkast
    rc_saknas = floden_main(["geografi", "publicera", "goteborg-test", "--georot", str(geo_rot)])
    ut_saknas = capsys.readouterr()
    assert rc_saknas == 2
    assert "utkast" in ut_saknas.err.lower()

    # Utkast med NaN-hål ska stoppas av kvalitetsgrinden utan att skapa v1
    _skapa_geografi(geo_rot, version="utkast", status=STATUS_UTKAST, nan_i_terrang=True)
    rc_nan = floden_main(
        [
            "geografi",
            "publicera",
            "goteborg-test",
            "--georot",
            str(geo_rot),
            "--ingen-forberakning",
        ]
    )
    ut_nan = capsys.readouterr()
    assert rc_nan == 2
    assert "Fel vid publicering" in ut_nan.err
    assert not (geo_rot / "goteborg-test" / "v1").exists()


def test_cli_projekt_flytta_torrkor_och_genomfor_flytt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    geo_rot = tmp_path / "geo"
    projektrot = tmp_path / "projekt"
    ref1, sha1 = _skapa_geografi(
        geo_rot,
        version="v1",
        status=STATUS_PUBLICERAD,
        z_offset_m=0.0,
        sanka_djup_m=0.35,
        byggnader=(),
    )
    ref2, sha2 = _skapa_geografi(
        geo_rot,
        version="v2",
        status=STATUS_PUBLICERAD,
        z_offset_m=0.25,
        sanka_djup_m=0.55,
        byggnader=(_byggnad_i_projektet("hus-nytt-1"),),
    )

    kommun = las_kommun("goteborg", rot=REPO)
    avgr = (E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0)
    skapat = skapa_projekt(
        kommun,
        ref=ref1,
        avgransning=avgr,
        namn="Haga CLI-test",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=projektrot,
        konfig={},
        konfig_fil=REPO / "config.toml",
        skriv=lambda _rad: None,
    )
    pmapp = skapat.mapp
    pid = skapat.projekt_id

    # Spara ett användarritat K9/K50-scenario som måste bevaras 100 % orört vid flytt.
    k9_mapp = pmapp / "k9"
    k9_mapp.mkdir(parents=True, exist_ok=True)
    k9_fil = k9_mapp / "forslag-a.json"
    k9_fil.write_text('{"andringar": []}\n', encoding="utf-8")
    ritfil = pmapp / "scenarier.json"
    rit_innehall = (
        json.dumps(
            {
                "scenarier": [
                    {
                        "slug": "forslag-a",
                        "namn": "Kvarter A",
                        "k9_vatten": "k9/forslag-a.json",
                        "k9_dagsljus": "k9/forslag-a.json",
                    }
                ]
            }
        )
        + "\n"
    )
    ritfil.write_text(rit_innehall, encoding="utf-8")

    # 1. Torrkörning (terminaltext): visar nuläges-diff utan att ändra projekt.json
    rc_torr = floden_main(
        [
            "projekt",
            "flytta",
            pid,
            "--till",
            ref2,
            "--torrkor",
            "--projektrot",
            str(projektrot),
            "--georot",
            str(geo_rot),
        ]
    )
    ut_torr = capsys.readouterr()
    assert rc_torr == 0, ut_torr.err
    assert "Torrkörning projektflytt" in ut_torr.out
    assert f"{ref1} → {ref2}" in ut_torr.out
    assert "Byggnader inom avgränsningen: 0 → 1 (Δ +1)" in ut_torr.out
    assert "Markhöjd Δz" in ut_torr.out
    assert "Skyfall" in ut_torr.out
    assert las_projekt(pmapp)["geografi"] == ref1
    assert "flyttlogg" not in las_projekt(pmapp)

    # 2. Torrkörning (JSON)
    rc_torr_json = floden_main(
        [
            "projekt",
            "flytta",
            pid,
            "--till",
            ref2,
            "--torrkor",
            "--projektrot",
            str(projektrot),
            "--georot",
            str(geo_rot),
            "--json",
        ]
    )
    ut_torr_json = capsys.readouterr()
    assert rc_torr_json == 0, ut_torr_json.err
    torr_payload = json.loads(ut_torr_json.out)
    assert torr_payload["torrkor"] is True
    assert torr_payload["fran_geografi"] == ref1
    assert torr_payload["till_geografi"] == ref2
    assert torr_payload["byggnader"]["delta"] == 1
    assert torr_payload["till_sha256"] == sha2

    # 3. Skarp flytt: uppdaterar projekt.json atomiskt, bevarar K50-scenario och skriver flyttlogg
    rc_flytt = floden_main(
        [
            "projekt",
            "flytta",
            pid,
            "--till",
            ref2,
            "--projektrot",
            str(projektrot),
            "--georot",
            str(geo_rot),
        ]
    )
    ut_flytt = capsys.readouterr()
    assert rc_flytt == 0, ut_flytt.err
    assert "Projekt flyttat" in ut_flytt.out
    assert "Flyttlogg: post #1 sparad" in ut_flytt.out

    uppdaterat = las_projekt(pmapp)
    assert uppdaterat["geografi"] == ref2
    assert uppdaterat["geografi_manifest_sha256"] == sha2
    assert len(uppdaterat["flyttlogg"]) == 1
    assert uppdaterat["flyttlogg"][0]["fran_sha256"] == sha1
    assert ritfil.read_text(encoding="utf-8") == rit_innehall
    assert k9_fil.read_text(encoding="utf-8") == '{"andringar": []}\n'

    # 4. Skarp flytt tillbaka med --json och --utford-av
    rc_flytt_json = floden_main(
        [
            "projekt",
            "flytta",
            pid,
            "--till",
            ref1,
            "--projektrot",
            str(projektrot),
            "--georot",
            str(geo_rot),
            "--utford-av",
            "konto-test-1",
            "--json",
        ]
    )
    ut_flytt_json = capsys.readouterr()
    assert rc_flytt_json == 0, ut_flytt_json.err
    flytt_payload = json.loads(ut_flytt_json.out)
    assert flytt_payload["status"] == "flyttat"
    assert flytt_payload["torrkor"] is False
    assert flytt_payload["antal_flyttar"] == 2
    assert flytt_payload["till_geografi"] == ref1
    assert flytt_payload["flyttlogg_post"]["utford_av"] == "konto-test-1"


def test_cli_projekt_flytta_avvisar_sokvagsflykt_och_okand_geografi(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    geo_rot = tmp_path / "geo"
    projektrot = tmp_path / "projekt"
    geo_rot.mkdir()
    projektrot.mkdir()

    rc_escape = floden_main(
        [
            "projekt",
            "flytta",
            "../utanfor",
            "--till",
            "goteborg-test@v2",
            "--torrkor",
            "--projektrot",
            str(projektrot),
            "--georot",
            str(geo_rot),
        ]
    )
    ut_escape = capsys.readouterr()
    assert rc_escape == 2
    assert "ogiltigt projekt-id" in ut_escape.err.lower()

    rc_saknas = floden_main(
        [
            "projekt",
            "flytta",
            "finns-inte",
            "--till",
            "goteborg-test@v99",
            "--torrkor",
            "--projektrot",
            str(projektrot),
            "--georot",
            str(geo_rot),
        ]
    )
    ut_saknas = capsys.readouterr()
    assert rc_saknas == 2
    assert "Fel vid projektflytt" in ut_saknas.err


def test_e6_dokumentordning_och_sanningskalla() -> None:
    """Verifierar Etapp 6A: A12, A17, A18 del 1, A19 och A22/F20 utan procentbetyg."""
    vantar = (REPO / "docs/VANTAR-PA-JOEL.md").read_text(encoding="utf-8")
    for krav_text in (
        "B2",
        "B3",
        "A14",
        "A18",
        "docs/validering/granskningspaket-skyfall-dagsljus/README.md",
        "FLODEN_MCP_UTVECKLINGSLAGE=0",
        "floden-auto-uppdatera.timer",
        "floden-konto-backup.timer",
        "floden konto verifiera-backup --s3",
        "docs/GRENSTADNING.md",
        "src/rapport/amnestext.py",
        "data/gyf/profiler.toml",
        "PR #211",
    ):
        assert krav_text in vantar, f"Saknar '{krav_text}' i docs/VANTAR-PA-JOEL.md"
    assert "GODKÄND (100 %)" not in vantar

    grenar = (REPO / "docs/GRENSTADNING.md").read_text(encoding="utf-8")
    for krav_text in (
        "INGA GRENAR HAR RADERATS",
        "git branch -r --no-merged origin/main",
        "git branch -r --merged origin/main",
        "rapport/ai-resonemang",
        "#211",
        "pågående PR",
        "ersatt/äldre experiment",
        "behåll",
    ):
        assert krav_text in grenar, f"Saknar '{krav_text}' i docs/GRENSTADNING.md"

    arkitektur = (REPO / "docs/ARKITEKTUR.md").read_text(encoding="utf-8")
    pekare = (REPO / "docs/CLAUDE-PROJEKT-PEKARE.md").read_text(encoding="utf-8")
    for dok_namn, text in (
        ("docs/ARKITEKTUR.md", arkitektur),
        ("docs/CLAUDE-PROJEKT-PEKARE.md", pekare),
    ):
        for krav_text in (
            "enda sanningskälla",
            "sankgraf_karna",
            "tvad_karna",
            "nbg1",
            "16 av 16",
            "skiss",
            "F20",
        ):
            assert krav_text in text, f"Saknar '{krav_text}' i {dok_namn}"
        assert "bortval" in text.lower(), (
            f"JAX/Zarr ska tydligt markeras som bortvalda i {dok_namn}"
        )

    agents = (REPO / "AGENTS.md").read_text(encoding="utf-8")
    for krav_text in (
        "A12",
        "annan modellfamilj",
        "Författare",
        "Granskare",
        "Stickprov (människa)",
        "docs/VANTAR-PA-JOEL.md",
    ):
        assert krav_text in agents, f"Saknar '{krav_text}' i AGENTS.md"

    # Metodstatus förblir skiss-klassad (18 av 18 skiss, 0 rapport; inkl. buller.skiss/hybrid).
    with (REPO / "data/mcp/metodstatus.toml").open("rb") as fh:
        metodstatus = tomllib.load(fh)
    metoder = {k: v for k, v in metodstatus.items() if k != "defaults"}
    assert len(metoder) == 18
    assert all(m.get("status") == "skiss" for m in metoder.values())
    assert all(bool(m.get("underlag")) for m in metoder.values())
