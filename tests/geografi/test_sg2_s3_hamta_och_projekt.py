# ruff: noqa: E501, F811
"""Tester för Wave 2 PR 2 (`sg2-s3-projekt-cli`):
- P0-3: `geografi.s3_hamta` (`hamta_stadsgeografi_fran_s3`), CLI `floden geografi hamta-s3`
  & `floden geografi forberakna-stad`, samt MCP `utv_geografi_hamta_s3` (trippellås + K38).
- P0-4 + P1-4 + P2-2 + 3.3: K38 fail-closed på saknad `oppenhet.toml`, S3-K38-spärr i
  `komplettera_geografi`, 1-klicksknappen filtrerar alltid bort stängda S3-versioner,
  `ekologi.toml` uppdateras för `skyddad_natur` & `artfynd_publika`, `projekt_installningar_lokalt`
  bär `projekt.namn`, saknad S3-`rutindex.json` kastar `GeografiFel`, `gator.gpkg` i `_lager/<sha>/`,
  och icke-snabbspår `torrkor_projektflytt`/`flytta_projekt` till S3-stadsgeografi.
- P0-5 + 1.4: `sankgraf_k2_meta.json` (primär + fallback från `sankgraf.json`), samt `[lagring]`-konfig
  ur `config.local.toml` helt utan `FLODEN_S3_*`-miljövariabler.
- P0-8: per-ruta kvalitetsgrind (`nan_andel_karna < 0.50`) i `GET /api/geografier`,
  `skapa_projekt` och `POST /api/projekt`.
"""

from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import LineString
from starlette.testclient import TestClient
from tests.floden_mcp.test_mcp_http import _initiera, anropa_verktyg
from tests.floden_mcp.test_mcp_utvecklingslage import _skapa_superadmin
from tests.floden_mcp.test_v1_mcp_sakerhet import _token
from tests.geografi.test_komplettera_utan_omrakning import (
    E0,
    N0,
    _kommun_goteborg,
    _skapa_publicerad_bas,
    _skriv_trad_gpkg_fixture,
    _skriv_trafik_gpkg_fixture,
    _tom_geojson_hamtare,
)
from tests.geografi.test_s3_rutkalla_och_rutindex import (
    _bygg_25_rutors_s3_stadsgeografi,
    _skriv_syntetisk_k1_ruta,
)
from tests.konto.conftest import (
    ANNA,
    Miljo,
    idp,  # noqa: F401
    klocka,  # noqa: F401
    miljo,  # noqa: F401
)

from floden.cli import bygg_parser
from floden.cli import main as floden_main
from floden_mcp.dataklass import Policy
from floden_mcp.http import KontoSkydd
from floden_mcp.karna_api import FlodenTjanst
from floden_mcp.korlogg import Korlogg
from floden_mcp.server import bygg_server
from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import LokalLagring
from geografi.komplettera import komplettera_geografi
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    MANIFEST_NAMN,
    STATUS_PUBLICERAD,
    GeografiFel,
    lagra,
    las_manifest,
    skriv_manifest,
    versionsmapp,
)
from geografi.rutindex import RUTINDEX_FILNAMN, RutIndex, RutPost, skriv_rutindex
from geografi.s3_hamta import (
    KONTRAKT_S3_LAGER,
    LAGER_FILER_FILNAMN,
    K38HamtaNekad,
    S3HamtaFel,
    hamta_stadsgeografi_fran_s3,
)
from kommuner.konfig import las_kommun
from kommuner.projekt import (
    hitta_grundfraga_fil,
    las_projekt,
    skapa_projekt,
    skapa_scenario_hus,
)
from kommuner.skapa import skriv_oppenhet_toml
from konto.adapter import KontoAdapter
from konto.konfig import KontoKonfig
from webb.api import FlodenApiApp
from webb.api_projekt import projekt_installningar_lokalt
from webb.fel import FlodenWebbFel
from webb.projektflytt import (
    ProjektflyttFel,
    flytta_projekt,
    hitta_nyare_tillaggs_geografi,
    torrkor_projektflytt,
)

REPO = Path(__file__).resolve().parents[2]


def _ladda_upp_extra_lager_till_s3(
    bucket: LokalLagring,
    *,
    kommun: str,
    lager_namn: str,
    lager_mapp: Path,
    sha: str,
) -> None:
    """Laddar upp ett `_lager/<sha>/` enligt delat `floden-s3-lager/v1`-kontrakt med PR 1."""
    poster: list[dict[str, Any]] = []
    for f in sorted(lager_mapp.rglob("*")):
        if not f.is_file() or f.is_symlink():
            continue
        rel = f.relative_to(lager_mapp).as_posix()
        if any(seg.startswith(".") for seg in rel.split("/")):
            continue
        f_sha = sha256_fil(f).lower()
        bucket.ladda_upp_fil(f, f"geografi/{kommun}/lager/{sha}/{rel}", sha256=f_sha)
        poster.append({"rel_sokvag": rel, "sha256": f_sha, "storlek_bytes": int(f.stat().st_size)})
    meta = {
        "kontrakt": KONTRAKT_S3_LAGER,
        "sha256": sha,
        "lager_namn": lager_namn,
        "filer": poster,
    }
    tmp_meta = lager_mapp.parent / f".tmp_meta_{lager_namn}.json"
    tmp_meta.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        bucket.ladda_upp_fil(
            tmp_meta,
            f"geografi/{kommun}/lager/{sha}/{LAGER_FILER_FILNAMN}",
            sha256=sha256_fil(tmp_meta),
        )
    finally:
        tmp_meta.unlink(missing_ok=True)


