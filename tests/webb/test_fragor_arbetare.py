# SPDX-License-Identifier: GPL-3.0-or-later
"""Tester för Fas 2B (Spår C del 2): köa för tunga öppna jobb via fragor.py & kartverktyg.py."""

from __future__ import annotations

import hashlib
import io
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio

from drift.arbetare import (
    HttpsJobbKlient,
    kor_https_arbetare,
    skapa_deterministisk_tar_gz,
)
from drift.arbetarserver import ArbetarRegister
from gemensamt.objektlagring import S3Lagring
from geografi.modell import (
    STATUS_PUBLICERAD,
    las_manifest,
    skriv_manifest,
    versionsmapp,
)
from karna.utredning import las_fraga
from kommuner.konfig import las_kommun
from kommuner.projekt import skapa_projekt
from kommuner.skapa import skriv_oppenhet_toml
from tests.webb.test_e3_projektflytt_a8 import _skapa_geografi_version
from testsvit.k1_io import skriv_geotiff
from webb.api import FlodenApiApp
from webb.api_arbetare import FLODEN_ARBETARE_API_TOKEN_ENV
from webb.api_http import bygg_http_server
from webb.fragor import (
    STANDARD_ARBETARE_BESKED,
    _klassificera_arbetar_jobbtyp,
)

REPO = Path(__file__).resolve().parents[2]
E0, N0 = 150_000.0, 6_580_000.0


class _MockClientError(Exception):
    """Lättviktig ersättning för `botocore.exceptions.ClientError` utan S3-beroende."""

    def __init__(self, error_response: dict[str, Any], operation_name: str) -> None:
        self.response = error_response
        self.operation_name = operation_name
        err = error_response.get("Error", {})
        super().__init__(
            f"An error occurred ({err.get('Code', 'Unknown')}) when calling the "
            f"{operation_name} operation: {err.get('Message', '')}"
        )


class _FilMockS3Klient:
    """Filsystemsbakgrund för S3Lagring som även ger fungerande `file://`-presigned URL:er."""

    def __init__(self, rot: Path) -> None:
        self.rot = rot
        self.rot.mkdir(parents=True, exist_ok=True)
        self.meta: dict[str, dict[str, str]] = {}

    def _sokvag(self, bucket: str, key: str) -> Path:
        return self.rot / bucket / key

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        p = self._sokvag(Bucket, Key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(bytes(Body))

    def upload_file(
        self,
        filename: str,
        bucket: str,
        key: str,
        ExtraArgs: dict[str, Any] | None = None,
    ) -> None:
        p = self._sokvag(bucket, key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(Path(filename).read_bytes())
        if ExtraArgs and isinstance(ExtraArgs.get("Metadata"), dict):
            self.meta[f"{bucket}/{key}"] = {
                str(k): str(v) for k, v in ExtraArgs["Metadata"].items()
            }

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        p = self._sokvag(bucket, key)
        if not p.is_file():
            raise _MockClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "GetObject")
        Path(filename).write_bytes(p.read_bytes())

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        p = self._sokvag(Bucket, Key)
        if not p.is_file():
            raise _MockClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "GetObject")
        return {"Body": io.BytesIO(p.read_bytes())}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        p = self._sokvag(Bucket, Key)
        if not p.is_file():
            raise _MockClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return {
            "ContentLength": p.stat().st_size,
            "Metadata": self.meta.get(f"{Bucket}/{Key}", {}),
        }

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", **_kwargs: Any) -> dict[str, Any]:
        bdir = self.rot / Bucket
        contents: list[dict[str, Any]] = []
        if bdir.is_dir():
            for f in sorted(bdir.rglob("*")):
                if not f.is_file():
                    continue
                rel = f.relative_to(bdir).as_posix()
                if rel.startswith(Prefix):
                    contents.append({"Key": rel, "Size": f.stat().st_size})
        return {"Contents": contents, "IsTruncated": False}

    def delete_objects(self, *, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]:
        deleted: list[dict[str, str]] = []
        for obj in Delete.get("Objects", []):
            key = str(obj["Key"])
            p = self._sokvag(Bucket, key)
            if p.is_file():
                p.unlink()
            deleted.append({"Key": key})
        return {"Deleted": deleted, "Errors": []}

    def generate_presigned_url(
        self,
        ClientMethod: str,  # noqa: ARG002
        Params: dict[str, Any],
        ExpiresIn: int = 3600,  # noqa: ARG002
    ) -> str:
        p = self._sokvag(str(Params["Bucket"]), str(Params["Key"]))
        return p.resolve().as_uri()


