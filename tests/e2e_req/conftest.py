"""Self-contained opaque-box E2E fixtures, markers, and invariants (`tests/e2e_req/`)."""

from __future__ import annotations

import io
import json
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from numpy.typing import NDArray

from gemensamt.hash import sha256_fil
from geografi.modell import KONTRAKT_GEOGRAFI, lagra, skriv_manifest
from kommuner.konfig import las_kommun
from kommuner.projekt import las_projekt, skapa_projekt
from konto.adapter import KontoAdapter
from konto.konfig import KontoKonfig
from konto.register import Register
from konto.sessioner import Sessioner, kaknamn
from markmodell.brytlinjer import Brytlinje
from markmodell.byggnadsregister import ByggnadsKandidat
from markmodell.hinder_oppningar import HARDGJORT
from markmodell.pipeline import bygg_markmodell_ruta
from markmodell.rutnat import Ruta
from webb.api import FlodenApiApp

REPO_ROT: Path = Path(__file__).resolve().parents[2]

# Gothenburg open-data coordinate anchor (SWEREF 99 18 00, EPSG:3011)
GOTEBORG_ORIGO_E: float = -210000.0
GOTEBORG_ORIGO_N: float = 6413500.0
GOTEBORG_3011_E_BOUNDS: tuple[float, float] = (-235000.0, -185000.0)
GOTEBORG_3011_N_BOUNDS: tuple[float, float] = (6385000.0, 6440000.0)

# Immutable SHA-256 locks enforced by F9 / F13
LOCKED_SHA256: dict[str, str] = {
    "data/mcp/metodstatus.toml": (
        "60f1116bda44081b880ff96d0082251c75a037383f42f7968a9595990dc5fd72"
    ),
    "docs/DATAKONTRAKT.md": (
        "1d30cbc7674b136899bd3a4edf21cf3b5ea88379a76659c35cd33ce18e0eb288"
    ),
    "docs/BESLUT.md": (
        "501494ca618c2e061fff23c893b4f2e9eebf7e44e6c9f703d8050ae06c0b5506"
    ),
}

# Closed Stockholm / non-public paths that must never leak into open examples or images
CLOSED_DATA_MARKERS: tuple[str, ...] = (
    "stockholm.geojson",
    "stockholm.toml",
    "stockholm-test",
    "data/lokal/geo/stockholm",
    "config.local.toml",
    "data/intern/",
    "data/ledningar/",
    "testsvit/N_nord2000",
)

_MILSTOLPAR: tuple[str, ...] = ("m1", "m2", "m3", "m4", "m5", "e2e", "final")
_GILTIGA_MILSTOLPAR: frozenset[str] = frozenset(_MILSTOLPAR)
_FEATURES: tuple[str, ...] = tuple(f"f{i}" for i in range(1, 14))
_GILTIGA_FEATURES: frozenset[str] = frozenset(_FEATURES)
_DELARE_RE = re.compile(r"[,/+]+")


def pytest_configure(config: pytest.Config) -> None:
    """Register requirement-driven E2E markers locally in `tests/e2e_req/`."""
    markorer: list[str] = [
        "tier1: E2E Tier 1 — isolated feature coverage (F1..F13)",
        "tier2: E2E Tier 2 — boundary, corner, and negative-input cases",
        "tier3: E2E Tier 3 — pairwise cross-feature combinations",
        "tier4: E2E Tier 4 — real-world urban-planning application scenarios",
        "feature(name): maps test to Feature Inventory item (f1..f13)",
        "target_milestone(name): maps test to target milestone (m1..m5, final)",
        *(f"{m}: milestone {m}" for m in _MILSTOLPAR),
        *(f"{f}: feature {f.upper()}" for f in _FEATURES),
    ]
    for rad in markorer:
        config.addinivalue_line("markers", rad)


