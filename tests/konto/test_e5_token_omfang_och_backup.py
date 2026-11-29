# ruff: noqa: E501
"""Tester för Etapp 5 (A14 + A15): SQLite v8→v9-migrering för `mcp_token.omfang`,
CLI `floden konto mcp-token --omfang` samt automatiskt återläsningsprov `floden konto verifiera-backup --s3`.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from floden.cli import main as floden_main
from gemensamt.objektlagring import LokalLagring
from konto import databas as db_modul
from konto.backup import BackupFel, skapa_backup, verifiera_backup, verifiera_senaste_backup
from konto.databas import Databas
from konto.mcptoken import McpTokenFel, McpTokenForrad, hash_token, ny_token
from konto.register import Register

_SYNTETISK_EPOST = "test.utredare@exempel.test"
_SYNTETISKT_NAMN = "Test Utredare"


def _bygg_v8_databas_med_gamla_tokens(sokvag: Path) -> tuple[str, str, str, str, str, str]:
    """Bygger en v8-kontodatabas utan `mcp_token.omfang`-kolumn med både superadmin- och vanligt konto."""
    c = sqlite3.connect(sokvag)
    c.execute("PRAGMA foreign_keys = ON")
    for skript in db_modul.MIGRERINGAR[:8]:
        for sats in skript.split(";\n"):
            if sats.strip():
                c.execute(sats)
    c.execute("PRAGMA user_version = 8")
    kolumner_fore = {r[1] for r in c.execute("PRAGMA table_info(mcp_token)").fetchall()}
    assert "omfang" not in kolumner_fore

    sup_konto_id = "a" * 32
    sup_token_id = "b" * 32
    sup_token = ny_token()
    vanlig_konto_id = "d" * 32
    vanlig_token_id = "e" * 32
    vanlig_token = ny_token()
    c.execute(
        "INSERT INTO konto (id, epost, epost_verifierad, namn, skapad, superadmin)"
        " VALUES (?, ?, 1, ?, 100, 1)",
        (sup_konto_id, _SYNTETISK_EPOST, _SYNTETISKT_NAMN),
    )
    c.execute(
        "INSERT INTO konto (id, epost, epost_verifierad, namn, skapad, superadmin)"
        " VALUES (?, ?, 1, ?, 100, 0)",
        (vanlig_konto_id, "vanlig.utredare@exempel.test", "Vanlig Utredare"),
    )
    c.execute(
        "INSERT INTO mcp_token (id, konto_id, namn, token_hash, slutar_pa, skapad)"
        " VALUES (?, ?, ?, ?, ?, 101)",
        (sup_token_id, sup_konto_id, "Gammal drifts-token", hash_token(sup_token), sup_token[-4:]),
    )
    c.execute(
        "INSERT INTO mcp_token (id, konto_id, namn, token_hash, slutar_pa, skapad)"
        " VALUES (?, ?, ?, ?, ?, 102)",
        (
            vanlig_token_id,
            vanlig_konto_id,
            "Gammal utredar-token",
            hash_token(vanlig_token),
            vanlig_token[-4:],
        ),
    )
    c.commit()
    c.close()
    return sup_konto_id, sup_token_id, sup_token, vanlig_konto_id, vanlig_token_id, vanlig_token


def test_sqlite_migrering_v8_till_v9_ar_idempotent_och_ger_sakra_forval(tmp_path: Path) -> None:
    """Äldre DB utan `omfang`: superadmin-kontos token får `'superadmin'`, vanligt kontos token
    får `'utredare'` (aldrig latent privilegieeskalering), och nyutfärdade får alltid `'utredare'`."""
    db_fil = tmp_path / "gammal_v8.sqlite"
    (
        konto_id,
        token_id,
        gammal_token,
        vanlig_konto_id,
        vanlig_token_id,
        vanlig_gammal_token,
    ) = _bygg_v8_databas_med_gamla_tokens(db_fil)

    # 1. Första öppning: migrerar v8 -> v9
    db = Databas(db_fil)
    with db.lasning() as c:
        assert int(c.execute("PRAGMA user_version").fetchone()[0]) == 9
        rad_sup = c.execute("SELECT omfang FROM mcp_token WHERE id = ?", (token_id,)).fetchone()
        rad_van = c.execute(
            "SELECT omfang FROM mcp_token WHERE id = ?", (vanlig_token_id,)
        ).fetchone()
        assert rad_sup is not None and rad_sup["omfang"] == "superadmin"
        assert rad_van is not None and rad_van["omfang"] == "utredare"
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []

    reg = Register(db)
    forrad = McpTokenForrad(reg)

    # Befintlig superadmin-token -> 'superadmin'; vanligt kontos befintliga token -> 'utredare'!
    assert forrad.verifiera_med_omfang(gammal_token) == (konto_id, token_id, "superadmin")
    assert forrad.verifiera_med_omfang(vanlig_gammal_token) == (
        vanlig_konto_id,
        vanlig_token_id,
        "utredare",
    )
    # Även om det vanliga kontot senare befordras till superadmin förblir dess gamla token 'utredare'!
    reg.ge_superadmin(vanlig_konto_id)
    assert forrad.verifiera_med_omfang(vanlig_gammal_token) == (
        vanlig_konto_id,
        vanlig_token_id,
        "utredare",
    )

    # Nyutfärdad token utan angivet omfang får säkert förval 'utredare'!
    ny_utr = forrad.skapa(konto_id, "Ny agent")
    assert ny_utr["omfang"] == "utredare"
    assert forrad.verifiera_med_omfang(ny_utr["token"]) == (konto_id, ny_utr["id"], "utredare")

    ny_las = forrad.skapa(konto_id, "Läsagent", omfang="lasare")
    assert ny_las["omfang"] == "lasare"
    assert forrad.verifiera_med_omfang(ny_las["token"]) == (konto_id, ny_las["id"], "lasare")

    # Rå SQL-INSERT utan omfang får tabellens DEFAULT 'utredare', och ogiltigt omfang nekas av CHECK.
    ra_token = ny_token()
    with db.transaktion() as c:
        c.execute(
            "INSERT INTO mcp_token (id, konto_id, namn, token_hash, slutar_pa, skapad)"
            " VALUES ('c1', ?, 'Rå', ?, ?, 200)",
            (konto_id, hash_token(ra_token), ra_token[-4:]),
        )
        assert c.execute("SELECT omfang FROM mcp_token WHERE id = 'c1'").fetchone()[0] == "utredare"
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO mcp_token (id, konto_id, namn, token_hash, slutar_pa, skapad, omfang)"
                " VALUES ('c2', ?, 'Ogiltig', 'h2', 'xxxx', 201, 'root')",
                (konto_id,),
            )

    # 2. Idempotens: öppna igen + även om user_version återställs till 8 bevaras befintliga omfång!
    Databas(db_fil)
    with db.transaktion() as c:
        c.execute("PRAGMA user_version = 8")
    db2 = Databas(db_fil)
    with db2.lasning() as c:
        assert int(c.execute("PRAGMA user_version").fetchone()[0]) == 9
        omfang_map = {
            str(r["id"]): str(r["omfang"])
            for r in c.execute("SELECT id, omfang FROM mcp_token").fetchall()
        }
    assert omfang_map[token_id] == "superadmin"
    assert omfang_map[vanlig_token_id] == "utredare"
    assert omfang_map[ny_utr["id"]] == "utredare"
    assert omfang_map[ny_las["id"]] == "lasare"
    assert omfang_map["c1"] == "utredare"


def test_cli_mcp_token_omfang_och_noll_pii_i_lista(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`floden konto mcp-token skapa/lista/aterkalla` stöder `--omfang` (förval `utredare`)
    och visar `omfang` utan hemligheter eller PII."""
    db_fil = tmp_path / "konto.sqlite"
    db = Databas(db_fil)
    reg = Register(db)
    sup_id = reg.forbered_konto("super.cli@exempel.test")
    reg.ge_superadmin(sup_id)
    vanlig_id = reg.forbered_konto(_SYNTETISK_EPOST)
    with db.transaktion() as c:
        c.execute("UPDATE konto SET namn = ? WHERE id = ?", (_SYNTETISKT_NAMN, vanlig_id))

    # 1. Skapa utan --omfang -> förval 'utredare'
    rc = floden_main(
        [
            "konto",
            "mcp-token",
            "skapa",
            "--konto",
            sup_id,
            "--namn",
            "Agent-Standard",
            "--db",
            str(db_fil),
            "--json",
        ]
    )
    assert rc == 0
    svar_utr = json.loads(capsys.readouterr().out)
    assert svar_utr["ok"] is True and svar_utr["omfang"] == "utredare"
    tok_utr = str(svar_utr["token"])

    # 2. Skapa med --omfang lasare & --omfang superadmin
    rc_l = floden_main(
        [
            "konto",
            "mcp-token",
            "skapa",
            "--konto",
            vanlig_id,
            "--namn",
            "Lasare-CLI",
            "--omfang",
            "lasare",
            "--db",
            str(db_fil),
            "--json",
        ]
    )
    assert rc_l == 0
    svar_las = json.loads(capsys.readouterr().out)
    assert svar_las["omfang"] == "lasare"
    tok_las = str(svar_las["token"])

    rc_s = floden_main(
        [
            "konto",
            "mcp-token",
            "skapa",
            "--konto",
            sup_id,
            "--namn",
            "Super-CLI",
            "--omfang",
            "superadmin",
            "--db",
            str(db_fil),
            "--json",
        ]
    )
    assert rc_s == 0
    svar_sup = json.loads(capsys.readouterr().out)
    assert svar_sup["omfang"] == "superadmin"
    tok_sup = str(svar_sup["token"])

    # 3. Icke-superadmin nekas --omfang superadmin (slutkod 2)
    rc_nek = floden_main(
        [
            "konto",
            "mcp-token",
            "skapa",
            "--konto",
            vanlig_id,
            "--namn",
            "Eskalering",
            "--omfang",
            "superadmin",
            "--db",
            str(db_fil),
            "--json",
        ]
    )
    assert rc_nek == 2
    nek_out = capsys.readouterr()
    assert json.loads(nek_out.out)["ok"] is False
    assert "superadmin" in nek_out.err.lower()

    # 4. Lista (text + JSON): visar omfang, ALDRIG token-hemligheter, hashar eller PII!
    rc_txt = floden_main(["konto", "mcp-token", "lista", "--db", str(db_fil)])
    assert rc_txt == 0
    txt_out = capsys.readouterr().out
    assert "omfang=utredare" in txt_out
    assert "omfang=lasare" in txt_out
    assert "omfang=superadmin" in txt_out

    rc_js = floden_main(["konto", "mcp-token", "lista", "--db", str(db_fil), "--json"])
    assert rc_js == 0
    js_out = capsys.readouterr().out
    lista = json.loads(js_out)
    assert lista["ok"] is True and len(lista["tokens"]) == 3
    assert {t["omfang"] for t in lista["tokens"]} == {"lasare", "utredare", "superadmin"}

    kombinerad = txt_out + js_out
    for hemligt in (
        tok_utr,
        tok_las,
        tok_sup,
        hash_token(tok_utr),
        hash_token(tok_las),
        hash_token(tok_sup),
        _SYNTETISK_EPOST,
        _SYNTETISKT_NAMN,
        "super.cli@exempel.test",
    ):
        assert hemligt not in kombinerad

    # 5. Återkalla token via CLI
    rc_a = floden_main(
        [
            "konto",
            "mcp-token",
            "aterkalla",
            "--konto",
            vanlig_id,
            svar_las["id"],
            "--db",
            str(db_fil),
            "--json",
        ]
    )
    assert rc_a == 0
    assert json.loads(capsys.readouterr().out)["status"] == "aterkallad"
    assert McpTokenForrad(reg).verifiera(tok_las) is None

    # Direkt McpTokenForrad validering av ogiltigt omfang
    with pytest.raises(McpTokenFel) as fel:
        McpTokenForrad(reg).skapa(sup_id, "Fel", omfang="admin")
    assert fel.value.kod == "ogiltigt" and fel.value.status == 400