def _publicera_s3_paket_i_bucket(
    tmp_path: Path,
    *,
    kommun: str = "goteborg",
    geo_id: str = "goteborg-centrum",
    version: str = "v1",
    oppen_for_mcp: bool = True,
    inkludera_oppenhet: bool = True,
    oppenhet_oppen: bool = True,
    oppenhet_licens: str = "CC0-1.0",
) -> dict[str, Any]:
    """Skapar ett komplett Colab-likt S3-stadsgeografipaket i `LokalLagring` inkl. `_lager/<sha>/`."""
    kall_geo = tmp_path / "colab_geo"
    bucket = LokalLagring(tmp_path / "s3_bucket")
    bygge = tmp_path / "_bygge_s3"
    bygge.mkdir(parents=True, exist_ok=True)

    # 1. Extra lokala tilläggslager: nmd + gator (inkl. oppenhet.toml i _lager/<sha>/)
    nmd_src = bygge / "nmd_src"
    nmd_src.mkdir(parents=True, exist_ok=True)
    (nmd_src / "nmd.json").write_text('{"klasser": 12}\n', encoding="utf-8")
    skriv_oppenhet_toml(nmd_src, oppen=True, licens="CC0-1.0", kalla="NV NMD", anledning="CC0")
    nmd_lag = lagra(kall_geo, nmd_src)
    _ladda_upp_extra_lager_till_s3(
        bucket, kommun=kommun, lager_namn="nmd", lager_mapp=nmd_lag.mapp, sha=nmd_lag.sha256
    )

    gator_src = bygge / "gator_src"
    gator_src.mkdir(parents=True, exist_ok=True)
    gdf_g = gpd.GeoDataFrame(
        {"gatunamn": ["Avenyn"], "typ": ["gata"]},
        geometry=[LineString([(500.0, 520.0), (580.0, 520.0)])],
        crs=3011,
    )
    gdf_g.to_file(gator_src / "gator.gpkg", driver="GPKG")
    skriv_oppenhet_toml(gator_src, oppen=True, licens="CC0-1.0", kalla="Baskarta", anledning="CC0")
    gator_lag = lagra(kall_geo, gator_src)
    _ladda_upp_extra_lager_till_s3(
        bucket, kommun=kommun, lager_namn="gator", lager_mapp=gator_lag.mapp, sha=gator_lag.sha256
    )

    # 2. rutindex.json + manifest.json + oppenhet.toml
    idx = RutIndex(
        kommun=kommun,
        rutor={
            "mm_500_500": RutPost(
                rut_id="mm_500_500",
                bbox_3011=(500.0, 500.0, 1000.0, 1000.0),
                k1_sha256="a" * 64,
                sankgraf_k2_sha256="b" * 64,
                horisont_sha256="c" * 64,
            )
        },
    )
    vmapp = versionsmapp(kall_geo, geo_id, version)
    vmapp.mkdir(parents=True, exist_ok=True)
    ri_fil, ri_sha = skriv_rutindex(vmapp / RUTINDEX_FILNAMN, idx)
    manifest: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": geo_id,
        "version": version,
        "status": STATUS_PUBLICERAD,
        "namn": f"Test {geo_id} {version}",
        "kommun": kommun,
        "oppen_for_mcp": oppen_for_mcp,
        "karna_3011": [500.0, 500.0, 1000.0, 1000.0],
        "gransen_3011": [500.0, 500.0, 1000.0, 1000.0],
        "kvalitetsgrind": {"godkand": True, "antal_rutor": 1, "underkanda_rutor": []},
        "flaggor": {"kvalitetsgrind_godkand": True},
        "kallor": {
            "hojd": {"kalla": "filpaket", "licens": "CC0-1.0"},
            "byggnader": {"kalla": "filpaket", "licens": "CC0-1.0", "stangd": False},
        },
        "lager": {
            "k1_rutnat": {
                "lagring": "s3",
                "kommun": kommun,
                "rutindex_fil": RUTINDEX_FILNAMN,
                "rutindex_sha256": ri_sha,
                "sha256": ri_sha,
                "antal_rutor": 1,
                "rutor": ["mm_500_500"],
            },
            "nmd": {"sha256": nmd_lag.sha256},
            "gator": {"sha256": gator_lag.sha256},
        },
        "varningar": [],
    }
    man_fil, man_sha = skriv_manifest(kall_geo, manifest)
    prefix = f"geografi/{kommun}/manifest/{geo_id}/{version}"
    bucket.ladda_upp_fil(man_fil, f"{prefix}/{MANIFEST_NAMN}", sha256=man_sha)
    bucket.ladda_upp_fil(ri_fil, f"{prefix}/{RUTINDEX_FILNAMN}", sha256=ri_sha)
    if inkludera_oppenhet:
        opp_fil = skriv_oppenhet_toml(
            vmapp,
            oppen=oppenhet_oppen,
            licens=oppenhet_licens,
            kalla="Öppna geodata",
            anledning="Test",
        )
        bucket.ladda_upp_fil(opp_fil, f"{prefix}/oppenhet.toml", sha256=sha256_fil(opp_fil))
    return {
        "bucket": bucket,
        "kommun": kommun,
        "geo_id": geo_id,
        "version": version,
        "ref": f"{geo_id}@{version}",
        "manifest_sha": man_sha,
        "rutindex_sha": ri_sha,
        "nmd_sha": nmd_lag.sha256,
        "gator_sha": gator_lag.sha256,
    }


# ------------------------------------------------------------------ 1. P0-3 s3_hamta + CLI + MCP