def _skapa_s3_miljo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[_FilMockS3Klient, S3Lagring]:
    klient = _FilMockS3Klient(tmp_path / "mock_s3")
    monkeypatch.setenv("FLODEN_S3_TYP", "s3")
    monkeypatch.setenv("FLODEN_S3_ENDPOINT", "https://fsn1.your-objectstorage.com")
    monkeypatch.setenv("FLODEN_S3_BUCKET", "floden-test")
    monkeypatch.setenv("FLODEN_S3_ACCESS_KEY", "test-access")
    monkeypatch.setenv("FLODEN_S3_SECRET_KEY", "test-secret")
    lagring = S3Lagring(
        endpoint_url="https://fsn1.your-objectstorage.com",
        bucket="floden-test",
        access_key="test-access",
        secret_key="test-secret",
        klient=klient,
    )
    return klient, lagring


def _skapa_stack(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    med_s3: bool = True,
    oppen: bool = True,
    kvalitets_nan: bool = False,
) -> tuple[FlodenApiApp, str, str, str, _FilMockS3Klient | None, Path]:
    """Skapar komplett isolerad webb+kartverktyg-stack med projekt, scenario och direktfråga."""
    # Säkerställ ren grundmiljö.
    for env_namn in (
        "FLODEN_ARBETARE_AKTIV",
        "FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD",
        "FLODEN_S3_TYP",
        "FLODEN_S3_ENDPOINT",
        "FLODEN_S3_BUCKET",
        "FLODEN_S3_ACCESS_KEY",
        "FLODEN_S3_SECRET_KEY",
        "FLODEN_JOBB_MAX_RAM_MB",
        "FLODEN_MAX_SANKGRAF_CELLER",
    ):
        monkeypatch.delenv(env_namn, raising=False)

    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    fraga_dir = tmp_path / "fragor"
    fraga_dir.mkdir(parents=True, exist_ok=True)
    geo_ref, _ = _skapa_geografi_version(
        geo_rot,
        geo_id="goteborg-test",
        version="v1",
        nan_i_terrang=False,
    )
    manifest, _ = las_manifest(geo_rot, geo_ref, verifiera=False)
    manifest["status"] = STATUS_PUBLICERAD
    manifest["oppen_for_mcp"] = oppen
    manifest["kallor"]["byggnader"]["stangd"] = not oppen
    manifest["kvalitetsgrind"] = {"godkand": True, "fel": []}
    manifest["flaggor"] = {"kvalitetsgrind_godkand": True}
    skriv_manifest(geo_rot, manifest)
    ver_dir = versionsmapp(geo_rot, "goteborg-test", "v1")
    skriv_oppenhet_toml(
        ver_dir,
        oppen=oppen,
        licens="CC0-1.0",
        kalla="Test",
        anledning="Test",
    )
    k1_sha = str(manifest["lager"]["k1_rutnat"]["sha256"])
    k1_dir = geo_rot / "_lager" / k1_sha

    kommun = las_kommun("goteborg", rot=REPO)
    skapat = skapa_projekt(
        kommun,
        ref=geo_ref,
        avgransning=(E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0),
        namn="Arbetartest",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=REPO / "config.toml",
        skriv=lambda _: None,
    )
    pid = skapat.projekt_id
    oppna_toml = (
        'oppen = true\nlicens = "CC0-1.0"\nkalla = "Syntetisk"\n'
        if oppen
        else 'oppen = false\norsak = "Stängd baskarta i test"\n'
    )
    (tmp_path / "oppenhet.toml").write_text(oppna_toml, encoding="utf-8")
    (geo_rot / "oppenhet.toml").write_text(oppna_toml, encoding="utf-8")
    (proj_rot / "oppenhet.toml").write_text(oppna_toml, encoding="utf-8")
    (fraga_dir / "oppenhet.toml").write_text(oppna_toml, encoding="utf-8")
    (k1_dir / "oppenhet.toml").write_text(oppna_toml, encoding="utf-8")

    direkt_fraga = fraga_dir / "direkt_skyfall.json"
    direkt_fraga.write_text(
        json.dumps(
            {
                "kontrakt": "K20/v1",
                "fraga_id": "direkt-skyfall",
                "beskrivning": "Direktfråga för arbetarkö-test",
                "scenarier": {"fore": {"bas": str(k1_dir)}},
                "analyser": [
                    {
                        "id": "skyfall",
                        "losare": "vatten.statisk_fyllning",
                        "parametrar": {"regn_mm": 100.0},
                    }
                ],
                "jamforelser": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text('[lagring]\ntyp = "lokal"\nrot = "s3_lokal"\n', encoding="utf-8")

    s3_klient: _FilMockS3Klient | None = None
    s3_lagring: S3Lagring | None = None
    if med_s3:
        s3_klient, s3_lagring = _skapa_s3_miljo(tmp_path, monkeypatch)

    monkeypatch.setenv("FLODEN_EXEKUTOR", "trad")
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=konfig_fil,
        fragemappar=[fraga_dir],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        geomapp=geo_rot,
        projektmapp=proj_rot,
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    if s3_lagring is not None:
        app._forberaknad_lager_inlast = True
        app._arbetare_lagring = s3_lagring  # type: ignore[attr-defined]
        app.fragor.arbetare_lagring = s3_lagring
        app.kartverktyg.lagring = s3_lagring

    sparat = app.kartverktyg.spara_scenario(
        pid,
        None,
        {
            "namn": "Arbetarscenario",
            "andringar": [
                {
                    "typ": "byggnad_ny",
                    "andring_id": "hus-arb",
                    "geometri": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [E0 + 12.0, N0 + 12.0],
                                [E0 + 22.0, N0 + 12.0],
                                [E0 + 22.0, N0 + 22.0],
                                [E0 + 12.0, N0 + 22.0],
                                [E0 + 12.0, N0 + 12.0],
                            ]
                        ],
                    },
                    "egenskaper": {"hojd_m": 12.0},
                }
            ],
        },
    )
    slug = str(sparat["slug"])
    if kvalitets_nan:
        # Lägg 67 % NaN i terrängen (utanför ritat hus) så A9 ger äkta kvalitetsstopp (>= 50 % NaN).
        for tif_path in (
            *(k1_dir.rglob("mark.tif")),
            *(k1_dir.rglob("terrang.tif")),
            *(proj_rot / pid).rglob("mark.tif"),
            *(proj_rot / pid).rglob("terrang.tif"),
        ):
            with rasterio.open(tif_path) as src:
                arr = src.read(1).astype(np.float32)
                bounds = src.bounds
                res_x = abs(src.transform.a)
            arr[:17, :] = np.nan
            arr[30:, :] = np.nan
            arr[:, :10] = np.nan
            arr[:, 25:] = np.nan
            skriv_geotiff(
                tif_path,
                arr,
                x_min=float(bounds.left),
                y_max=float(bounds.top),
                pixelstorlek=float(res_x),
            )
    return app, pid, slug, "direkt_skyfall", s3_klient, tmp_path