def test_verifiera_senaste_backup_s3_frisk_och_korrupt_rensar_tempkatalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A15: återläsningsprov mot S3/lokal backup verifierar frisk kopia (PASS), fäller skadad
    kopia (FAIL), kontrollerar `konto` & `projekt` (0 PII) och raderar tempkatalogen i `finally`."""
    db_fil = tmp_path / "konto.sqlite"
    db = Databas(db_fil)
    reg = Register(db)
    konto_id = reg.forbered_konto(_SYNTETISK_EPOST)
    with db.transaktion() as c:
        c.execute("UPDATE konto SET namn = ? WHERE id = ?", (_SYNTETISKT_NAMN, konto_id))
    org_id = reg.skapa_organisation("Göteborg Test", agare=konto_id)
    reg.skapa_projekt(org_id, "Haga testprojekt")

    s3_rot = tmp_path / "mock_s3"
    lagring = LokalLagring(s3_rot)
    lokal_mapp = tmp_path / "lokala_backuper"
    tmp_foralder = tmp_path / "tmp_prov"

    # Skapa två backuper i S3 så vi även verifierar att SENASTE väljs!
    t1 = datetime(2026, 11, 29, 10, 0, 0, tzinfo=UTC)
    t2 = t1 + timedelta(hours=1)
    skapa_backup(db_fil, lokal_mapp, objektlagring=lagring, nu=t1)
    reg.skapa_projekt(org_id, "Lindholmen testprojekt")
    res_senaste = skapa_backup(db_fil, lokal_mapp, objektlagring=lagring, nu=t2)

    # 1. Frisk S3-backup -> PASS, 2 projekt + 1 konto, 0 PII, tempkatalog raderad i finally!
    prov = verifiera_senaste_backup(objektlagring=lagring, tmp_rot_foralder=tmp_foralder)
    assert prov.ok is True
    assert prov.kalla == "s3"
    assert prov.filnamn == res_senaste.backup_fil.name
    assert prov.manifest_verifierat is True
    assert prov.sha256 == res_senaste.sha256
    assert prov.integrity_check == "ok"
    assert prov.foreign_key_check_ok is True
    assert prov.konto_rader == 1
    assert prov.projekt_rader == 2
    assert list(tmp_foralder.iterdir()) == []  # tempkatalog raderad i finally!
    prov_json = json.dumps(prov.till_dict(), ensure_ascii=False)
    assert _SYNTETISK_EPOST not in prov_json and _SYNTETISKT_NAMN not in prov_json

    # 2. CLI `floden konto verifiera-backup --s3 --json` -> exit 0, 0 PII
    monkeypatch.setenv("FLODEN_LAGRING_ROT", str(s3_rot))
    monkeypatch.delenv("FLODEN_S3_TYP", raising=False)
    rc_s3 = floden_main(["konto", "verifiera-backup", "--s3", "--json"])
    assert rc_s3 == 0
    out_s3 = capsys.readouterr().out
    data_s3: dict[str, Any] = json.loads(out_s3)
    assert data_s3["ok"] is True
    assert data_s3["kalla"] == "s3"
    assert data_s3["konto_rader"] == 1 and data_s3["projekt_rader"] == 2
    assert _SYNTETISK_EPOST not in out_s3 and _SYNTETISKT_NAMN not in out_s3

    # 3. Lokal mapp via CLI `floden konto verifiera-backup --mapp ... --json` -> exit 0
    rc_lok = floden_main(["konto", "verifiera-backup", "--mapp", str(lokal_mapp), "--json"])
    assert rc_lok == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # 4. Saknad `projekt`-tabell -> FAIL (obligatorisk tabell saknas)
    utan_projekt = tmp_path / "utan_projekt.sqlite"
    c_u = sqlite3.connect(utan_projekt)
    c_u.execute("CREATE TABLE konto (id TEXT PRIMARY KEY)")
    c_u.commit()
    c_u.close()
    with pytest.raises(BackupFel, match="projekt"):
        verifiera_backup(utan_projekt)

    # 5. Skadad/korrupt fil i S3 -> FAIL (SHA-256-avvikelse) och tempkatalogen raderas ändå i finally!
    s3_db_fil = s3_rot / res_senaste.s3_nycklar[0]
    ra = bytearray(s3_db_fil.read_bytes())
    ra[-1] ^= 0xFF
    s3_db_fil.write_bytes(bytes(ra))

    with pytest.raises(BackupFel, match="SHA-256"):
        verifiera_senaste_backup(objektlagring=lagring, tmp_rot_foralder=tmp_foralder)
    assert list(tmp_foralder.iterdir()) == []  # tempkatalog raderad även vid fel!

    # 6. Även utan manifest upptäcks korrupta SQLite-sidor (CLI exit 2, ok=false)!
    (s3_rot / res_senaste.s3_nycklar[1]).unlink()
    korrupt = bytearray(s3_db_fil.read_bytes())
    for i in range(100, min(len(korrupt), 4096)):
        korrupt[i] = 0x55
    s3_db_fil.write_bytes(bytes(korrupt))

    rc_fail = floden_main(["konto", "verifiera-backup", "--s3", "--json"])
    assert rc_fail == 2
    fail_cap = capsys.readouterr()
    assert json.loads(fail_cap.out)["ok"] is False
    assert "misslyckades" in fail_cap.err.lower()