def test_p0_3_s3_hamta_roundtrip_extra_lager_och_cachetraff(tmp_path: Path) -> None:
    """Hämtar manifest, rutindex, oppenhet.toml och extra _lager/<sha>/ från S3 till ren geo_rot
    och verifierar med las_manifest(..., verifiera=True) + status.json == publicerad."""
    paket = _publicera_s3_paket_i_bucket(tmp_path)
    cx23_geo = tmp_path / "cx23_geo"

    res = hamta_stadsgeografi_fran_s3(
        paket["geo_id"],
        paket["version"],
        kommun=paket["kommun"],
        geo_rot=cx23_geo,
        lagring=paket["bucket"],
        publicera=True,
    )
    assert res.ref == paket["ref"]
    assert res.manifest_sha256 == paket["manifest_sha"]
    assert res.rutindex_sha256 == paket["rutindex_sha"]
    assert res.antal_rutor == 1
    assert set(res.hamtade_lager) == {"gator", "nmd"}
    assert res.cache_traffade_lager == ()
    assert res.oppen_for_mcp is True
    assert res.status == STATUS_PUBLICERAD

    # status.json ska vara satt till publicerad och las_manifest(verifiera=True) ska lyckas!
    status_fil = versionsmapp(cx23_geo, paket["geo_id"], paket["version"]) / "status.json"
    assert json.loads(status_fil.read_text(encoding="utf-8"))["status"] == STATUS_PUBLICERAD
    man, sha = las_manifest(cx23_geo, paket["ref"], verifiera=True)
    assert sha == paket["manifest_sha"]
    assert (cx23_geo / "_lager" / paket["gator_sha"] / "gator.gpkg").is_file()
    assert (cx23_geo / "_lager" / paket["nmd_sha"] / "nmd.json").is_file()

    # Andra anropet utan skriv_over nekas; med skriv_over=True ger det cacheträff på _lager/<sha>/!
    with pytest.raises(S3HamtaFel, match="finns redan"):
        hamta_stadsgeografi_fran_s3(
            paket["geo_id"], paket["version"], kommun=paket["kommun"], geo_rot=cx23_geo, lagring=paket["bucket"]
        )
    res2 = hamta_stadsgeografi_fran_s3(
        paket["geo_id"],
        paket["version"],
        kommun=paket["kommun"],
        geo_rot=cx23_geo,
        lagring=paket["bucket"],
        skriv_over=True,
    )
    assert res2.hamtade_lager == ()
    assert set(res2.cache_traffade_lager) == {"gator", "nmd"}


def test_p0_3_s3_hamta_fail_closed_k38_sha256_och_path_traversal(tmp_path: Path) -> None:
    """Fail-closed: saknad/stängd oppenhet.toml, stängd kommun, korrupt SHA-256 och path traversal nekas."""
    # 1. Saknad oppenhet.toml i S3 -> K38HamtaNekad (och 0 filer i cx23_geo)
    p_utan_opp = _publicera_s3_paket_i_bucket(tmp_path / "c1", inkludera_oppenhet=False)
    with pytest.raises(K38HamtaNekad):
        hamta_stadsgeografi_fran_s3(
            p_utan_opp["geo_id"], p_utan_opp["version"], kommun="goteborg",
            geo_rot=tmp_path / "g1", lagring=p_utan_opp["bucket"],
        )
    assert not (versionsmapp(tmp_path / "g1", p_utan_opp["geo_id"], "v1") / MANIFEST_NAMN).exists()

    # 2. Stängd oppenhet.toml (oppen=false) -> K38HamtaNekad
    p_stangd = _publicera_s3_paket_i_bucket(tmp_path / "c2", oppenhet_oppen=False)
    with pytest.raises(K38HamtaNekad):
        hamta_stadsgeografi_fran_s3(
            p_stangd["geo_id"], p_stangd["version"], kommun="goteborg",
            geo_rot=tmp_path / "g2", lagring=p_stangd["bucket"],
        )

    # 3. Stängd kommun (stockholm) -> K38HamtaNekad innan S3 ens nås
    with pytest.raises(K38HamtaNekad):
        hamta_stadsgeografi_fran_s3(
            "stockholm-centrum", "v1", kommun="stockholm",
            geo_rot=tmp_path / "g3", lagring=LokalLagring(tmp_path / "tom_bucket"),
        )

    # 4. Path traversal i lager_filer.json -> S3HamtaFel
    p_trav = _publicera_s3_paket_i_bucket(tmp_path / "c4")
    lf_fil = p_trav["bucket"].rot / f"geografi/goteborg/lager/{p_trav['nmd_sha']}/{LAGER_FILER_FILNAMN}"
    lf = json.loads(lf_fil.read_text(encoding="utf-8"))
    lf["filer"][0]["rel_sokvag"] = "../rymt.json"
    lf_fil.write_text(json.dumps(lf), encoding="utf-8")
    with pytest.raises(S3HamtaFel, match="otillåtet sökvägssegment"):
        hamta_stadsgeografi_fran_s3(
            p_trav["geo_id"], p_trav["version"], kommun="goteborg",
            geo_rot=tmp_path / "g4", lagring=p_trav["bucket"],
        )

    # 5. Korrupt fil-SHA256 (samma filstorlek 16 B) i extra lager -> S3HamtaFel
    p_korrupt = _publicera_s3_paket_i_bucket(tmp_path / "c5")
    nmd_obj = p_korrupt["bucket"].rot / f"geografi/goteborg/lager/{p_korrupt['nmd_sha']}/nmd.json"
    nmd_obj.write_text('{"klasser": 99}\n', encoding="utf-8")
    with pytest.raises(S3HamtaFel, match="SHA-256"):
        hamta_stadsgeografi_fran_s3(
            p_korrupt["geo_id"], p_korrupt["version"], kommun="goteborg",
            geo_rot=tmp_path / "g5", lagring=p_korrupt["bucket"],
        )
    assert not (tmp_path / "g5" / "_lager" / p_korrupt["nmd_sha"]).exists()