def _http_json(
    app: FlodenApiApp, verb: str, sokvag: str, kropp: Any = None
) -> tuple[int, dict[str, Any]]:
    data = b"" if kropp is None else json.dumps(kropp).encode("utf-8")
    status, _, ut = app.hantera_forfragan(verb, sokvag, data)
    return status, json.loads(ut.decode("utf-8"))


def test_arbetare_avstangd_bevarar_422_pa_fragor_och_kartverktyg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FLODEN_ARBETARE_AKTIV=0 bevarar 100 % identisk 422-hantering utan att röra JobbKo."""
    app, pid, slug, direkt_ref, _, _ = _skapa_stack(tmp_path, monkeypatch, med_s3=True, oppen=True)
    try:
        monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "0")
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "1")

        st_f, d_f = _http_json(app, "POST", f"/api/fragor/{direkt_ref}/kor")
        assert st_f == 422, d_f
        assert d_f["hinder"]

        st_k, d_k = _http_json(
            app,
            "POST",
            f"/api/kartverktyg/{pid}/scenarier/{slug}/kor",
            {"analyser": ["vatten.skyfall"]},
        )
        assert st_k == 422, d_k
        assert d_k["hinder"]

        st_l, d_l = _http_json(
            app,
            "POST",
            f"/api/kartverktyg/{pid}/lage-idag/kor",
            {"analyser": ["vatten.skyfall"]},
        )
        assert st_l == 422, d_l
        assert d_l["hinder"]

        assert app.fragor.lista_korningar()["korningar"] == []
        assert app.fragor._jobbko().lista_jobb() == []
    finally:
        app.stang()


def test_arbetare_aktiv_nekar_lokal_lagring_med_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FLODEN_ARBETARE_AKTIV=1 men [lagring].typ='lokal' -> HTTP 422 på alla startvägar."""
    app, pid, slug, direkt_ref, _, _ = _skapa_stack(tmp_path, monkeypatch, med_s3=False, oppen=True)
    try:
        monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "1")

        st_f, d_f = _http_json(app, "POST", f"/api/fragor/{direkt_ref}/kor")
        assert st_f == 422, d_f
        assert "S3" in d_f["fel"]

        st_k, d_k = _http_json(
            app,
            "POST",
            f"/api/kartverktyg/{pid}/scenarier/{slug}/kor",
            {"analyser": ["vatten.skyfall"]},
        )
        assert st_k == 422, d_k
        assert "S3" in d_k["fel"]

        st_l, d_l = _http_json(
            app,
            "POST",
            f"/api/kartverktyg/{pid}/lage-idag/kor",
            {"analyser": ["vatten.skyfall"]},
        )
        assert st_l == 422, d_l
        assert "S3" in d_l["fel"]

        assert app.fragor._jobbko().lista_jobb() == []
    finally:
        app.stang()


