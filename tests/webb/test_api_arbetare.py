# SPDX-License-Identifier: GPL-3.0-or-later
"""Tester för arbetarens pull-API över HTTPS (`/api/arbetare/*`, fas 2A)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import time
from pathlib import Path
from typing import Any

import pytest

from drift.arbetare import packa_upp_tar_gz_sakert, skapa_deterministisk_tar_gz
from drift.arbetarserver import ArbetarRegister, bygg_tidsbegransad_arbetartoken
from gemensamt.objektlagring import LokalLagring, ObjektLagringFel, S3Lagring
from karna.utredning import las_fraga
from webb.api import FlodenApiApp
from webb.api_arbetare import (
    FLODEN_ARBETARE_API_TOKEN_ENV,
    FLODEN_ARBETARE_MAX_RESULTAT_MB_ENV,
    INDATA_PRESIGNED_GILTIG_S,
    RESULTAT_PRESIGNED_GILTIG_S,
    ar_oppna_indata_for_arbetare,
    kan_koa_till_arbetare,
    packa_indatabunt,
    sparr_orsak_indata_for_arbetare,
    verifiera_arbetartoken,
)
from webb.api_http import hantera_http

_REPO_ROT = Path(__file__).resolve().parents[2]


class _MockS3Klient:
    """Enkel S3-mock för att testa presignerade GET/PUT-anrop utan nätverk."""

    def __init__(self) -> None:
        self.objekt: dict[str, bytes] = {}
        self.meta: dict[str, dict[str, str]] = {}
        self.presigned_anrop: list[tuple[str, dict[str, Any], int]] = []

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self.objekt[f"{Bucket}/{Key}"] = bytes(Body)

    def upload_file(
        self,
        filename: str,
        bucket: str,
        key: str,
        ExtraArgs: dict[str, Any] | None = None,
    ) -> None:
        self.objekt[f"{bucket}/{key}"] = Path(filename).read_bytes()
        if ExtraArgs and isinstance(ExtraArgs.get("Metadata"), dict):
            self.meta[f"{bucket}/{key}"] = {
                str(k): str(v) for k, v in ExtraArgs["Metadata"].items()
            }

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        nyckel = f"{bucket}/{key}"
        if nyckel not in self.objekt:
            raise FileNotFoundError(nyckel)
        Path(filename).write_bytes(self.objekt[nyckel])

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        nyckel = f"{Bucket}/{Key}"
        if nyckel not in self.objekt:
            raise FileNotFoundError(nyckel)
        return {"Body": io.BytesIO(self.objekt[nyckel])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        nyckel = f"{Bucket}/{Key}"
        if nyckel not in self.objekt:
            raise FileNotFoundError(nyckel)
        return {
            "ContentLength": len(self.objekt[nyckel]),
            "Metadata": self.meta.get(nyckel, {}),
        }

    def generate_presigned_url(
        self,
        ClientMethod: str,
        Params: dict[str, Any],
        ExpiresIn: int = 3600,
    ) -> str:
        self.presigned_anrop.append((ClientMethod, dict(Params), int(ExpiresIn)))
        return f"https://s3.example.test/{Params['Bucket']}/{Params['Key']}?op={ClientMethod}&exp={ExpiresIn}"


def _skapa_app(tmp_path: Path, *, korning_id: str = "2026-12-11_120000_test01") -> FlodenApiApp:
    # Skapa en minimal projektrot med config.toml så FlodenApiApp kan startas isolerat.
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
    k_mapp = tmp_path / "korningar" / korning_id
    k_mapp.mkdir(parents=True, exist_ok=True)
    (k_mapp / "korning.json").write_text(
        json.dumps(
            {
                "korning_id": korning_id,
                "status": "ko",
                "fraga": "testfraga",
                "start": None,
                "slut": None,
                "fel": None,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return app


def _skapa_oppet_k20_underlag(rot: Path, *, korning_id: str = "2026-12-11_120000_test01") -> Path:
    oppna = rot / "oppna_data"
    oppna.mkdir(parents=True, exist_ok=True)
    (oppna / "oppenhet.toml").write_text(
        'oppen = true\nlicens = "CC0-1.0"\nkalla = "Syntetisk"\n',
        encoding="utf-8",
    )

    k1 = oppna / "k1_bas"
    k1.mkdir(parents=True, exist_ok=True)
    (k1 / "mark.asc").write_text(
        "ncols 2\nnrows 2\nxllcorner 0\nyllcorner 0\ncellsize 1\n"
        "NODATA_value -9999\n10.0 10.0\n10.0 10.0\n",
        encoding="utf-8",
    )

    geo_rot = oppna / "geografi"
    sha_a = hashlib.sha256(b"raster-a").hexdigest()
    lager_dir = geo_rot / "_lager" / sha_a
    lager_dir.mkdir(parents=True, exist_ok=True)
    (lager_dir / "dtm.tif").write_bytes(b"TIF")
    ver_dir = geo_rot / "teststad" / "v1"
    ver_dir.mkdir(parents=True, exist_ok=True)
    manifest = ver_dir / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "kontrakt": "K46",
                "id": "teststad",
                "version": "v1",
                "oppen_for_mcp": True,
                "kallor": {"dtm": {"kalla": "lantmateriet_oppna", "licens": "CC0-1.0"}},
                "lager": {"markmodell": {"sha256": sha_a}},
            }
        ),
        encoding="utf-8",
    )

    k9 = oppna / "k9.geojson"
    k9.write_text('{"type": "FeatureCollection", "features": []}', encoding="utf-8")

    lxml = oppna / "hojd.xml"
    lxml.write_text("<LandXML/>", encoding="utf-8")
    lapp = oppna / "lapp.json"
    lapp.write_text(
        json.dumps({"hojdytor": [{"landxml": "hojd.xml"}]}),
        encoding="utf-8",
    )

    up = oppna / "uppstroms.json"
    up.write_text('{"flode_m3_s": 0.5}', encoding="utf-8")

    fraga = oppna / "fraga.toml"
    fraga.write_text(
        "\n".join(
            [
                'kontrakt = "K20/v1"',
                'fraga_id = "oppet_k20_test"',
                'beskrivning = "Öppen K20-test"',
                "",
                "[scenarier.noll]",
                f'bas = "{k1}"',
                f'k9 = ["{k9}"]',
                f'lappar = ["{lapp}"]',
                "",
                "[[analyser]]",
                'id = "skyfall_1"',
                'losare = "skyfall"',
                "[analyser.indata]",
                f'geografi = "{manifest}"',
                f'extra = "{up}"',
                "[analyser.parametrar]",
                f'uppstroms_forberakning = "{up}"',
            ]
        ),
        encoding="utf-8",
    )
    return fraga


def _ladda_upp_bytes(lagring: LokalLagring, nyckel: str, data: bytes) -> str:
    tmp = lagring.rot / ".tmp_upload.bin"
    tmp.write_bytes(data)
    try:
        return lagring.ladda_upp_fil(tmp, nyckel)
    finally:
        tmp.unlink(missing_ok=True)


def _anrop_http(
    app: FlodenApiApp,
    metod: str,
    sokvag: str,
    payload: dict[str, Any] | None = None,
    *,
    rubriker: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any] | None]:
    kropp = json.dumps(payload or {}).encode("utf-8")
    req_rubriker = {"Content-Type": "application/json", **(rubriker or {})}
    status, resp_rubriker, body = hantera_http(app, metod, sokvag, req_rubriker, lambda: kropp)
    hmap = {k.lower(): v for k, v in resp_rubriker}
    data = json.loads(body.decode("utf-8")) if body else None
    return status, hmap, data


def test_objektlagring_presigned_put_url(tmp_path: Path) -> None:
    lokal = LokalLagring(tmp_path / "lokal")
    _ladda_upp_bytes(lokal, "a/b.tar.gz", b"hej")
    assert lokal.objekt_storlek("a/b.tar.gz") == 3
    put_uri = lokal.presigned_put_url("a/ut.tar.gz", giltig_s=900)
    assert put_uri.startswith("file://")
    with pytest.raises(ObjektLagringFel):
        lokal.presigned_put_url("../flykt.tar.gz")

    mock = _MockS3Klient()
    s3 = S3Lagring(
        endpoint_url="https://s3.example.test",
        bucket="test-hink",
        access_key="ak",
        secret_key="sk",
        prefix="prefix",
        klient=mock,
    )
    url = s3.presigned_put_url("jobb/ut.tar.gz", giltig_s=1800)
    assert "op=put_object" in url
    assert "exp=1800" in url
    assert mock.presigned_anrop[-1] == (
        "put_object",
        {"Bucket": "test-hink", "Key": "prefix/jobb/ut.tar.gz"},
        1800,
    )


def test_arbetare_token_fail_closed_och_ingen_cors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _skapa_app(tmp_path)
    monkeypatch.delenv(FLODEN_ARBETARE_API_TOKEN_ENV, raising=False)

    # 1. Utan env-variabel -> alltid 401 fail-closed (och utan CORS).
    status, hmap, data = _anrop_http(
        app,
        "POST",
        "/api/arbetare/lease",
        {"arbetare_id": "arb-1"},
        rubriker={"Authorization": "Bearer hemlig"},
    )
    assert status == 401
    assert "access-control-allow-origin" not in hmap
    assert data is not None and "status" in data

    # 2. Med satt token: ogiltig/saknad/cookie-enbart -> 401.
    monkeypatch.setenv(FLODEN_ARBETARE_API_TOKEN_ENV, "superhemlig-arbetartoken")
    for bad_headers in [
        {},
        {"Authorization": "Bearer fel-token"},
        {"Cookie": "floden_session=kaka"},
    ]:
        st, hm, _ = _anrop_http(
            app,
            "POST",
            "/api/arbetare/lease",
            {"arbetare_id": "arb-1"},
            rubriker=bad_headers,
        )
        assert st == 401
        assert "access-control-allow-origin" not in hm

    # 3. Rätt råtoken -> 204 (tom kö), fortfarande utan CORS.
    st, hm, _ = _anrop_http(
        app,
        "POST",
        "/api/arbetare/lease",
        {"arbetare_id": "arb-1"},
        rubriker={"Authorization": "Bearer superhemlig-arbetartoken"},
    )
    assert st == 204
    assert "access-control-allow-origin" not in hm

    # 4. Tidsbegränsad HMAC-token verifieras för rätt id, nekas för fel id eller utgången tid.
    nu = time.time()
    timed = bygg_tidsbegransad_arbetartoken(
        "superhemlig-arbetartoken", "arb-hmac-1", 600, nu=nu
    )
    assert timed.startswith("v1.arb-hmac-1.")
    assert (
        verifiera_arbetartoken(
            {"Authorization": f"Bearer {timed}"},
            hemlighet="superhemlig-arbetartoken",
            arbetare_id="arb-hmac-1",
            nu=nu + 10,
        )
        == "arb-hmac-1"
    )
    with pytest.raises(Exception, match="ut"):
        verifiera_arbetartoken(
            {"Authorization": f"Bearer {timed}"},
            hemlighet="superhemlig-arbetartoken",
            nu=nu + 700,
        )
    st_wrong_id, _, _ = _anrop_http(
        app,
        "POST",
        "/api/arbetare/lease",
        {"arbetare_id": "arb-annan"},
        rubriker={"Authorization": f"Bearer {timed}"},
    )
    assert st_wrong_id == 403

    # Tamprad HMAC nekas alltid.
    tampered = timed[:-1] + ("0" if timed[-1] != "0" else "1")
    with pytest.raises(Exception, match="Ogiltig"):
        verifiera_arbetartoken(
            {"Authorization": f"Bearer {tampered}"},
            hemlighet="superhemlig-arbetartoken",
            nu=nu + 10,
        )


def test_ar_oppna_indata_fail_closed_och_packa_bunt(tmp_path: Path) -> None:
    fraga = _skapa_oppet_k20_underlag(tmp_path)
    assert sparr_orsak_indata_for_arbetare(
        {"dataklass": "oppet", "fraga_fil": str(fraga)},
        rot=tmp_path,
    ) is None
    assert ar_oppna_indata_for_arbetare(
        {"dataklass": "oppet", "fraga_fil": str(fraga)},
        rot=tmp_path,
    )

    # Stängd dataklass eller saknad dataklass spärras.
    assert not ar_oppna_indata_for_arbetare(
        {"dataklass": "stangt", "fraga_fil": str(fraga)},
        rot=tmp_path,
    )
    assert not ar_oppna_indata_for_arbetare(
        {"fraga_fil": str(fraga)},
        rot=tmp_path,
    )

    # Packa bunt och kontrollera omskrivna relativa sökvägar via las_fraga.
    bunt, sha, storlek = packa_indatabunt(fraga, tmp_path / "bunt.tar.gz")
    assert len(sha) == 64 and storlek > 0
    uppackad = tmp_path / "uppackad"
    packa_upp_tar_gz_sakert(bunt, uppackad)
    ny_fraga = las_fraga(uppackad / "fraga.json")
    assert ny_fraga.scenarier["noll"].bas == (uppackad / "k1" / "bas_0").resolve()
    assert ny_fraga.scenarier["noll"].k9[0] == (uppackad / "k9" / "0_k9.geojson").resolve()

    # Saknad oppenhet.toml eller ledningsdata eller stängd K46-källa spärras alltid.
    (tmp_path / "oppna_data" / "oppenhet.toml").unlink()
    assert not ar_oppna_indata_for_arbetare(
        {"dataklass": "oppet", "fraga_fil": str(fraga)},
        rot=tmp_path,
    )
    (tmp_path / "oppna_data" / "oppenhet.toml").write_text(
        'oppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    manifest = tmp_path / "oppna_data" / "geografi" / "teststad" / "v1" / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "kontrakt": "K46",
                "id": "teststad",
                "version": "v1",
                "oppen_for_mcp": True,
                "kallor": {"dtm": {"kalla": "lokal_fil"}},
                "lager": {},
            }
        ),
        encoding="utf-8",
    )
    orsak = sparr_orsak_indata_for_arbetare(
        {"dataklass": "oppet", "fraga_fil": str(fraga)},
        rot=tmp_path,
    )
    assert orsak is not None and "lokal" in orsak


def test_lease_heartbeat_slutfor_och_misslyckad_med_s3_mock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLODEN_ARBETARE_API_TOKEN_ENV, "test-token-123")
    korning_id = "2026-12-11_120000_test01"
    app = _skapa_app(tmp_path, korning_id=korning_id)
    mock_s3 = _MockS3Klient()
    app._arbetare_lagring = S3Lagring(
        endpoint_url="https://s3.example.test",
        bucket="floden-test",
        access_key="ak",
        secret_key="sk",
        prefix="prefix",
        klient=mock_s3,
    )

    fraga = _skapa_oppet_k20_underlag(tmp_path, korning_id=korning_id)
    ko = app.fragor._jobbko()

    # Köa ett stängt jobb först och ett öppet jobb efteråt -> stängda ska skippas!
    stangd = tmp_path / "stangd.toml"
    stangd.write_text('titel = "hemlig"', encoding="utf-8")
    ko.lagg_till(
        "org1",
        "konto1",
        "p1",
        "2d",
        {"dataklass": "stangt", "fraga_fil": str(stangd)},
        0.0,
    )
    oppet = ko.lagg_till(
        "org1",
        "konto1",
        "p1",
        "2d",
        {
            "dataklass": "oppet",
            "fraga_fil": str(fraga),
            "korning_id": korning_id,
            "stang_hemlighet": "/var/secret/path",
        },
        0.0,
    )

    auth = {"Authorization": "Bearer test-token-123"}
    st, hmap, lease_data = _anrop_http(
        app,
        "POST",
        "/api/arbetare/lease",
        {"arbetare_id": "arb-s3-1", "lease_s": 120},
        rubriker=auth,
    )
    assert st == 200
    assert "access-control-allow-origin" not in hmap
    assert lease_data is not None
    assert lease_data["jobb_id"] == oppet.jobb_id
    assert "stang_hemlighet" not in lease_data["nyttolast"]
    assert "fraga_fil" not in lease_data["nyttolast"]
    assert lease_data["resultat_url"]["max_giltig_s"] == RESULTAT_PRESIGNED_GILTIG_S

    # Kontrollera korta presigned-TTL (900 s GET, 3600 s PUT).
    get_anrop = [a for a in mock_s3.presigned_anrop if a[0] == "get_object"]
    put_anrop = [a for a in mock_s3.presigned_anrop if a[0] == "put_object"]
    assert get_anrop and get_anrop[-1][2] == INDATA_PRESIGNED_GILTIG_S == 900
    assert put_anrop and put_anrop[-1][2] == RESULTAT_PRESIGNED_GILTIG_S == 3600

    # Heartbeat uppdaterar leasen; fel arbetare får 409.
    st_hb, _, hb_data = _anrop_http(
        app,
        "POST",
        f"/api/arbetare/jobb/{oppet.jobb_id}/heartbeat",
        {"arbetare_id": "arb-s3-1", "lease_s": 240},
        rubriker=auth,
    )
    assert st_hb == 200
    assert hb_data is not None and hb_data["status"] == "pagaende"
    st_hb_fel, _, _ = _anrop_http(
        app,
        "POST",
        f"/api/arbetare/jobb/{oppet.jobb_id}/heartbeat",
        {"arbetare_id": "arb-annan", "lease_s": 240},
        rubriker=auth,
    )
    assert st_hb_fel == 409

    # Bygg resultat.tar.gz med resultat/ + cache/ och lägg i mock S3.
    res_src = tmp_path / "res_src"
    (res_src / "resultat").mkdir(parents=True)
    (res_src / "resultat" / "sammanfattning.json").write_text('{"ok": true}', encoding="utf-8")
    cache_hash = "a" * 64
    cpost = res_src / "cache" / "jobb" / cache_hash[:2] / cache_hash
    cpost.mkdir(parents=True)
    (cpost / ".klar").write_text("klar", encoding="utf-8")
    (cpost / "data.bin").write_bytes(b"1234")
    res_tar = tmp_path / "res.tar.gz"
    res_sha, _ = skapa_deterministisk_tar_gz(res_src, res_tar)

    res_nyckel = lease_data["resultat_url"]["nyckel"]
    mock_s3.put_object(
        Bucket="floden-test",
        Key=f"prefix/{res_nyckel}",
        Body=res_tar.read_bytes(),
    )

    # Fel SHA-256 -> 422
    st_bad_sha, _, _ = _anrop_http(
        app,
        "POST",
        f"/api/arbetare/jobb/{oppet.jobb_id}/slutfor",
        {
            "arbetare_id": "arb-s3-1",
            "resultat_nyckel": res_nyckel,
            "resultat_sha256": "0" * 64,
        },
        rubriker=auth,
    )
    assert st_bad_sha == 422

    # Giltig slutför -> 200 + installerat resultat + sammanfogad cache + korning.json == klar.
    st_ok, _, ok_data = _anrop_http(
        app,
        "POST",
        f"/api/arbetare/jobb/{oppet.jobb_id}/slutfor",
        {
            "arbetare_id": "arb-s3-1",
            "resultat_nyckel": res_nyckel,
            "resultat_sha256": res_sha,
            "faktisk_kostnad_sek": 1.25,
            "matvarden": {"antal_planjobb": 3},
        },
        rubriker=auth,
    )
    assert st_ok == 200
    assert ok_data is not None and ok_data["status"] == "klar"
    assert (tmp_path / "korningar" / korning_id / "resultat" / "sammanfattning.json").is_file()
    assert (app.fragor.cache().rot / "jobb" / cache_hash[:2] / cache_hash / ".klar").is_file()
    kdoc = json.loads(
        (tmp_path / "korningar" / korning_id / "korning.json").read_text(encoding="utf-8")
    )
    assert kdoc["status"] == "klar"


def test_slutfor_avvisar_traversal_och_oversized_och_misslyckad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLODEN_ARBETARE_API_TOKEN_ENV, "tok")
    korning_id = "2026-12-11_120000_fel01"
    app = _skapa_app(tmp_path, korning_id=korning_id)
    app._arbetare_lagring = LokalLagring(tmp_path / "lokal_s3")
    ko = app.fragor._jobbko()

    dummy = tmp_path / "d.json"
    dummy.write_text("{}", encoding="utf-8")
    (tmp_path / "oppenhet.toml").write_text('oppen = true\nlicens = "CC0-1.0"\n', encoding="utf-8")
    jobb = ko.lagg_till(
        "org1",
        "konto1",
        "p1",
        "2d",
        {"dataklass": "oppet", "indata": str(dummy), "korning_id": korning_id},
        0.0,
        max_forsok=2,
    )
    auth = {"Authorization": "Bearer tok"}
    st, _, ld = _anrop_http(
        app, "POST", "/api/arbetare/lease", {"arbetare_id": "arb-1"}, rubriker=auth
    )
    assert st == 200 and ld is not None
    res_nyckel = ld["resultat_url"]["nyckel"]

    # Bygg ond tar.gz med path traversal `../ont.txt`.
    ond_buf = io.BytesIO()
    with tarfile.open(fileobj=ond_buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(name="../ont.txt")
        data = b"pwn"
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    ond_bytes = ond_buf.getvalue()
    _ladda_upp_bytes(app._arbetare_lagring, res_nyckel, ond_bytes)
    ond_sha = hashlib.sha256(ond_bytes).hexdigest()

    st_trav, _, _ = _anrop_http(
        app,
        "POST",
        f"/api/arbetare/jobb/{jobb.jobb_id}/slutfor",
        {"arbetare_id": "arb-1", "resultat_nyckel": res_nyckel, "resultat_sha256": ond_sha},
        rubriker=auth,
    )
    assert st_trav == 422

    # Överskrid maxstorlek via FLODEN_ARBETARE_MAX_RESULTAT_MB -> 413.
    monkeypatch.setenv(FLODEN_ARBETARE_MAX_RESULTAT_MB_ENV, "1")
    stor = b"0" * (1024 * 1024 + 5)
    _ladda_upp_bytes(app._arbetare_lagring, res_nyckel, stor)
    st_big, _, _ = _anrop_http(
        app,
        "POST",
        f"/api/arbetare/jobb/{jobb.jobb_id}/slutfor",
        {
            "arbetare_id": "arb-1",
            "resultat_nyckel": res_nyckel,
            "resultat_sha256": hashlib.sha256(stor).hexdigest(),
        },
        rubriker=auth,
    )
    assert st_big == 413

    # misslyckad med aterko_om_forsok_kvar=True -> status 'ko', fel sanerat.
    st_miss, _, miss_data = _anrop_http(
        app,
        "POST",
        f"/api/arbetare/jobb/{jobb.jobb_id}/misslyckad",
        {
            "arbetare_id": "arb-1",
            "feltext": "rasade för test@example.com med /Users/secret/file",
            "aterko_om_forsok_kvar": True,
        },
        rubriker=auth,
    )
    assert st_miss == 200 and miss_data is not None
    assert miss_data["status"] == "ko"
    kdoc = json.loads(
        (tmp_path / "korningar" / korning_id / "korning.json").read_text(encoding="utf-8")
    )
    assert kdoc["status"] == "ko"
    assert "test@example.com" not in (kdoc["fel"] or "")

    # Testa kan_koa_till_arbetare med budgetspärr.
    monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
    ok_ko, orsak = kan_koa_till_arbetare(ko, uppskattad_tid_s=120.0)
    assert ok_ko and orsak is None
    reg = ArbetarRegister(ko)
    nu_s = time.time()
    reg.satt_sparr("cpx51", "budgetslut", nu_s, nu_s + 3600)
    nej_ko, orsak_nej = kan_koa_till_arbetare(ko, klass="cpx51", nu=nu_s)
    assert not nej_ko and orsak_nej is not None