def test_p0_3_cli_hamta_s3_och_forberakna_stad_och_vmi_exempel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verifierar `floden geografi hamta-s3`, `floden geografi forberakna-stad --torrkor` och P2-2 VMI-text."""
    paket = _publicera_s3_paket_i_bucket(tmp_path)
    cx23_geo = tmp_path / "cli_geo"
    monkeypatch.setenv("FLODEN_S3_TYP", "lokal")
    monkeypatch.setenv("FLODEN_LAGRING_ROT", str(paket["bucket"].rot))

    rc = floden_main(
        [
            "geografi",
            "hamta-s3",
            paket["ref"],
            "--kommun",
            "goteborg",
            "--georot",
            str(cx23_geo),
            "--json",
        ]
    )
    assert rc == 0
    ut = json.loads(capsys.readouterr().out)
    assert ut["ref"] == paket["ref"]
    assert ut["status"] == STATUS_PUBLICERAD
    assert set(ut["hamtade_lager"]) == {"gator", "nmd"}

    # Spår 5: floden geografi forberakna-stad (--torrkor mot lokal lagring)
    rc2 = floden_main(
        [
            "geografi",
            "forberakna-stad",
            "--kommun",
            "goteborg",
            "--omrade",
            "haga",
            "--geografi-id",
            "goteborg-haga-s3",
            "--version",
            "v1",
            "--fas",
            "fas1",
            "--enhet",
            "cpu",
            "--max-rutor",
            "2",
            "--torrkor",
            "--lagring",
            "lokal",
            "--utdata",
            str(tmp_path / "sb_bucket"),
            "--georot",
            str(tmp_path / "sb_geo"),
            "--json",
        ]
    )
    assert rc2 == 0
    ut2 = json.loads(capsys.readouterr().out)
    assert ut2["torrkor"] is True
    assert ut2["kommun"] == "goteborg"
    assert ut2["geografi_id"] == "goteborg-haga-s3"
    assert ut2["antal_rutor"] == 2

    # P2-2: VMI-exemplet i CLI-hjälpen ska vara O_VastraGotaland (inte O_Goteborg_Bohus)
    parser = bygg_parser()
    geo_sub = next(a for a in parser._actions if getattr(a, "dest", None) == "kommando").choices["geografi"]  # type: ignore[attr-defined]  # noqa: SLF001
    komp_help = next(a for a in geo_sub._actions if getattr(a, "dest", None) == "geografi_kommando").choices["komplettera"].format_help()  # type: ignore[attr-defined]  # noqa: SLF001
    assert "O_VastraGotaland" in komp_help
    assert "O_Goteborg_Bohus" not in komp_help


def test_p0_3_mcp_utv_geografi_hamta_s3_trippellas_och_k38(
    miljo: Miljo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP `utv_geografi_hamta_s3` följer trippellås (403 Anna) + K38 (nekar stockholm) och hämtar goteborg."""
    _, sup_token = _skapa_superadmin(miljo)
    anna_token = _token(miljo, ANNA)
    paket = _publicera_s3_paket_i_bucket(tmp_path)
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    (tmp_path / "config.local.toml").write_text(
        f'[lagring]\ntyp = "lokal"\nrot = "{paket["bucket"].rot.as_posix()}"\n',
        encoding="utf-8",
    )
    geo_rot = tmp_path / "mcp_geo"
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=konfig_fil,
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
        rapportmapp=tmp_path / "rapporter",
        geomapp=geo_rot,
        projektmapp=tmp_path / "projekt",
        konto=miljo.adapter,
    )
    tjanst = FlodenTjanst(app, rot=REPO, mcp_mapp=tmp_path / "mcp")
    logg = Korlogg(tmp_path / "mcp" / "korlogg.jsonl")
    server = bygg_server(
        tjanst,
        policy=Policy(),
        logg=logg,
        miljo={"FLODEN_MCP_UTVECKLINGSLAGE": "1"},
        behorighet=miljo.adapter.har_roll,
    )
    skydd = KontoSkydd(server.streamable_http_app(host="0.0.0.0"), miljo.adapter)  # noqa: S104
    # Säkerställ inga FLODEN_S3_*-miljövariabler så lagring läses från config.local.toml
    for v in ("FLODEN_S3_TYP", "FLODEN_LAGRING_ROT", "FLODEN_S3_ENDPOINT", "FLODEN_S3_BUCKET"):
        monkeypatch.delenv(v, raising=False)
    try:
        with TestClient(skydd, base_url="http://floden.test") as klient:
            sess_a = _initiera(klient, {"Authorization": f"Bearer {anna_token}"})
            fel_a, txt_a, _ = anropa_verktyg(
                klient, sess_a, "utv_geografi_hamta_s3", {"ref": paket["ref"], "kommun": "goteborg"}
            )
            assert fel_a and "403" in txt_a

            sess_s = _initiera(klient, {"Authorization": f"Bearer {sup_token}"})
            # Stängd kommun nekas alltid (K38)
            fel_st, txt_st, _ = anropa_verktyg(
                klient, sess_s, "utv_geografi_hamta_s3", {"ref": "stockholm-centrum@v1", "kommun": "stockholm"}
            )
            assert fel_st and "K38" in txt_st

            # Öppen Göteborg hämtas och registreras i serverns geo_rot!
            fel_ok, txt_ok, data_ok = anropa_verktyg(
                klient, sess_s, "utv_geografi_hamta_s3", {"ref": paket["ref"], "kommun": "goteborg"}
            )
            assert not fel_ok, txt_ok
            assert data_ok["ref"] == paket["ref"]
            assert data_ok["status"] == STATUS_PUBLICERAD
            assert set(data_ok["hamtade_lager"]) == {"gator", "nmd"}
            las_manifest(geo_rot, paket["ref"], verifiera=True)
    finally:
        app.stang()


# ------------------------------------------------------------------ 2. 1.4 config.local.toml + P0-8