def test_arbetare_aktiv_nekar_stangd_data_och_utnyttjad_budget_och_kvalitetshinder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail-closed 422 vid stängd data, förbrukad månadsbudget, aktiv spärr samt kvalitetshinder."""
    # 1. Stängd data (oppen=false) -> 422, stängda underlag lämnar aldrig servern.
    app_stangd, pid_s, slug_s, direkt_s, _, _ = _skapa_stack(
        tmp_path / "stangd", monkeypatch, med_s3=True, oppen=False
    )
    try:
        monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "1")

        for verb, path, kropp in (
            ("POST", f"/api/fragor/{direkt_s}/kor", None),
            (
                "POST",
                f"/api/kartverktyg/{pid_s}/scenarier/{slug_s}/kor",
                {"analyser": ["vatten.skyfall"]},
            ),
            ("POST", f"/api/kartverktyg/{pid_s}/lage-idag/kor", {"analyser": ["vatten.skyfall"]}),
        ):
            st, d = _http_json(app_stangd, verb, path, kropp)
            assert st == 422, d
            assert "stängd" in d["fel"].lower() or "öppna" in d["fel"].lower()
        assert app_stangd.fragor._jobbko().lista_jobb() == []
    finally:
        app_stangd.stang()

    # 2. Förbrukad månadsbudget (>= 10 EUR) och aktiv arbetarspärr -> 422.
    app_bud, pid_b, slug_b, direkt_b, _, _ = _skapa_stack(
        tmp_path / "budget", monkeypatch, med_s3=True, oppen=True
    )
    try:
        monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
        monkeypatch.setenv("FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD", "10")
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "1")

        ko = app_bud.fragor._jobbko()
        nu_ts = datetime.now(UTC).timestamp()
        ko.bokfor_serverenhet(
            "srv-budget",
            "liten",
            1,
            nu_ts,
            10_000_000,
        )
        for verb, path, kropp in (
            ("POST", f"/api/fragor/{direkt_b}/kor", None),
            (
                "POST",
                f"/api/kartverktyg/{pid_b}/scenarier/{slug_b}/kor",
                {"analyser": ["vatten.skyfall"]},
            ),
            ("POST", f"/api/kartverktyg/{pid_b}/lage-idag/kor", {"analyser": ["vatten.skyfall"]}),
        ):
            st, d = _http_json(app_bud, verb, path, kropp)
            assert st == 422, d
            assert "budget" in d["fel"].lower()

        # Höj budget men sätt aktiv arbetarspärr -> fortfarande 422.
        monkeypatch.setenv("FLODEN_ARBETARE_BUDGET_EUR_PER_MANAD", "100")
        nu = datetime.now(UTC).timestamp()
        ArbetarRegister(ko).satt_sparr("liten", "testspärr aktiv", nu, nu + 3600.0)
        st_sparr, d_sparr = _http_json(app_bud, "POST", f"/api/fragor/{direkt_b}/kor")
        assert st_sparr == 422, d_sparr
        assert "spärr" in d_sparr["fel"].lower()
        assert ko.lista_jobb() == []
    finally:
        app_bud.stang()

    # 3. Kvalitetshinder (`over_troskel` / >= 50 % NaN-höjdmodell) -> ALLTID 422!
    app_nan, pid_n, slug_n, direkt_n, _, _ = _skapa_stack(
        tmp_path / "nan_fel", monkeypatch, med_s3=True, oppen=True, kvalitets_nan=True
    )
    try:
        monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "1")

        for verb, path, kropp in (
            ("POST", f"/api/fragor/{direkt_n}/kor", None),
            (
                "POST",
                f"/api/kartverktyg/{pid_n}/scenarier/{slug_n}/kor",
                {"analyser": ["vatten.skyfall"]},
            ),
            ("POST", f"/api/kartverktyg/{pid_n}/lage-idag/kor", {"analyser": ["vatten.skyfall"]}),
        ):
            st, d = _http_json(app_nan, verb, path, kropp)
            assert st == 422, d
            assert not any("beräkningsarbetaren" in v for v in d.get("varningar", []))
        assert app_nan.fragor._jobbko().lista_jobb() == []
    finally:
        app_nan.stang()


def test_arbetare_aktiv_koar_s3_och_kor_e2e_roundtrip_fragor_och_kartverktyg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FLODEN_ARBETARE_AKTIV=1 med S3 + öppen tung körning -> 202 + JobbKo + S3-bunt + HTTPS e2e."""
    token = "fas2b-e2e-hemlig-token"
    app, pid, slug, direkt_ref, s3_klient, _ = _skapa_stack(
        tmp_path, monkeypatch, med_s3=True, oppen=True
    )
    assert s3_klient is not None
    try:
        monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
        monkeypatch.setenv(FLODEN_ARBETARE_API_TOKEN_ENV, token)
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "1")

        # 1. Direktfråga via HTTP: POST /api/fragor/<ref>/kor -> 202 med till_arbetare=True.
        st_f, d_f = _http_json(app, "POST", f"/api/fragor/{direkt_ref}/kor")
        assert st_f == 202, d_f
        assert d_f["status"] == "ko"
        assert d_f["till_arbetare"] is True
        assert d_f["arbetare_besked"] == STANDARD_ARBETARE_BESKED
        assert isinstance(d_f["jobbko_id"], str) and d_f["jobbko_id"]

        # 2. Kartverktyg scenario kor -> 202 med additiva fält på både rot, fråga och korning.
        st_k, d_k = _http_json(
            app,
            "POST",
            f"/api/kartverktyg/{pid}/scenarier/{slug}/kor",
            {"analyser": ["vatten.skyfall"]},
        )
        assert st_k == 202, d_k
        assert d_k["till_arbetare"] is True
        assert d_k["arbetare_besked"] == STANDARD_ARBETARE_BESKED
        assert d_k["fragor"][0]["till_arbetare"] is True
        assert d_k["fragor"][0]["arbetare_besked"] == STANDARD_ARBETARE_BESKED
        assert d_k["fragor"][0]["korning"]["till_arbetare"] is True
        assert d_k["fragor"][0]["korning"]["arbetare_besked"] == STANDARD_ARBETARE_BESKED
        kv_korning_id = d_k["fragor"][0]["korning"]["korning_id"]

        # 3. Kartverktyg läge idag kor -> 202 med samma additiva fält.
        st_l, d_l = _http_json(
            app,
            "POST",
            f"/api/kartverktyg/{pid}/lage-idag/kor",
            {"analyser": ["vatten.skyfall"]},
        )
        assert st_l == 202, d_l
        assert d_l["till_arbetare"] is True
        assert d_l["arbetare_besked"] == STANDARD_ARBETARE_BESKED
        assert d_l["fragor"][0]["till_arbetare"] is True
        assert d_l["fragor"][0]["korning"]["till_arbetare"] is True

        ko = app.fragor._jobbko()
        alla_jobb = ko.lista_jobb()
        assert len(alla_jobb) == 3
        for post in alla_jobb:
            assert post.typ == "2d"
            assert post.nyttolast["dataklass"] == "oppet"
            assert post.nyttolast["klass"] == "liten"
            nyckel = str(post.nyttolast["indata_nyckel"])
            sha = str(post.nyttolast["indata_sha256"])
            obj_path = s3_klient.rot / "floden-test" / nyckel
            assert obj_path.is_file()
            assert hashlib.sha256(obj_path.read_bytes()).hexdigest() == sha

        # 4. Kör samtliga 3 jobb genom riktiga api_arbetare + kor_https_arbetare över HTTP.
        server = bygg_http_server(app, "127.0.0.1", 0)
        port = server.server_address[1]
        trad = threading.Thread(target=server.serve_forever, daemon=True)
        trad.start()
        try:
            klient = HttpsJobbKlient(
                f"http://127.0.0.1:{port}",
                token,
                tillat_osaker_http=True,
                tillat_file_uri=True,
            )
            utfall = kor_https_arbetare(
                klient,
                arbetare_id="arb-e2e-fas2b",
                enhet="auto",
                en_gang=False,
                intervall_s=0.05,
                max_jobb=3,
                installera_signaler=False,
                arbetsrot=tmp_path / "arbetar_workdir",
            )
            assert utfall.antal_klara == 3
            assert utfall.antal_misslyckade == 0
        finally:
            server.shutdown()
            server.server_close()
            trad.join(timeout=2.0)

        # 5. Polling via fragor.py och kartverktyg.py ska nu visa 'klar' och giltigt resultat!
        for kid in (d_f["korning_id"], kv_korning_id, d_l["fragor"][0]["korning"]["korning_id"]):
            st_poll, d_poll = _http_json(app, "GET", f"/api/korningar/{kid}")
            assert st_poll == 200
            assert d_poll["status"] == "klar", d_poll
            assert d_poll["till_arbetare"] is True

            st_res, d_res = _http_json(app, "GET", f"/api/korningar/{kid}/resultat")
            assert st_res == 200, d_res
            assert "sammanfattning" in d_res

        st_kv_status, d_kv_status = _http_json(
            app, "GET", f"/api/kartverktyg/{pid}/scenarier/{slug}/status"
        )
        assert st_kv_status == 200
        assert d_kv_status["korningar"][0]["status"]["status"] == "klar"
        assert d_kv_status["korningar"][0]["till_arbetare"] is True
    finally:
        app.stang()


