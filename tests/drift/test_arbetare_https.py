# SPDX-License-Identifier: GPL-3.0-or-later
"""Tester för HTTPS-pull-arbetare och säker deterministisk bunthantering (fas 2A)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from drift.arbetare import (
    BuntFel,
    HttpsJobbKlient,
    HttpsJobbKontext,
    HttpsKlientFel,
    LeasatHttpsJobb,
    kor_https_arbetare,
    ladda_ner_fil_sakert,
    packa_upp_tar_gz_sakert,
    skapa_deterministisk_tar_gz,
)
from drift.arbetare_cli import JobbKorUtfall
from floden.cli import main
from gemensamt.objektlagring import LokalLagring
from webb.api import FlodenApiApp
from webb.api_arbetare import FLODEN_ARBETARE_API_TOKEN_ENV
from webb.api_http import bygg_http_server

_REPO_ROT = Path(__file__).resolve().parents[2]


def _skapa_oppet_projekt(tmp_path: Path, *, korning_id: str) -> tuple[FlodenApiApp, Path]:
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text(
        '[lagring]\ntyp = "lokal"\nrot = "s3_lager"\n',
        encoding="utf-8",
    )
    app = FlodenApiApp(
        testsvit_rot=_REPO_ROT / "testsvit",
        konfig_fil=konfig_fil,
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )
    app._arbetare_lagring = LokalLagring(tmp_path / "s3_lager")

    kmapp = tmp_path / "korningar" / korning_id
    kmapp.mkdir(parents=True, exist_ok=True)
    (kmapp / "korning.json").write_text(
        json.dumps(
            {
                "korning_id": korning_id,
                "status": "ko",
                "fraga": "https-test",
                "start": None,
                "slut": None,
                "fel": None,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    oppna = tmp_path / "oppna"
    oppna.mkdir(parents=True, exist_ok=True)
    (oppna / "oppenhet.toml").write_text('oppen = true\nlicens = "CC0-1.0"\n', encoding="utf-8")
    k1 = oppna / "k1_bas"
    k1.mkdir(parents=True, exist_ok=True)
    (k1 / "mark.asc").write_text(
        "ncols 2\nnrows 2\nxllcorner 0\nyllcorner 0\ncellsize 1\n"
        "NODATA_value -9999\n1.0 1.0\n1.0 1.0\n",
        encoding="utf-8",
    )
    fraga = oppna / "fraga.toml"
    fraga.write_text(
        "\n".join(
            [
                'kontrakt = "K20/v1"',
                'fraga_id = "https_e2e"',
                'beskrivning = "HTTPS-e2e"',
                "",
                "[scenarier.noll]",
                f'bas = "{k1}"',
                "",
                "[[analyser]]",
                'id = "skyfall_1"',
                'losare = "skyfall"',
                "[analyser.indata]",
            ]
        ),
        encoding="utf-8",
    )
    return app, fraga


def test_deterministisk_tar_gz_och_symlank_avvisad(tmp_path: Path) -> None:
    mapp_a = tmp_path / "a"
    mapp_b = tmp_path / "b"
    for m in (mapp_a, mapp_b):
        (m / "under").mkdir(parents=True)
        (m / "under" / "x.txt").write_text("hej", encoding="utf-8")
        (m / "rot.json").write_text('{"v": 1}', encoding="utf-8")

    # Olika tidsstämplar måste ändå ge identiska .tar.gz-byte.
    os.utime(mapp_b / "rot.json", (1_500_000_000, 1_500_000_000))
    os.utime(mapp_b / "under" / "x.txt", (1_600_000_000, 1_600_000_000))

    tar_a = tmp_path / "a.tar.gz"
    tar_b = tmp_path / "b.tar.gz"
    sha_a, size_a = skapa_deterministisk_tar_gz(mapp_a, tar_a)
    sha_b, size_b = skapa_deterministisk_tar_gz(mapp_b, tar_b)
    assert sha_a == sha_b
    assert size_a == size_b
    assert tar_a.read_bytes() == tar_b.read_bytes()

    # Symlänkar i källmappen ska avvisas hårt.
    (mapp_a / "lank").symlink_to(mapp_a / "rot.json")
    with pytest.raises(BuntFel, match="Symlänk"):
        skapa_deterministisk_tar_gz(mapp_a, tmp_path / "fel.tar.gz")


def test_packa_upp_avvisar_traversal_lankar_specialfiler_och_tarbomb(tmp_path: Path) -> None:
    def _bygg_ond_tar(namn: str, typ: bytes = tarfile.REGTYPE, linkname: str = "") -> Path:
        p = tmp_path / f"ond_{abs(hash((namn, typ)))}.tar.gz"
        with tarfile.open(p, "w:gz") as tar:
            info = tarfile.TarInfo(name=namn)
            info.type = typ
            info.linkname = linkname
            if typ == tarfile.REGTYPE:
                data = b"payload"
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                tar.addfile(info)
        return p

    for ond in [
        _bygg_ond_tar("../escape.txt"),
        _bygg_ond_tar("/etc/passwd"),
        _bygg_ond_tar("a\\b.txt"),
        _bygg_ond_tar("C:win.txt"),
        _bygg_ond_tar("sym", tarfile.SYMTYPE, "/etc/passwd"),
        _bygg_ond_tar("hard", tarfile.LNKTYPE, "rot.txt"),
        _bygg_ond_tar("fifo", tarfile.FIFOTYPE),
    ]:
        with pytest.raises(BuntFel):
            packa_upp_tar_gz_sakert(ond, tmp_path / "ut_ond")

    # SHA-256-avvikelse.
    kalla = tmp_path / "ren"
    kalla.mkdir()
    (kalla / "f.bin").write_bytes(b"A" * 1024)
    arkiv = tmp_path / "ren.tar.gz"
    skapa_deterministisk_tar_gz(kalla, arkiv)
    with pytest.raises(BuntFel, match="SHA-256"):
        packa_upp_tar_gz_sakert(arkiv, tmp_path / "ut_sha", forvantad_sha256="0" * 64)

    # Strömmande tar-bomb (uppackat tak överskrids innan filen skrivits klart).
    with pytest.raises(BuntFel, match="överskrider"):
        packa_upp_tar_gz_sakert(arkiv, tmp_path / "ut_tak", max_uppackad_bytes=512)

    # Överskrid max komprimerade byte i nedladdning.
    with pytest.raises(BuntFel, match="maxstorlek"):
        ladda_ner_fil_sakert(
            arkiv.as_uri(),
            tmp_path / "dl.tar.gz",
            max_bytes=10,
            tillat_file_uri=True,
        )


def test_klient_https_tvang_och_token_redaktering() -> None:
    hemlig = "sk-super-hemlig-token-999"
    with pytest.raises(HttpsKlientFel, match="HTTPS"):
        HttpsJobbKlient("http://drift.example.com", hemlig)

    def _oppnare_som_lacker_token(req: Any, _timeout: float) -> Any:
        auth = req.get_header("Authorization") or ""
        raise OSError(f"anslutning nekad med header {auth}")

    klient = HttpsJobbKlient(
        "https://drift.example.com",
        hemlig,
        oppnare=_oppnare_som_lacker_token,
    )
    assert hemlig not in repr(klient)
    with pytest.raises(HttpsKlientFel) as exc_info:
        klient.leasa_nasta("arb-1")
    assert hemlig not in str(exc_info.value)


def test_e2e_https_roundtrip_heartbeat_och_nedstangning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "e2e-https-token-secret"
    monkeypatch.setenv(FLODEN_ARBETARE_API_TOKEN_ENV, token)
    korning_id = "2026-12-11_130000_e2e01"
    app, fraga = _skapa_oppet_projekt(tmp_path, korning_id=korning_id)
    ko = app.fragor._jobbko()
    ko.satt_kvot("org1", max_aktiva_jobb=5, manadsbudget_sek=100.0)
    jobb = ko.lagg_till(
        "org1",
        "konto1",
        "p1",
        "2d",
        {"dataklass": "oppet", "fraga_fil": str(fraga), "korning_id": korning_id},
        0.0,
        max_forsok=3,
    )

    server = bygg_http_server(app, "127.0.0.1", 0)
    port = server.server_address[1]
    trad = threading.Thread(target=server.serve_forever, daemon=True)
    trad.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        klient = HttpsJobbKlient(
            base_url,
            token,
            tillat_osaker_http=True,
            tillat_file_uri=True,
        )

        # Körning 1: full roundtrip inkl. heartbeat & resultatuppladdning.
        def _exekverare(
            leasat: LeasatHttpsJobb,
            indata_mapp: Path,
            ut_mapp: Path,
            kontext: HttpsJobbKontext,
        ) -> JobbKorUtfall:
            assert (indata_mapp / "fraga.json").is_file()
            time.sleep(0.3)  # låter minst en heartbeat trigga
            (ut_mapp / "resultat").mkdir(parents=True, exist_ok=True)
            (ut_mapp / "resultat" / "djup.json").write_text(
                json.dumps({"max_djup_m": 0.42, "jobb": leasat.jobb_id}),
                encoding="utf-8",
            )
            return JobbKorUtfall(
                faktisk_kostnad_sek=0.75,
                resultat_meta={"antal_planjobb": 1},
            )

        res = kor_https_arbetare(
            klient,
            arbetare_id="arb-e2e-1",
            enhet="cpu",
            exekverare=_exekverare,
            en_gang=True,
            lease_s=20,
            heartbeat_intervall_s=0.1,
            installera_signaler=False,
            arbetsrot=tmp_path / "worker_tmp",
        )
        assert res.lagring_typ == "https"
        assert res.avslutningsorsak == "en_gang"
        assert res.antal_klara == 1
        assert res.antal_heartbeats >= 1

        klar_post = ko.hamta_jobb(jobb.jobb_id)
        assert klar_post is not None and klar_post.status == "klar"
        kdoc = json.loads(
            (tmp_path / "korningar" / korning_id / "korning.json").read_text(encoding="utf-8")
        )
        assert kdoc["status"] == "klar"
        ut_fil = tmp_path / "korningar" / korning_id / "resultat" / "djup.json"
        assert ut_fil.is_file()
        assert json.loads(ut_fil.read_text(encoding="utf-8"))["max_djup_m"] == 0.42

        # Körning 2: köa nytt jobb och skicka stop_event under exekvering -> leasen släpps.
        jobb2 = ko.lagg_till(
            "org1",
            "konto1",
            "p1",
            "2d",
            {"dataklass": "oppet", "fraga_fil": str(fraga)},
            0.0,
            max_forsok=3,
        )
        stopp = threading.Event()

        def _avbruten_exekverare(
            _leasat: LeasatHttpsJobb,
            _indata: Path,
            _ut: Path,
            _kontext: HttpsJobbKontext,
        ) -> JobbKorUtfall:
            stopp.set()
            return JobbKorUtfall()

        res2 = kor_https_arbetare(
            klient,
            arbetare_id="arb-e2e-2",
            enhet="cpu",
            exekverare=_avbruten_exekverare,
            en_gang=True,
            stopp_event=stopp,
            installera_signaler=False,
        )
        assert res2.avslutningsorsak == "stoppad"
        assert res2.antal_avbrutna == 1
        post2 = ko.hamta_jobb(jobb2.jobb_id)
        assert post2 is not None and post2.status == "ko"
    finally:
        server.shutdown()
        server.server_close()


def test_cli_lagring_https_kraver_url_och_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(FLODEN_ARBETARE_API_TOKEN_ENV, raising=False)
    monkeypatch.delenv("FLODEN_ARBETARE_SERVER_URL", raising=False)

    assert main(["drift", "arbetare", "--lagring", "https", "--en-gang"]) == 2
    assert "server-url" in capsys.readouterr().err.lower()

    assert (
        main(
            [
                "drift",
                "arbetare",
                "--lagring",
                "https",
                "--server-url",
                "https://drift.example.com",
                "--en-gang",
            ]
        )
        == 2
    )
    assert FLODEN_ARBETARE_API_TOKEN_ENV in capsys.readouterr().err


def test_kontrollsumma_laddaner_och_verifierar(tmp_path: Path) -> None:
    kalla = tmp_path / "src"
    kalla.mkdir()
    (kalla / "a.txt").write_text("innehåll", encoding="utf-8")
    tar_fil = tmp_path / "a.tar.gz"
    sha, storlek = skapa_deterministisk_tar_gz(kalla, tar_fil)

    dl = tmp_path / "dl.tar.gz"
    got_sha, got_size = ladda_ner_fil_sakert(
        tar_fil.as_uri(),
        dl,
        max_bytes=storlek + 100,
        forvantad_sha256=sha,
        tillat_file_uri=True,
    )
    assert got_sha == sha == hashlib.sha256(dl.read_bytes()).hexdigest()
    assert got_size == storlek