def _extrahera_sluggar(mark: pytest.Mark, giltiga: frozenset[str]) -> list[str]:
    sluggar: list[str] = []
    for arg in mark.args:
        if not isinstance(arg, str):
            continue
        for delstr in _DELARE_RE.split(arg):
            slug = delstr.strip().lower()
            if slug in giltiga:
                sluggar.append(slug)
    return sluggar


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mirror `feature(...)` and `target_milestone(...)` args to plain `-m` markers."""
    for item in items:
        befintliga = {m.name for m in item.own_markers}
        for m in item.iter_markers(name="target_milestone"):
            for slug in _extrahera_sluggar(m, _GILTIGA_MILSTOLPAR):
                if slug not in befintliga:
                    item.add_marker(getattr(pytest.mark, slug))
                    befintliga.add(slug)
        for m in item.iter_markers(name="feature"):
            for slug in _extrahera_sluggar(m, _GILTIGA_FEATURES):
                if slug not in befintliga:
                    item.add_marker(getattr(pytest.mark, slug))
                    befintliga.add(slug)


@pytest.fixture
def repo_root() -> Path:
    """Repository root (`/Users/joelberring/code/floden`)."""
    return REPO_ROT


@dataclass
class GbgProjektMiljo:
    """Isolated Gothenburg K1 v2 project + `FlodenApiApp` workspace."""

    bas: Path
    geo_rot: Path
    projekt_rot: Path
    projekt_id: str
    projekt_mapp: Path
    app: FlodenApiApp
    origo_e: float
    origo_n: float
    storlek_m: float
    dx_m: float
    byggnad_bef_id: str

    def anropa(
        self,
        metod: str,
        sokvag: str,
        payload: Mapping[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        kropp = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else b""
        )
        status, _, body = self.app.hantera_forfragan(metod, sokvag, kropp)
        return status, json.loads(body.decode("utf-8"))


@dataclass
class AuthKlient:
    """Authenticated HTTP client helper using `FlodenApiApp.hantera_http`."""

    app: FlodenApiApp
    konto_id: str
    headers: dict[str, str]

    def anropa(
        self,
        metod: str,
        sokvag: str,
        payload: Mapping[str, Any] | None = None,
        *,
        med_auth: bool = True,
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        kropp = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else b""
        )
        rubriker = dict(self.headers) if med_auth else {}
        return self.app.hantera_http(metod, sokvag, rubriker, lambda: kropp)


def _bygg_gbg_projekt_miljo(
    tmp_path: Path,
    *,
    med_nmd: bool = True,
    med_nan: bool = False,
    med_auth: bool = False,
) -> tuple[GbgProjektMiljo, AuthKlient | None, KontoAdapter | None]:
    """Create a synthetic open Gothenburg K1 v2 geography and project in `tmp_path`."""
    bas = tmp_path / "floden_e2e_req"
    bas.mkdir(parents=True, exist_ok=True)
    e0, n0 = GOTEBORG_ORIGO_E, GOTEBORG_ORIGO_N
    storlek_m, dx_m = 80.0, 2.0
    ruta = Ruta(e0, n0, storlek_m, 0.0, dx_m)
    ex, ny = ruta.cell_centra_en()
    gx, gy = np.meshgrid(ex, ny)

    # Sloped Gothenburg courtyard with two depressions + saddle for realistic water/SVF physics
    z = (12.0 + 0.015 * (gx - e0) + 0.01 * (gy - n0)).astype(np.float32)
    d1 = np.hypot(gx - (e0 + 24.0), gy - (n0 + 24.0))
    d2 = np.hypot(gx - (e0 + 56.0), gy - (n0 + 24.0))
    z -= (1.4 * np.exp(-((d1 / 12.0) ** 2))).astype(np.float32)
    z -= (1.1 * np.exp(-((d2 / 12.0) ** 2))).astype(np.float32)
    if med_nan:
        z[0:2, 0:4] = np.nan

    slag = np.full(ruta.form_rc, HARDGJORT, dtype=np.uint8)
    # Add grass strip along south edge
    slag[-4:, :] = np.uint8(4)

    bef_hus = ByggnadsKandidat(
        byggnad_id="gbg_bef_hus_1",
        polygon=(
            (e0 + 10.0, n0 + 50.0),
            (e0 + 26.0, n0 + 50.0),
            (e0 + 26.0, n0 + 66.0),
            (e0 + 10.0, n0 + 66.0),
        ),
        tak_rh2000=24.0,
        hojd_m=12.0,
        kalla="syntetisk_gbg",
    )
    bryt = (
        Brytlinje(
            typ="kantsten",
            hojd_m=0.15,
            punkter=((e0 + 38.0, n0 + 12.0), (e0 + 38.0, n0 + 36.0)),
            kalla="syntetisk_gbg",
        ),
    )

    k1_tmp = bas / "_k1_build"
    bygg_markmodell_ruta(
        ruta,
        k1_tmp,
        grund_z=z,
        markslag_grund=slag,
        byggnadskandidater=(bef_hus,),
        brytlinjer=bryt,
        byggnadshojd_fran_laser=False,
        kodversion="e2e-req",
        start_tid="2026-12-03T10:00:00+00:00",
    )

    geo_rot = bas / "geo"
    proj_rot = bas / "projekt"
    k1_lager = lagra(geo_rot, k1_tmp)

    lager_manifest: dict[str, Any] = {
        "k1_rutnat": {"sha256": k1_lager.sha256},
    }
    if med_nmd:
        from data_inlasning.nmd import NmdLager, skriv_nmd

        nmd_tmp = bas / "_nmd_build"
        nmd_tmp.mkdir(parents=True, exist_ok=True)
        nmd_cell_m = 10.0
        nmd_arr = np.full((12, 12), 53, dtype=np.uint8)
        nmd_arr[2:6, 2:5] = 111
        nmd_arr[6:10, 7:10] = 115
        skriv_nmd(
            NmdLager(nmd_arr, e0 - 20.0, n0 + storlek_m + 20.0, nmd_cell_m),
            nmd_tmp / "nmd.tif",
        )
        nmd_lager = lagra(geo_rot, nmd_tmp)
        lager_manifest["nmd"] = {
            "sha256": nmd_lager.sha256,
            "buffert_m": 100.0,
            "cell_m": nmd_cell_m,
        }

    manifest: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": "goteborg-e2e",
        "version": "v1",
        "namn": "Göteborg E2E Syntetisk",
        "kommun": "goteborg",
        "status": "publicerad",
        "kvalitetsgrind": {"godkand": True},
        "karna_3011": [e0 + 2.0, n0 + 2.0, e0 + storlek_m - 2.0, n0 + storlek_m - 2.0],
        "gransen_3011": [e0, n0, e0 + storlek_m, n0 + storlek_m],
        "lager": lager_manifest,
        "kallor": {
            "hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk Göteborg E2E"},
            "byggnader": {"licens": "CC0-1.0", "kalla": "Syntetisk Göteborg E2E"},
        },
        "oppen_for_mcp": True,
    }
    skriv_manifest(geo_rot, manifest)
    (geo_rot / "goteborg-e2e" / "v1" / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )

    kommun = las_kommun("goteborg", rot=REPO_ROT)
    konto_adapter: KontoAdapter | None = None
    auth_klient: AuthKlient | None = None
    register: Register | None = None
    org_id: str | None = None
    konto_id: str | None = None

    if med_auth:
        konfig_k = KontoKonfig(
            inloggning="pa",
            databas=bas / "konto.sqlite",
            offentlig_url="https://floden.test",
            cookie_secure=True,
            nya_konton="inbjudan",
        )
        konto_adapter = KontoAdapter(konfig_k)
        register = konto_adapter.register
        assert register is not None
        org_id = register.skapa_organisation("Göteborg Testorg")
        konto_id = register.forbered_konto("utredare@goteborg.test", namn="Göteborg Utredare")
        register.gor_organisationsadmin(konto_id, org_id)

    res = skapa_projekt(
        kommun,
        ref="goteborg-e2e@v1",
        avgransning=(e0 + 4.0, n0 + 4.0, e0 + storlek_m - 4.0, n0 + storlek_m - 4.0),
        namn="Göteborg E2E Kvarter",
        konto_id=konto_id,
        organisation_id=org_id,
        geo_rot=geo_rot,
        projektrot=proj_rot,
        konfig={"konto": {"inloggning": "pa"}} if med_auth else {},
        konfig_fil=bas / "saknas_config.toml",
        skriv=lambda _msg: None,
        register=register,
    )

    # Identify exact persisted byggnad_id from K1 byggnader.gpkg
    from karna.geometri import las_byggnader

    bygg_id = bef_hus.byggnad_id
    for k1_ruta in sorted((geo_rot / "_lager" / k1_lager.sha256).glob("mm_*")):
        poster = las_byggnader(k1_ruta)
        if poster:
            bygg_id = poster[0].byggnad_id
            break

    projekt_data = las_projekt(res.mapp)
    projekt_id = str(projekt_data.get("register_id") or res.projekt_id)
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=bas / "saknas_config.toml",
        fragemappar=[],
        cachemapp=bas / "cache",
        korningsmapp=bas / "korningar",
        konto=konto_adapter,
        klientmapp=REPO_ROT / "webb" / "dist",
        kartverktygsmapp=bas / "kartverktyg",
        datamappar=[bas],
        rapportmapp=bas / "rapporter",
        geomapp=geo_rot,
        projektmapp=proj_rot,
    )

    if med_auth and konto_adapter is not None and register is not None and konto_id is not None:
        sessioner = Sessioner(register, konto_adapter.konfig)
        ny_sess = sessioner.skapa(konto_id)
        kakor = kaknamn(True)
        headers = {
            "Cookie": f"{kakor.session}={ny_sess.token}; {kakor.csrf}={ny_sess.csrf}",
            "X-Floden-CSRF": ny_sess.csrf,
            "Origin": "https://floden.test",
            "Host": "floden.test",
        }
        auth_klient = AuthKlient(app=app, konto_id=konto_id, headers=headers)

    miljo = GbgProjektMiljo(
        bas=bas,
        geo_rot=geo_rot,
        projekt_rot=proj_rot,
        projekt_id=projekt_id,
        projekt_mapp=res.mapp,
        app=app,
        origo_e=e0,
        origo_n=n0,
        storlek_m=storlek_m,
        dx_m=dx_m,
        byggnad_bef_id=bygg_id,
    )
    return miljo, auth_klient, konto_adapter


@pytest.fixture
def gbg_project_app(tmp_path: Path) -> Iterator[GbgProjektMiljo]:
    """Isolated open Gothenburg K1 v2 project + `FlodenApiApp` (no auth)."""
    miljo, _, _ = _bygg_gbg_projekt_miljo(tmp_path, med_nmd=True, med_nan=False, med_auth=False)
    try:
        yield miljo
    finally:
        miljo.app.stang()


@pytest.fixture
def gbg_project_nan_app(tmp_path: Path) -> Iterator[GbgProjektMiljo]:
    """Isolated open Gothenburg K1 v2 project containing NaN terrain cells."""
    miljo, _, _ = _bygg_gbg_projekt_miljo(tmp_path, med_nmd=True, med_nan=True, med_auth=False)
    try:
        yield miljo
    finally:
        miljo.app.stang()


@pytest.fixture
def gbg_auth_project_app(tmp_path: Path) -> Iterator[tuple[GbgProjektMiljo, AuthKlient]]:
    """Isolated authenticated Gothenburg K1 v2 project + `AuthKlient` (`hantera_http`)."""
    miljo, auth, _ = _bygg_gbg_projekt_miljo(tmp_path, med_nmd=True, med_nan=False, med_auth=True)
    assert auth is not None
    try:
        yield miljo, auth
    finally:
        miljo.app.stang()


@pytest.fixture
def gbg_k1_tile_factory(tmp_path: Path) -> Callable[..., Path]:
    """Factory creating synthetic Gothenburg EPSG:3011 K1 v2 tiles in `tmp_path`."""
    counter = 0

    def _skapa(
        *,
        storlek_px: int = 24,
        dx_m: float = 2.0,
        terrang_z: NDArray[Any] | None = None,
        markslag: NDArray[Any] | None = None,
        byggnader: Sequence[ByggnadsKandidat] = (),
        brytlinjer: Sequence[Brytlinje] = (),
    ) -> Path:
        nonlocal counter
        counter += 1
        rot = tmp_path / f"k1_gbg_{counter}"
        ruta = Ruta(
            GOTEBORG_ORIGO_E,
            GOTEBORG_ORIGO_N,
            float(storlek_px) * float(dx_m),
            0.0,
            float(dx_m),
        )
        z = (
            np.asarray(terrang_z, dtype=np.float32)
            if terrang_z is not None
            else np.full(ruta.form_rc, 10.0, dtype=np.float32)
        )
        slag = (
            np.asarray(markslag, dtype=np.uint8)
            if markslag is not None
            else np.full(ruta.form_rc, HARDGJORT, dtype=np.uint8)
        )
        bygg_markmodell_ruta(
            ruta,
            rot,
            grund_z=z,
            markslag_grund=slag,
            byggnadskandidater=tuple(byggnader),
            brytlinjer=tuple(brytlinjer),
            byggnadshojd_fran_laser=False,
            kodversion="e2e-req-tile",
            start_tid="2026-12-03T10:00:00+00:00",
        )
        return rot / ruta.namn

    return _skapa


def verifiera_lasta_sha256() -> dict[str, str]:
    """Compute current SHA-256 digests for all locked governance files."""
    return {rel: sha256_fil(REPO_ROT / rel) for rel in LOCKED_SHA256}


def skapa_k20_buller_korning(
    miljo: GbgProjektMiljo,
    *,
    korning_id: str = "k20-buller-e2e",
) -> str:
    """Create and execute a real K20 `buller.nord2000` run inside `miljo`."""
    kalla = miljo.app.kartverktyg.kalla(miljo.projekt_id)
    mall = next(iter(kalla.mallar.values()))
    fragedir = kalla.fragedir or miljo.app.kartverktyg.fragedir
    fragedir.mkdir(parents=True, exist_ok=True)
    e0, n0 = miljo.origo_e, miljo.origo_n
    fraga_id = f"e2e-{korning_id}"
    fraga_fil = fragedir / f"{fraga_id}.json"
    fraga_fil.write_text(
        json.dumps(
            {
                "kontrakt": "K20/v1",
                "fraga_id": fraga_id,
                "beskrivning": f"E2E-req buller K20 ({korning_id})",
                "scenarier": {"fore": {"bas": str(mall.bas)}},
                "analyser": [
                    {
                        "id": "buller",
                        "losare": "buller.nord2000",
                        "scenarier": ["fore"],
                        "parametrar": {
                            "vagsegment": [
                                {
                                    "id": "gbg_k20_vag",
                                    "koordinater": [
                                        [e0 + 8.0, n0 + 10.0],
                                        [e0 + 70.0, n0 + 10.0],
                                    ],
                                    "adt_fordon_dygn": 5000,
                                    "hastighet_km_h": 50.0,
                                    "andel_tung_pct": 8.0,
                                }
                            ],
                            "raster_cell_m": 10.0,
                            "fasad_steg_m": 10.0,
                            "max_vaningar": 1,
                            "reflexordning": 0,
                        },
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    ref = next(
        r for r, f in miljo.app.fragor._fragefiler().items() if f.resolve() == fraga_fil.resolve()
    )
    status, _ = miljo.app.fragor.kor_synkront(ref, korning_id, miljo.projekt_id)
    assert status["status"] == "klar", status
    return korning_id


def skapa_k20_luft_korning(
    miljo: GbgProjektMiljo,
    *,
    losare: str = "luft.mkn",
    korning_id: str = "k20-luft-e2e",
) -> str:
    """Create and execute a real K20 `luft.mkn`, `luft.vindkomfort`, or `luft.halt` run."""
    kalla = miljo.app.kartverktyg.kalla(miljo.projekt_id)
    mall = next(iter(kalla.mallar.values()))
    fragedir = kalla.fragedir or miljo.app.kartverktyg.fragedir
    fragedir.mkdir(parents=True, exist_ok=True)
    fraga_id = f"e2e-{korning_id}"
    fraga_fil = fragedir / f"{fraga_id}.json"
    if losare == "luft.mkn":
        csv_fore = miljo.bas / f"{korning_id}_fore.csv"
        csv_fore.write_text(
            "tid,lokal_ug_m3\n"
            + "\n".join(f"{i},{6.0 + (i % 7)}" for i in range(48))
            + "\n",
            encoding="utf-8",
        )
        csv_efter = miljo.bas / f"{korning_id}_efter.csv"
        csv_efter.write_text(
            "tid,lokal_ug_m3\n"
            + "\n".join(f"{i},{4.0 + (i % 6)}" for i in range(48))
            + "\n",
            encoding="utf-8",
        )
        analyser = [
            {
                "id": "mkn_fore",
                "losare": "luft.mkn",
                "parametrar": {
                    "bakgrund_ug_m3": 12.0,
                    "emissionsfaktor_intervall": [0.85, 1.15],
                    "depositionsfaktor_intervall": [1.0, 1.0],
                    "grans_dygn_ug_m3": 50.0,
                    "max_dygn_ar": 35,
                },
                "indata": {"timserie": str(csv_fore)},
            },
            {
                "id": "mkn_efter",
                "losare": "luft.mkn",
                "parametrar": {
                    "bakgrund_ug_m3": 12.0,
                    "emissionsfaktor_intervall": [0.85, 1.15],
                    "depositionsfaktor_intervall": [1.0, 1.0],
                    "grans_dygn_ug_m3": 50.0,
                    "max_dygn_ar": 35,
                },
                "indata": {"timserie": str(csv_efter)},
            },
        ]
    elif losare == "luft.vindkomfort":
        vader_csv = miljo.bas / f"{korning_id}_vader.csv"
        vader_csv.write_text(
            "tid,vindriktning_grad,vindhastighet_m_s\n0,270,5.0\n",
            encoding="utf-8",
        )
        analyser = [
            {
                "id": "vindkomfort",
                "losare": "luft.vindkomfort",
                "scenarier": ["fore"],
                "indata": {"vader": str(vader_csv)},
                "parametrar": {
                    "dx_m": 6.0,
                    "riktningar": 2,
                    "backend": "numpy",
                    "metod": "snabbvind",
                    "genomstromningar": 0.5,
                },
            }
        ]
    elif losare == "luft.halt":
        import geopandas as gpd
        from shapely.geometry import LineString

        e0, n0 = miljo.origo_e, miljo.origo_n
        vader_csv = miljo.bas / f"{korning_id}_vader.csv"
        vader_csv.write_text(
            "tid,vindriktning_grad,vindhastighet_m_s\n0,270,5.0\n",
            encoding="utf-8",
        )
        vagar_gpkg = miljo.bas / f"{korning_id}_vagar.gpkg"
        gdf = gpd.GeoDataFrame(
            {"emission_g_m_s": [0.001]},
            geometry=[LineString([(e0 + 8.0, n0 + 10.0), (e0 + 70.0, n0 + 10.0)])],
            crs="EPSG:3011",
        )
        gdf.to_file(vagar_gpkg, driver="GPKG")
        analyser = [
            {
                "id": "halt",
                "losare": "luft.halt",
                "scenarier": ["fore"],
                "indata": {"vagar": str(vagar_gpkg), "vader": str(vader_csv)},
                "parametrar": {
                    "dx_m": 6.0,
                    "riktningar": 2,
                    "backend": "numpy",
                    "metod": "snabbvind",
                    "amne": "NOx",
                },
            }
        ]
    else:
        raise ValueError(f"Okänd luftlösare: {losare}")

    fraga_fil.write_text(
        json.dumps(
            {
                "kontrakt": "K20/v1",
                "fraga_id": fraga_id,
                "beskrivning": f"E2E-req {losare} ({korning_id})",
                "scenarier": {"fore": {"bas": str(mall.bas)}},
                "analyser": analyser,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    ref = next(
        r for r, f in miljo.app.fragor._fragefiler().items() if f.resolve() == fraga_fil.resolve()
    )
    status, _ = miljo.app.fragor.kor_synkront(ref, korning_id, miljo.projekt_id)
    assert status["status"] == "klar", status
    return korning_id


def polla_rapportjobb(
    miljo: GbgProjektMiljo,
    jobb_id: str,
    *,
    klient: AuthKlient | None = None,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Poll `GET /api/projekt/<id>/rapporter/jobb/<jobb_id>` until terminal status."""
    slut_tid = time.monotonic() + timeout_s
    path = f"/api/projekt/{miljo.projekt_id}/rapporter/jobb/{jobb_id}"
    last: dict[str, Any] = {}
    while time.monotonic() < slut_tid:
        if klient is not None:
            st, _, raw = klient.anropa("GET", path, med_auth=True)
            last = json.loads(raw.decode("utf-8"))
        else:
            st, last = miljo.anropa("GET", path)
        assert st == 200, last
        if last.get("status") in ("klar", "fel"):
            return last
        time.sleep(0.1)
    raise AssertionError(f"Rapportjobb {jobb_id} blev inte klart inom {timeout_s}s: {last}")


def las_pdf_text(pdf_bytes: bytes) -> str:
    """Extract normalized whitespace-collapsed text from exported PDF bytes."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    raw = "\n".join(page.extract_text() or "" for page in reader.pages)
    return " ".join(raw.split())


def las_docx_text(docx_bytes: bytes) -> str:
    """Extract normalized whitespace-collapsed paragraph and table text from DOCX bytes."""
    import docx

    doc = docx.Document(io.BytesIO(docx_bytes))
    parts = [p.text for p in doc.paragraphs]
    parts.extend(
        cell.text for tbl in doc.tables for row in tbl.rows for cell in row.cells
    )
    return " ".join("\n".join(parts).split())