def test_synka_jobbko_status_och_jobbtyp_klassificering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Statussynk (`ko`->`pagaende`->`klar` inkl. S3-hämtning, samt `misslyckad`->`fel`)."""
    app, _, _, direkt_ref, s3_klient, _ = _skapa_stack(
        tmp_path, monkeypatch, med_s3=True, oppen=True
    )
    assert s3_klient is not None
    try:
        monkeypatch.setenv("FLODEN_ARBETARE_AKTIV", "1")
        monkeypatch.setenv("FLODEN_JOBB_MAX_RAM_MB", "1")

        # Testa även klassificering av lbm och batch.
        fraga_2d_fil = tmp_path / "fragor" / f"{direkt_ref}.json"
        fraga_2d = las_fraga(fraga_2d_fil)
        assert _klassificera_arbetar_jobbtyp(fraga_2d) == "2d"
        k1_bas = json.loads(fraga_2d_fil.read_text(encoding="utf-8"))["scenarier"]["fore"]["bas"]
        lbm_fil = tmp_path / "fragor" / "lbm_fraga.json"
        lbm_fil.write_text(
            json.dumps(
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": "lbm-test",
                    "scenarier": {"fore": {"bas": k1_bas}},
                    "analyser": [{"id": "vind", "losare": "luft.skiss_lbm", "parametrar": {}}],
                }
            ),
            encoding="utf-8",
        )
        assert _klassificera_arbetar_jobbtyp(las_fraga(lbm_fil)) == "lbm"
        sol_fil = tmp_path / "fragor" / "sol_fraga.json"
        sol_fil.write_text(
            json.dumps(
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": "sol-test",
                    "scenarier": {"fore": {"bas": k1_bas}},
                    "analyser": [
                        {"id": "sol", "losare": "dagsljus.soltimmar_mark", "parametrar": {}}
                    ],
                }
            ),
            encoding="utf-8",
        )
        assert _klassificera_arbetar_jobbtyp(las_fraga(sol_fil)) == "batch"

        # 1. Simulera lease -> klar via S3-bunt utan api_arbetare._handle_slutfor.
        st1, d1 = _http_json(app, "POST", f"/api/fragor/{direkt_ref}/kor")
        assert st1 == 202
        kid1 = d1["korning_id"]
        jid1 = d1["jobbko_id"]
        ko = app.fragor._jobbko()

        leasad = ko.hamta_nasta("arb-sync", lease_sekunder=60)
        assert leasad is not None and leasad.jobb_id == jid1
        assert app.fragor.korning_status(kid1)["status"] == "kor"

        # Ladda upp resultat.tar.gz till S3 på standardnyckeln och markera klar i JobbKo.
        res_src = tmp_path / "syntet_res"
        (res_src / "resultat").mkdir(parents=True)
        (res_src / "resultat" / "sammanstallning.json").write_text(
            json.dumps(
                {
                    "fraga_id": "direkt-skyfall",
                    "sammanfattning": {},
                    "scenarier": {},
                    "jamforelser": [],
                }
            ),
            encoding="utf-8",
        )
        res_arkiv = tmp_path / "resultat.tar.gz"
        skapa_deterministisk_tar_gz(res_src, res_arkiv)
        app.fragor.arbetare_lagring.ladda_upp_fil(
            res_arkiv, f"arbetare/resultat/{jid1}/resultat.tar.gz"
        )
        ko.slutfor(jid1, "arb-sync", 0.0)

        st_klar = app.fragor.korning_status(kid1)
        assert st_klar["status"] == "klar"
        assert (app.fragor.korningsmapp / kid1 / "resultat" / "sammanstallning.json").is_file()

        # 2. Testa misslyckat jobb -> status 'fel' med tydlig feltext.
        st2, d2 = _http_json(app, "POST", f"/api/fragor/{direkt_ref}/kor")
        assert st2 == 202
        kid2 = d2["korning_id"]
        jid2 = d2["jobbko_id"]
        leasad2 = ko.hamta_nasta("arb-sync", lease_sekunder=60)
        assert leasad2 is not None and leasad2.jobb_id == jid2
        ko.misslyckas(jid2, "arb-sync", "Misslyckat i test", aterko_om_forsok_kvar=False)
        st_fel = app.fragor.korning_status(kid2)
        assert st_fel["status"] == "fel"
        assert "Misslyckat i test" in (st_fel["fel"] or "")
    finally:
        app.stang()
