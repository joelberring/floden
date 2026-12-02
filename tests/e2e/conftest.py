"""Delade pytest-markörer och fixturer för E2E-sviten (`tests/e2e/`).

Skuggar med avsikt inga befintliga fixturnamn som importeras av äldre E2E-tester
(`idp`, `klocka`, `miljo`, `demo`, `demo_mall`, `lm`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from numpy.typing import NDArray

from konto.adapter import KontoAdapter
from konto.leverantor import google
from tests.e2e._stod import (
    REPO_ROT,
    skriv_syntetisk_horisont_npz,
    skriv_syntetisk_k1_v2_ruta,
)
from tests.konto.conftest import Miljo, bygg_konfig
from tests.konto.fake_idp import FalskIdp, Klocka
from webb.api import FlodenApiApp

_MILSTOLPAR: tuple[str, ...] = ("baseline", "m1", "m2", "m3", "m4", "m5", "m6")
_GILTIGA_MILSTOLPAR: frozenset[str] = frozenset(_MILSTOLPAR)
_FEATURES: tuple[str, ...] = tuple(f"f{i}" for i in range(1, 16))
_GILTIGA_FEATURES: frozenset[str] = frozenset(_FEATURES)
_DELARE_RE = re.compile(r"[,/+]+")


def pytest_configure(config: pytest.Config) -> None:
    """Registrerar E2E-markörer utan att ändra `pyproject.toml`."""
    markorer: list[str] = [
        "tier1: E2E Nivå 1 — funktionstäckning (happy path)",
        "tier2: E2E Nivå 2 — gränsvärden, hörnfall och felhantering",
        "tier3: E2E Nivå 3 — parvisa tvärfunktionskombinationer",
        "tier4: E2E Nivå 4 — verklighetsnära Göteborgsscenarier",
        "feature(name): E2E-koppling till specifik feature (F1..F15)",
        "target_milestone(name): mål-milstolpe (baseline, M1..M6)",
        "local_geo: kräver lokala K1-data under data/lokal/geo/",
        "nord2000_grupp_n: kräver testsvit/N_nord2000 lokalt",
        "radiance: kräver lokal Radiance (rtrace/oconv) eller körande Docker",
        "smhi_raster: kräver lokalt SMHI 2026 10 m GeoTIFF-raster",
        *(f"{m}: mål-milstolpe {m}" for m in _MILSTOLPAR),
        *(f"{f}: E2E-koppling till feature {f.upper()}" for f in _FEATURES),
    ]
    for rad in markorer:
        config.addinivalue_line("markers", rad)


def _extrahera_sluggar(markor: pytest.Mark, giltiga: frozenset[str]) -> list[str]:
    sluggar: list[str] = []
    for arg in markor.args:
        if not isinstance(arg, str):
            continue
        for delstr in _DELARE_RE.split(arg):
            slug = delstr.strip().lower()
            if slug in giltiga:
                sluggar.append(slug)
    return sluggar


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Speglar `target_milestone(...)` och `feature(...)` till rena `-m`-markörer."""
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
def e2e_miljo(tmp_path: Path) -> Miljo:
    """Isolerad kontomiljö (`FalskIdp` + `Klocka` + `KontoAdapter`) under `tmp_path`."""
    e2e_klocka = Klocka()
    e2e_idp = FalskIdp(e2e_klocka)
    lev = google(
        e2e_idp.klient_id,
        e2e_idp.hemlighet,
        discovery_url=e2e_idp.discovery_url,
        issuers=(e2e_idp.issuer,),
    )
    konfig = bygg_konfig(tmp_path, databas=tmp_path / "e2e_konto.sqlite")
    adapter = KontoAdapter(
        konfig, hamtare=e2e_idp, klocka=e2e_klocka, leverantorer={"google": lev}
    )
    assert adapter.register is not None
    return Miljo(adapter, adapter.register, e2e_idp, e2e_klocka)


@pytest.fixture
def e2e_api_app(tmp_path: Path, e2e_miljo: Miljo) -> Iterator[FlodenApiApp]:
    """Isolerad `FlodenApiApp` med separata mappar under `tmp_path` och ren stängning."""
    bas = tmp_path / "e2e_app"
    bas.mkdir(parents=True, exist_ok=True)
    app = FlodenApiApp(
        testsvit_rot=REPO_ROT / "testsvit",
        konfig_fil=bas / "e2e_konfig_saknas.toml",
        fragemappar=[],
        cachemapp=bas / "cache",
        korningsmapp=bas / "korningar",
        konto=e2e_miljo.adapter,
        klientmapp=REPO_ROT / "webb" / "dist",
        kartverktygsmapp=bas / "kartverktyg",
        datamappar=[tmp_path],
        rapportmapp=bas / "rapporter",
        geomapp=bas / "geo",
        projektmapp=bas / "projekt",
    )
    try:
        yield app
    finally:
        app.stang()


@pytest.fixture
def syntetisk_k1_ruta_fabrik(tmp_path: Path) -> Callable[..., Path]:
    """Fabrik som skapar syntetiska K1 v2-rutkataloger isolerade under `tmp_path`."""
    raknare = 0

    def _skapa(
        namn: str | None = None,
        *,
        mapp: Path | None = None,
        **kwargs: Any,
    ) -> Path:
        nonlocal raknare
        raknare += 1
        if mapp is not None:
            mal = Path(mapp)
        else:
            origo_x = float(kwargs.get("origo_x", -210000.0))
            origo_y = float(kwargs.get("origo_y", 6413500.0))
            std_namn = f"mm_{int(round(origo_x))}_{int(round(origo_y))}"
            katalog_namn = namn or (std_namn if raknare == 1 else f"{std_namn}_{raknare}")
            mal = tmp_path / "k1_rutor" / katalog_namn
        return skriv_syntetisk_k1_v2_ruta(mal, **kwargs)

    return _skapa


@pytest.fixture
def syntetisk_horisont_fabrik(tmp_path: Path) -> Callable[..., Path]:
    """Fabrik som skriver deterministiska `horisont.npz` (`K=180`) under `tmp_path`."""
    raknare = 0

    def _skapa(
        filnamn: str | None = None,
        *,
        sokvag: Path | None = None,
        k: int = 180,
        hojd: int = 32,
        bredd: int = 32,
        horisont_rad: float | NDArray[Any] = 0.0,
    ) -> Path:
        nonlocal raknare
        raknare += 1
        if sokvag is not None:
            mal = Path(sokvag)
        else:
            namn = filnamn or ("horisont.npz" if raknare == 1 else f"horisont_{raknare}.npz")
            mal = tmp_path / "horisont" / namn
        return skriv_syntetisk_horisont_npz(
            mal, k=k, hojd=hojd, bredd=bredd, horisont_rad=horisont_rad
        )

    return _skapa
