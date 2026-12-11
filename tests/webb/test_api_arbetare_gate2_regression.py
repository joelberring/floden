# SPDX-License-Identifier: GPL-3.0-or-later
"""Gate 2-regressionstester för reproducerade brister i Fas 2 (Spår C del 2)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from drift.arbetare import BuntFel, packa_upp_tar_gz_sakert, skapa_deterministisk_tar_gz
from drift.arbetarserver import ArbetarRegister, Pris
from drift.jobbko import JobbKo, OrgKvot
from gemensamt.objektlagring import LokalLagring
from webb.api import FlodenApiApp
from webb.api_arbetare import (
    FLODEN_ARBETARE_API_TOKEN_ENV,
    kan_koa_till_arbetare,
    sparr_orsak_indata_for_arbetare,
)
from webb.api_http import hantera_http

_REPO_ROT = Path(__file__).resolve().parents[2]


_MARK_ASC = (
    "ncols 2\nnrows 2\nxllcorner 0\nyllcorner 0\ncellsize 1\n"
    "NODATA_value -9999\n1 1\n1 1\n"
)


def _skriv_tar_gz_med_medlem(mal: Path, namn: str, data: bytes = b"payload") -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(name=namn)
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    mal.write_bytes(buf.getvalue())
    return mal


def _anrop_http(
    app: FlodenApiApp,
    metod: str,
    sokvag: str,
    payload: dict[str, Any],
    *,
    rubriker: dict[str, str],
) -> tuple[int, dict[str, Any] | None]:
    kropp = json.dumps(payload).encode("utf-8")
    req_rubriker = {"Content-Type": "application/json", **rubriker}
    status, _, body = hantera_http(app, metod, sokvag, req_rubriker, lambda: kropp)
    data = json.loads(body.decode("utf-8")) if body else None
    return status, data


def test_packa_upp_avvisar_dot_slash_traversal(tmp_path: Path) -> None:
    """`./../escape.txt`, `.//../escape.txt` och `./..` måste avvisas med `BuntFel`."""
    for idx, namn in enumerate(["./../escape.txt", ".//../escape.txt", "./.."]):
        arkiv = _skriv_tar_gz_med_medlem(tmp_path / f"trav_{idx}.tar.gz", namn)
        with pytest.raises(BuntFel):
            packa_upp_tar_gz_sakert(arkiv, tmp_path / f"ut_{idx}")


def test_k1_mapp_med_ledningar_fil_och_nasted_stangd_mapp_sparras_vid_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ledningsfil och nästlad stängd underkatalog i K1-bas måste nekas på både kontroll & lease."""
    monkeypatch.setenv(FLODEN_ARBETARE_API_TOKEN_ENV, "tok-reg-k1")
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text('[lagring]\ntyp = "lokal"\nrot = "s3"\n', encoding="utf-8")
    app = FlodenApiApp(
        testsvit_rot=_REPO_ROT / "testsvit",
        konfig_fil=konfig_fil,
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    app._arbetare_lagring = LokalLagring(tmp_path / "s3")
    try:
        oppna = tmp_path / "oppna"
        oppna.mkdir()
        (oppna / "oppenhet.toml").write_text('oppen = true\nlicens = "CC0-1.0"\n', encoding="utf-8")

        # Fall 1: `ledningar.gpkg` inuti annars öppen K1-bas.
        k1_ledn = oppna / "k1_ledn"
        k1_ledn.mkdir()
        (k1_ledn / "mark.asc").write_text(_MARK_ASC, encoding="utf-8")
        (k1_ledn / "ledningar.gpkg").write_text("SECRET", encoding="utf-8")
        f_ledn = oppna / "f_ledn.toml"
        f_ledn.write_text(
            f'kontrakt = "K20/v1"\nfraga_id = "f_ledn"\n'
            f'[scenarier.noll]\nbas = "{k1_ledn}"\n'
            f'[[analyser]]\nid = "a"\nlosare = "skyfall"\n[analyser.indata]\n',
            encoding="utf-8",
        )
        assert sparr_orsak_indata_for_arbetare(
            {"dataklass": "oppet", "fraga_fil": str(f_ledn)}, rot=tmp_path
        ) is not None

        # Fall 2: nästlad undermapp `a/b/oppenhet.toml` (`oppen = false`) i öppen K1-bas.
        k1_deep = oppna / "k1_deep"
        deep = k1_deep / "a" / "b"
        deep.mkdir(parents=True)
        (k1_deep / "mark.asc").write_text(_MARK_ASC, encoding="utf-8")
        (deep / "oppenhet.toml").write_text('oppen = false\norsak = "Stängd"\n', encoding="utf-8")
        (deep / "hemlig.tif").write_text("SECRET", encoding="utf-8")
        f_deep = oppna / "f_deep.toml"
        f_deep.write_text(
            f'kontrakt = "K20/v1"\nfraga_id = "f_deep"\n'
            f'[scenarier.noll]\nbas = "{k1_deep}"\n'
            f'[[analyser]]\nid = "a"\nlosare = "skyfall"\n[analyser.indata]\n',
            encoding="utf-8",
        )
        assert sparr_orsak_indata_for_arbetare(
            {"dataklass": "oppet", "fraga_fil": str(f_deep)}, rot=tmp_path
        ) is not None

        ko = app.fragor._jobbko()
        ko.lagg_till(
            "org1", "k1", "p1", "2d", {"dataklass": "oppet", "fraga_fil": str(f_ledn)}, 0.0
        )
        ko.lagg_till(
            "org1", "k1", "p1", "2d", {"dataklass": "oppet", "fraga_fil": str(f_deep)}, 0.0
        )
        st, _ = _anrop_http(
            app,
            "POST",
            "/api/arbetare/lease",
            {"arbetare_id": "arb-1"},
            rubriker={"Authorization": "Bearer tok-reg-k1"},
        )
        assert st == 204
    finally:
        app.stang()


def test_k46_manifest_utan_oppen_for_mcp_och_licens_sparras_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K46-manifest utan `oppen_for_mcp = true` eller utan öppen licens på källa måste spärras."""
    monkeypatch.setenv(FLODEN_ARBETARE_API_TOKEN_ENV, "tok-reg-k46")
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text('[lagring]\ntyp = "lokal"\nrot = "s3"\n', encoding="utf-8")
    app = FlodenApiApp(
        testsvit_rot=_REPO_ROT / "testsvit",
        konfig_fil=konfig_fil,
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    app._arbetare_lagring = LokalLagring(tmp_path / "s3")
    try:
        oppna = tmp_path / "oppna"
        oppna.mkdir()
        (oppna / "oppenhet.toml").write_text('oppen = true\nlicens = "CC0-1.0"\n', encoding="utf-8")
        k1 = oppna / "k1"
        k1.mkdir()
        (k1 / "mark.asc").write_text(_MARK_ASC, encoding="utf-8")
        ver = oppna / "geo" / "stad" / "v1"
        ver.mkdir(parents=True)
        manifest = ver / "manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "kontrakt": "K46",
                    "id": "stad",
                    "version": "v1",
                    "kallor": {"baskarta": {"kalla": "stadens_baskarta"}},
                }
            ),
            encoding="utf-8",
        )
        fraga = oppna / "f_k46.toml"
        fraga.write_text(
            f'kontrakt = "K20/v1"\nfraga_id = "f_k46"\n'
            f'[scenarier.noll]\nbas = "{k1}"\n'
            f'[[analyser]]\nid = "a"\nlosare = "skyfall"\n'
            f'[analyser.indata]\ngeografi = "{manifest}"\n',
            encoding="utf-8",
        )
        assert sparr_orsak_indata_for_arbetare(
            {"dataklass": "oppet", "fraga_fil": str(fraga)}, rot=tmp_path
        ) is not None

        ko = app.fragor._jobbko()
        ko.lagg_till("org1", "k1", "p1", "2d", {"dataklass": "oppet", "fraga_fil": str(fraga)}, 0.0)
        st, _ = _anrop_http(
            app,
            "POST",
            "/api/arbetare/lease",
            {"arbetare_id": "arb-1"},
            rubriker={"Authorization": "Bearer tok-reg-k46"},
        )
        assert st == 204
    finally:
        app.stang()


def test_budget_995_eur_delad_over_klasser_och_max_livslangd_nekar_ko(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`9.95 €` bokfört (delat tak) eller körtid > `max_livslangd_s` måste nekas oavsett klass."""
    ko = JobbKo(tmp_path / "ko.sqlite", standard_kvot=OrgKvot(50, 0.0))
    nu = datetime.now(UTC).timestamp()
    monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
    monkeypatch.setenv("FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD", "10")

    # Körtid över max_livslangd_s (3 h = 10800 s) måste alltid nekas, även utan prisrad.
    ok_tid, _ = kan_koa_till_arbetare(ko, uppskattad_tid_s=999_999.0, nu=nu)
    assert not ok_tid

    # Klass "liten" har förbrukat 9.95 EUR denna månad och har känt pris 0.06 EUR/h.
    # Klass "stor" delar samma 10 EUR-månadstak och får inte släppas igenom.
    ko.bokfor_serverenhet("srv-liten", "liten", 1, nu, 9_950_000)
    ArbetarRegister(ko).reservera_start(
        "srv-liten",
        "liten",
        Pris(60_000, 3600, 60_000, 0, "test"),
        nu - 100,
        godkannande_id=None,
    )
    ok_stor, _ = kan_koa_till_arbetare(ko, uppskattad_tid_s=120.0, klass="stor", nu=nu)
    assert not ok_stor


def test_slutfor_muterar_inte_utmapp_nar_ko_slutfor_misslyckas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Om `ko.slutfor` nekas (t.ex. PII -> 422) får `utmapp/resultat` inte muteras på disk."""
    monkeypatch.setenv(FLODEN_ARBETARE_API_TOKEN_ENV, "tok-reg-slutfor")
    korning_id = "2026-12-11_120000_reg01"
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text('[lagring]\ntyp = "lokal"\nrot = "s3"\n', encoding="utf-8")
    app = FlodenApiApp(
        testsvit_rot=_REPO_ROT / "testsvit",
        konfig_fil=konfig_fil,
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    lagring = LokalLagring(tmp_path / "s3")
    app._arbetare_lagring = lagring
    try:
        kmapp = tmp_path / "korningar" / korning_id
        kmapp.mkdir(parents=True)
        (kmapp / "korning.json").write_text(
            json.dumps({"korning_id": korning_id, "status": "ko", "fraga": "x"}),
            encoding="utf-8",
        )
        oppna = tmp_path / "oppna"
        oppna.mkdir()
        (oppna / "oppenhet.toml").write_text('oppen = true\nlicens = "CC0-1.0"\n', encoding="utf-8")
        k1 = oppna / "k1"
        k1.mkdir()
        (k1 / "mark.asc").write_text(_MARK_ASC, encoding="utf-8")
        fraga = oppna / "f.toml"
        fraga.write_text(
            f'kontrakt = "K20/v1"\nfraga_id = "reg"\n'
            f'[scenarier.noll]\nbas = "{k1}"\n'
            f'[[analyser]]\nid = "a"\nlosare = "skyfall"\n[analyser.indata]\n',
            encoding="utf-8",
        )
        ko = app.fragor._jobbko()
        jobb = ko.lagg_till(
            "org1",
            "k1",
            "p1",
            "2d",
            {"dataklass": "oppet", "fraga_fil": str(fraga), "korning_id": korning_id},
            0.0,
        )
        auth = {"Authorization": "Bearer tok-reg-slutfor"}
        st_l, ld = _anrop_http(
            app, "POST", "/api/arbetare/lease", {"arbetare_id": "arb-1"}, rubriker=auth
        )
        assert st_l == 200 and ld is not None
        res_nyckel = ld["resultat_url"]["nyckel"]

        res_src = tmp_path / "res_src"
        (res_src / "resultat").mkdir(parents=True)
        (res_src / "resultat" / "sammanstallning.json").write_text('{"ok": true}', encoding="utf-8")
        res_tar = tmp_path / "res.tar.gz"
        res_sha, _ = skapa_deterministisk_tar_gz(res_src, res_tar)
        lagring.ladda_upp_fil(res_tar, res_nyckel)
        assert hashlib.sha256(res_tar.read_bytes()).hexdigest() == res_sha

        st_s, _ = _anrop_http(
            app,
            "POST",
            f"/api/arbetare/jobb/{jobb.jobb_id}/slutfor",
            {
                "arbetare_id": "arb-1",
                "resultat_nyckel": res_nyckel,
                "resultat_sha256": res_sha,
                "resultat_meta": {"epost": "leaked@example.com"},
            },
            rubriker=auth,
        )
        assert st_s == 422
        assert not (kmapp / "resultat" / "sammanstallning.json").exists()
    finally:
        app.stang()