def test_1_4_lagring_konfig_fran_config_local_toml_utan_env_och_p0_8_per_ruta_grind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1.4 + P0-8:
    - S3 fungerar i webb (`projektskapa`, `kartverktyg` -> `projektkalla`) och `skapa_scenario_hus`
      enbart via `[lagring]` i `config.local.toml` (0 `FLODEN_S3_*`-env-variabler!).
    - P0-8: 1 kantruta med 75 % NaN hindrar INTE `GET /api/geografier` eller centrumprojekt
      (0 % / 10 % NaN), medan projekt på själva 75 %-NaN-rutan nekas!
    """
    for v in (
        "FLODEN_S3_TYP",
        "FLODEN_LAGRING_ROT",
        "FLODEN_S3_ENDPOINT",
        "FLODEN_S3_BUCKET",
        "FLODEN_LOKAL_CACHE_MAPP",
    ):
        monkeypatch.delenv(v, raising=False)

    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path)
    # P0-8: sätt mm_0_0 till 75 % NaN (underkänd kantruta) och mm_500_500 till 10 % NaN (godkänd!)
    ri = json.loads(setup["rutindex_fil"].read_text(encoding="utf-8"))
    ri["rutor"]["mm_0_0"]["har_nan_i_karna"] = True
    ri["rutor"]["mm_0_0"]["nan_andel_karna"] = 0.75
    ri["rutor"]["mm_500_500"]["har_nan_i_karna"] = True
    ri["rutor"]["mm_500_500"]["nan_andel_karna"] = 0.10
    setup["rutindex_fil"].write_text(json.dumps(ri, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    ny_ri_sha = sha256_fil(setup["rutindex_fil"]).lower()
    man = json.loads(setup["manifest_fil"].read_text(encoding="utf-8"))
    man["lager"]["k1_rutnat"]["rutindex_sha256"] = ny_ri_sha
    man["lager"]["k1_rutnat"]["sha256"] = ny_ri_sha
    # Simulera både per-ruta underkänd flagga i kvalitetsgrind
    man["kvalitetsgrind"] = {
        "godkand": True,
        "antal_rutor": 25,
        "underkanda_rutor": ["mm_0_0"],
        "antal_underkanda_rutor": 1,
    }
    man["flaggor"] = {"kvalitetsgrind_godkand": True}
    skriv_manifest(setup["geo_rot"], man)

    # Skriv ENBART config.local.toml (inga FLODEN_S3_*-env!)
    app_rot = tmp_path / "server_rot"
    app_rot.mkdir(parents=True, exist_ok=True)
    cache_rot = tmp_path / "cache_toml"
    konfig_fil = app_rot / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    (app_rot / "config.local.toml").write_text(
        f'[lagring]\ntyp = "lokal"\nrot = "{setup["bucket"].rot.as_posix()}"\n'
        f'[lagring.lokal_cache]\nmapp = "{cache_rot.as_posix()}"\n',
        encoding="utf-8",
    )

    kfg = KontoKonfig(
        inloggning="pa",
        databas=tmp_path / "konto.sqlite",
        offentlig_url="https://floden.test",
        cookie_secure=True,
        nya_konton="inbjudan",
    )
    adapter = KontoAdapter(kfg)
    assert adapter.register is not None
    org = adapter.register.skapa_organisation("Göteborg")
    konto_id = adapter.register.forbered_konto("utredare@example.test")
    adapter.register.gor_organisationsadmin(konto_id, org)

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=konfig_fil,
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "wcache",
        korningsmapp=tmp_path / "korningar",
        konto=adapter,
        geomapp=setup["geo_rot"],
        projektmapp=tmp_path / "projekt",
        rapportmapp=tmp_path / "rapporter",
    )
    app.projekt_skapa.kommun_for = lambda _gid: las_kommun("goteborg", rot=REPO)
    try:
        # 1. GET /api/geografier visar staden trots 1 underkänd kantruta (mm_0_0)
        geos = {g["ref"]: g for g in app.projekt_skapa.geografier(konto_id)["geografier"]}
        assert setup["ref"] in geos

        # 2. Projekt på kantrutan mm_0_0 (75 % NaN) NEKAS (409)!
        with pytest.raises(FlodenWebbFel) as fel_kant:
            app.projekt_skapa.skapa(
                konto_id,
                {"geografi": setup["ref"], "namn": "Kantruta NaN", "avgransning": [100.0, 100.0, 200.0, 200.0]},
            )
        assert fel_kant.value.status_kod == 409
        assert "mm_0_0" in str(fel_kant.value)

        # 3. Centrumprojekt som täcker 10 %-NaN-rutan mm_500_500 + 0 %-NaN-rutorna LYCKAS
        #    och använder [lagring] ur config.local.toml (utan FLODEN_S3_* env)!
        skapat = app.projekt_skapa.skapa(
            konto_id,
            {"geografi": setup["ref"], "namn": "Centrum OK", "avgransning": [950.0, 950.0, 1050.0, 1050.0]},
        )
        pid = skapat["projekt_id"]
        assert (cache_rot / "s3_geo" / "goteborg" / "mm_500_500" / "k1" / "mark.tif").is_file()

        # 4. Kartverktyget (projektkalla.bygg_geografikalla) fungerar efter rensad _s3_vy enbart via config.local.toml!
        proj_mapp = tmp_path / "projekt" / "centrum-ok"
        shutil.rmtree(proj_mapp / "_s3_vy")
        kalla = app.kartverktyg.kalla(pid)
        assert kalla.slag == "geografi"
        assert (proj_mapp / "_s3_vy" / "k1" / "mm_500_500" / "mark.tif").is_file()

        # 5. skapa_scenario_hus tar emot konfig och fungerar utan FLODEN_S3_* env!
        shutil.rmtree(proj_mapp / "_s3_vy")
        scen = skapa_scenario_hus(
            proj_mapp,
            kommun=las_kommun("goteborg", rot=REPO),
            geo_rot=setup["geo_rot"],
            namn="Nytt kvarter",
            centrum=(1000.0, 1000.0),
            bredd_m=20.0,
            djup_m=20.0,
            hojd_m=12.0,
            konfig={"lagring": {"typ": "lokal", "rot": str(setup["bucket"].rot), "lokal_cache": {"mapp": str(cache_rot)}}},
            skriv=lambda _t: None,
        )
        assert scen["slug"] == "nytt-kvarter"
        assert (proj_mapp / "_s3_vy" / "k1" / "mm_500_500" / "mark.tif").is_file()
    finally:
        app.stang()


# ------------------------------------------------------------------ 3. P0-4, P1-4, P2-2, 3.3


def test_p0_4_p1_4_p2_2_och_3_3_s3_komplettera_projektflytt_och_lokala_installningar(
    tmp_path: Path,
) -> None:
    """Bevisar P0-4, P1-4, P2-2 och 3.3 samlat:
    - P0-4: S3-komplettering med öppet `skyddad_natur` bevarar `oppen_for_mcp=True`; stängd lokal fil
      på S3 stoppas (bricker aldrig S3); 1-klicksknappen filtrerar bort ev. stängd S3-version på disk
      och `flytta_projekt`/`torrkor_projektflytt` nekar flytt till stängd S3 med HTTP 409!
    - P1-4: uppgradering v1 -> v2 med enbart `skyddad_natur` eller `artfynd_publika` uppdaterar `ekologi.toml`!
    - P2-2: saknad `oppenhet.toml` på basgeografi behandlas fail-closed (`oppen_for_mcp=False`)!
    - 3.3: saknad S3-`rutindex.json` ger `GeografiFel`, `gator.gpkg` i `lager["gator"]` fungerar på S3,
      `projekt_installningar_lokalt` innehåller `projekt.namn`, och icke-snabbspår projektflytt
      från lokal geografi till S3-stadsgeografi materialiserar S3-rutor utan HTTP 409!
    """
    geo_rot = tmp_path / "geo"
    proj_rot = tmp_path / "projekt"
    kommun = _kommun_goteborg()

    # 1. P2-2: saknad oppenhet.toml på lokal bas -> fail-closed (oppen_for_mcp=False)!
    ref_saknar_opp, _, _ = _skapa_publicerad_bas(
        geo_rot, geo_id="saknar-opp", version="v1", oppen_for_mcp=True
    )
    (versionsmapp(geo_rot, "saknar-opp", "v1") / "oppenhet.toml").unlink()
    trafik_fil = _skriv_trafik_gpkg_fixture(tmp_path / "trafik.gpkg")
    res_no_opp = komplettera_geografi(
        geo_rot,
        ref_saknar_opp,
        trafik_fil=trafik_fil,
        villkor_kontrollerade=True,
        kommun=kommun,
        skriv=lambda _: None,
    )
    assert res_no_opp.oppen_for_mcp is False

    # 2. P0-4 + 3.3 på S3-stadsgeografi med NMD + gator i _lager/<sha>/
    ref_s3, m_s3, _ = _skapa_publicerad_bas(
        geo_rot, geo_id="goteborg-s3", version="v1", s3_geografi=True, oppen_for_mcp=True
    )
    # Lägg in nmd + gator.gpkg i _lager/<sha>/ på S3-v1
    nmd_tmp = tmp_path / "_nmd_s3"
    nmd_tmp.mkdir()
    (nmd_tmp / "nmd.json").write_text('{"ok": true}\n', encoding="utf-8")
    skriv_oppenhet_toml(nmd_tmp, oppen=True, licens="CC0-1.0", kalla="NMD", anledning="CC0")
    nmd_lag = lagra(geo_rot, nmd_tmp)

    gator_tmp = tmp_path / "_gator_s3"
    gator_tmp.mkdir()
    gpd.GeoDataFrame(
        {"gatunamn": ["Kungsgatan"]},
        geometry=[LineString([(E0 + 8.0, N0 + 20.0), (E0 + 32.0, N0 + 20.0)])],
        crs=3011,
    ).to_file(gator_tmp / "gator.gpkg", driver="GPKG")
    skriv_oppenhet_toml(gator_tmp, oppen=True, licens="CC0-1.0", kalla="Gator", anledning="CC0")
    gator_lag = lagra(geo_rot, gator_tmp)

    m_s3["lager"]["nmd"] = {"sha256": nmd_lag.sha256}
    m_s3["lager"]["gator"] = {"sha256": gator_lag.sha256}
    _, s3_v1_sha = skriv_manifest(geo_rot, m_s3)

    # 3.3: trafik_fran_baskarta hittar gator.gpkg i lager["gator"] på S3 utan lokal radata!
    res_gator = komplettera_geografi(
        geo_rot,
        ref_s3,
        trafik_fran_baskarta=True,
        kommun=kommun,
        skriv=lambda _: None,
    )
    assert res_gator.ref == "goteborg-s3@v2"
    assert res_gator.oppen_for_mcp is True
    assert "trafik" in res_gator.andrade_lager

    # P0-4: känd öppen källa (skyddad_natur) utan explicit villkor_kontrollerade bevarar öppenhet!
    res_sn = komplettera_geografi(
        geo_rot,
        res_gator.ref,
        hamta_skyddad_natur=True,
        skyddad_natur_hamtare=_tom_geojson_hamtare,
        skogsstyrelsen_hamtare=_tom_geojson_hamtare,
        vmi_hamtare=lambda _url: b"",
        villkor_kontrollerade=False,
        kommun=kommun,
        skriv=lambda _: None,
    )
    assert res_sn.ref == "goteborg-s3@v3"
    assert res_sn.oppen_for_mcp is True
    with (versionsmapp(geo_rot, "goteborg-s3", "v3") / "oppenhet.toml").open("rb") as fh:
        assert tomllib.load(fh)["oppen"] is True

    # P0-4: oavsiktlig K38-nedgradering på S3-geografi (lokal trad_fil utan villkor_kontrollerade) BLOCKAS!
    trad_fil = _skriv_trad_gpkg_fixture(tmp_path / "trad.gpkg")
    with pytest.raises(GeografiFel, match="K38"):
        komplettera_geografi(
            geo_rot,
            res_sn.ref,
            trad_fil=trad_fil,
            villkor_kontrollerade=False,
            kommun=kommun,
            skriv=lambda _: None,
        )

    # P0-4 + P1-4: skapa projekt på v2, lägg manuellt en trasig/stängd S3 v4 (`oppen_for_mcp=False`)
    # på disk och verifiera att 1-klicksknappen hoppar över v4 och bara erbjuder öppna v3!
    m_v3, _ = las_manifest(geo_rot, res_sn.ref, verifiera=False)
    m_v4_stangd = json.loads(json.dumps(m_v3))
    m_v4_stangd["version"] = "v4"
    m_v4_stangd["oppen_for_mcp"] = False
    m_v4_stangd["lager"]["skyddad_natur"] = {"sha256": m_v3["lager"]["skyddad_natur"]["sha256"]}
    v4_dir = versionsmapp(geo_rot, "goteborg-s3", "v4")
    v4_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(versionsmapp(geo_rot, "goteborg-s3", "v3") / "rutindex.json", v4_dir / "rutindex.json")
    skriv_oppenhet_toml(v4_dir, oppen=False, licens="intern", kalla="Stängd", anledning="Test")
    skriv_manifest(geo_rot, m_v4_stangd)

    # Skriv ett minimalt projekt på goteborg-s3@v2 med ekologi.toml pekande på v2/manifest.json
    pmapp = proj_rot / "haga-s3-p14"
    (pmapp / "fragor").mkdir(parents=True, exist_ok=True)
    _, sha_v2 = las_manifest(geo_rot, res_gator.ref, verifiera=False)
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": "floden-projekt/v1",
                "projekt_id": "haga-s3-p14",
                "namn": "Haga S3 P1-4",
                "kommun": "goteborg",
                "geografi": res_gator.ref,
                "geografi_manifest_sha256": sha_v2,
                "avgransning_3011": [E0 + 6.0, N0 + 6.0, E0 + 34.0, N0 + 34.0],
                "vatten_ruta_3011": [E0, N0, E0 + 40.0, N0 + 40.0],
                "varningar": [],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (pmapp / "scenarier.json").write_text('{"kontrakt": "floden-scenarier/v1", "scenarier": []}\n', encoding="utf-8")
    rel_v2 = f"../../../geo/goteborg-s3/v2/{MANIFEST_NAMN}"
    eko_fil = pmapp / "fragor" / "ekologi.toml"
    eko_fil.write_text(
        f'kontrakt = "K20/v1"\nfraga_id = "haga-s3-p14-ekologi"\n'
        f'[scenarier.bas]\nbas = "../_s3_vy/k1"\n'
        f'[[analyser]]\nid = "konnektivitet"\nlosare = "ekologi.konnektivitet"\n'
        f'indata = {{ geografi = "{rel_v2}" }}\n',
        encoding="utf-8",
    )

    # P0-4: 1-klicksknappen får ALDRIG erbjuda stängda v4 — den erbjuder öppna v3!
    nyare = hitta_nyare_tillaggs_geografi(pmapp, geo_rot)
    assert nyare is not None
    assert nyare["ref"] == "goteborg-s3@v3"
    assert nyare["oppen_for_mcp"] is True

    # P0-4: explicit försök att flytta (eller torrköra) till stängda S3 v4 nekas med 409!
    with pytest.raises(ProjektflyttFel) as fel_stangd:
        torrkor_projektflytt(pmapp, geo_rot, "goteborg-s3@v4")
    assert fel_stangd.value.status_kod == 409
    with pytest.raises(ProjektflyttFel) as fel_stangd2:
        flytta_projekt(pmapp, geo_rot, "goteborg-s3@v4", kommun=kommun)
    assert fel_stangd2.value.status_kod == 409
    assert las_projekt(pmapp)["geografi"] == res_gator.ref  # helt orörd!

    # P1-4: flytt v2 -> v3 (där BARA skyddad_natur ändrats!) regenererar ekologi.toml -> v3/manifest.json!
    flytt_res = flytta_projekt(pmapp, geo_rot, "goteborg-s3@v3", kommun=kommun)
    assert flytt_res["geometri_oforandrad"] is True
    assert flytt_res["regenererade_fragor"] == ["ekologi.toml"]
    assert "v3/manifest.json" in eko_fil.read_text(encoding="utf-8")

    # 3.3: projekt_installningar_lokalt inkluderar projekt.namn så projektinstallningar.ts inte kraschar!
    app_lokal = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[tmp_path / "f_lok"],
        cachemapp=tmp_path / "c_lok",
        korningsmapp=tmp_path / "k_lok",
        geomapp=geo_rot,
        projektmapp=proj_rot,
        rapportmapp=tmp_path / "r_lok",
    )
    try:
        inst_lok = projekt_installningar_lokalt(app_lokal, "haga-s3-p14")
        assert inst_lok["projekt"]["namn"] == "Haga S3 P1-4"
        assert inst_lok["projekt"]["id"] == "haga-s3-p14"
        assert inst_lok["geografi"] == "goteborg-s3@v3"
        assert isinstance(inst_lok["medlemmar"], list)
    finally:
        app_lokal.stang()

    # 3.3: saknad rutindex.json på S3-geografi kastar GeografiFel i komplettera_geografi (hoppar inte över tyst)!
    (versionsmapp(geo_rot, "goteborg-s3", "v3") / "rutindex.json").unlink()
    with pytest.raises(GeografiFel, match="rutindex"):
        komplettera_geografi(
            geo_rot,
            "goteborg-s3@v3",
            trafik_fil=trafik_fil,
            villkor_kontrollerade=True,
            kommun=kommun,
            skriv=lambda _: None,
        )


def test_3_3_icke_snabbspar_projektflytt_fran_lokal_geografi_till_s3_stadsgeografi(
    tmp_path: Path,
) -> None:
    """3.3: Befintligt lokalt projekt kan torrköras och flyttas till en S3-stadsgeografi utan HTTP 409."""
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path)
    geo_rot: Path = setup["geo_rot"]
    proj_rot = tmp_path / "projekt"
    kommun = _kommun_goteborg()

    # Bygg en vanlig lokal geografi över samma koordinater [500..1500]×[500..1500]
    lok_k1_tmp = tmp_path / "_lok_k1"
    for rx, ry in ((500.0, 500.0), (1000.0, 500.0), (500.0, 1000.0), (1000.0, 1000.0)):
        rid = f"mm_{int(rx)}_{int(ry)}"
        _skriv_syntetisk_k1_ruta(lok_k1_tmp / rid, rid, rx, ry)
    lag_lok = lagra(geo_rot, lok_k1_tmp)
    skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "goteborg-lokal-gammal",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "namn": "Lokal gammal",
            "kommun": "goteborg",
            "oppen_for_mcp": True,
            "karna_3011": [500.0, 500.0, 1500.0, 1500.0],
            "gransen_3011": [500.0, 500.0, 1500.0, 1500.0],
            "kvalitetsgrind": {"godkand": True, "k1_sha256": lag_lok.sha256},
            "flaggor": {"kvalitetsgrind_godkand": True},
            "kallor": {
                "hojd": {"kalla": "filpaket", "licens": "CC0-1.0"},
                "byggnader": {"kalla": "filpaket", "licens": "CC0-1.0", "stangd": False},
            },
            "lager": {"k1_rutnat": {"sha256": lag_lok.sha256, "rutor": ["mm_500_500", "mm_1000_500", "mm_500_1000", "mm_1000_1000"]}},
            "varningar": [],
        },
    )
    proj = skapa_projekt(
        kommun,
        ref="goteborg-lokal-gammal@v1",
        avgransning=(950.0, 950.0, 1050.0, 1050.0),
        namn="Flytt Lokal Till S3",
        konto_id=None,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={},
        konfig_fil=REPO / "config.toml",
        skriv=lambda _t: None,
    )

    cache_rot = tmp_path / "flytt_cache"
    diff = torrkor_projektflytt(
        proj.mapp,
        geo_rot,
        setup["ref"],
        lagring=setup["bucket"],
        cache_rot=cache_rot,
    )
    assert diff.geometri_oforandrad is False
    assert diff.till_geografi == setup["ref"]
    assert diff.inom_grans is True

    ut = flytta_projekt(
        proj.mapp,
        geo_rot,
        setup["ref"],
        kommun=kommun,
        lagring=setup["bucket"],
        cache_rot=cache_rot,
    )
    assert ut["status"] == "flyttat"
    assert ut["till_geografi"] == setup["ref"]
    assert (proj.mapp / "_s3_vy" / "k1" / "mm_500_500" / "mark.tif").is_file()
    sky_fil = hitta_grundfraga_fil(proj.mapp, "skyfall")
    assert sky_fil is not None
    assert "_s3_vy/k1" in sky_fil.read_text(encoding="utf-8")


def test_p2_2_mcp_utv_geografi_komplettera_nekar_saknad_oppenhet_toml_och_vmi_text(
    miljo: Miljo, tmp_path: Path
) -> None:
    """P2-2: `utv_geografi_komplettera` nekar K38 när `oppenhet.toml` saknas på disk (aldrig fail-open!),
    och verktygsbeskrivningen använder aktuellt VMI-exempel `O_VastraGotaland`."""
    _, sup_token = _skapa_superadmin(miljo)
    konfig_fil = tmp_path / "config.toml"
    konfig_fil.write_text("", encoding="utf-8")
    geo_rot = tmp_path / "geo"
    _skapa_publicerad_bas(geo_rot, geo_id="goteborg-no-opp", version="v1", oppen_for_mcp=True)
    # Ta bort oppenhet.toml på disk trots oppen_for_mcp=True i manifestet -> måste nekas fail-closed!
    (versionsmapp(geo_rot, "goteborg-no-opp", "v1") / "oppenhet.toml").unlink()

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=konfig_fil,
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
        rapportmapp=tmp_path / "rapporter",
        geomapp=geo_rot,
        projektmapp=tmp_path / "projekt",
        konto=miljo.adapter,
    )
    tjanst = FlodenTjanst(app, rot=REPO, mcp_mapp=tmp_path / "mcp")
    logg = Korlogg(tmp_path / "mcp" / "korlogg.jsonl")
    server = bygg_server(
        tjanst,
        policy=Policy(),
        logg=logg,
        miljo={"FLODEN_MCP_UTVECKLINGSLAGE": "1"},
        behorighet=miljo.adapter.har_roll,
    )
    skydd = KontoSkydd(server.streamable_http_app(host="0.0.0.0"), miljo.adapter)  # noqa: S104
    try:
        with TestClient(skydd, base_url="http://floden.test") as klient:
            sess = _initiera(klient, {"Authorization": f"Bearer {sup_token}"})
            fel, txt, _ = anropa_verktyg(
                klient,
                sess,
                "utv_geografi_komplettera",
                {"ref": "goteborg-no-opp@v1", "hamta_skyddad_natur": True, "villkor_kontrollerade": True},
            )
            assert fel and "K38" in txt
            # Verifiera även VMI-exemplet i MCP-schemat
            from tests.floden_mcp.test_mcp_http import _data, _rpc

            tools = _data(_rpc(klient, "tools/list", {}, sess, id_=9))["result"]["tools"]
            komp_tool = next(t for t in tools if t["name"] == "utv_geografi_komplettera")
            vmi_desc = komp_tool["inputSchema"]["properties"]["vmi_lan"]["description"]
            assert "O_VastraGotaland" in vmi_desc
            assert "O_Goteborg_Bohus" not in vmi_desc
    finally:
        app.stang()

