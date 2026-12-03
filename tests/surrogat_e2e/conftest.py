"""Pytest-markörer och gemensamma fixturer för `tests/surrogat_e2e/`."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from surrogat import MotorIndata
from tests.surrogat_e2e._stod import (
    A1_FACIT_FIL,
    A1_INDATA_MAPP,
    bygg_syntetisk_motor_indata,
    guldheden_tile_dir,
    lokal_geo_tillganglig,
    skriv_syntetisk_k1_v1_mapp,
)
from testsvit.k1_io import las_regn_csv
from vatten.blaytor import k1_filer, las_k1

_MILSTOLPAR: tuple[str, ...] = ("m1", "m2", "m3", "m4")
_GILTIGA_MILSTOLPAR: frozenset[str] = frozenset(_MILSTOLPAR)
_FEATURES: tuple[str, ...] = tuple(f"f{i}" for i in range(1, 9))
_GILTIGA_FEATURES: frozenset[str] = frozenset(_FEATURES)
_DELARE_RE = re.compile(r"[,/+]+")


def pytest_configure(config: pytest.Config) -> None:
    """Registrerar surrogat-E2E-markörer utan att ändra `pyproject.toml`."""
    markorer: list[str] = [
        "tier1: E2E Nivå 1 — funktionstäckning (happy path)",
        "tier2: E2E Nivå 2 — gränsvärden, hörnfall och felhantering",
        "tier3: E2E Nivå 3 — parvisa tvärfunktionskombinationer",
        "tier4: E2E Nivå 4 — verklighetsnära stadsscenarier",
        "tier5: E2E Nivå 5 — adversariella tester och täckningshärdning",
        "feature(name): E2E-koppling till specifik feature (f1..f8)",
        "target_milestone(name): mål-milstolpe (m1..m4)",
        "local_geo: kräver goteborg-guldheden@v2 mm_-209500_6412000 på disk",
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
    """Speglar `target_milestone`/`feature` och hoppar över `local_geo` bara om data saknas."""
    geo_finns = lokal_geo_tillganglig()
    skip_geo = pytest.mark.skip(
        reason="goteborg-guldheden@v2 (mm_-209500_6412000) saknas på disk"
    )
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
        if not geo_finns and item.get_closest_marker("local_geo") is not None:
            item.add_marker(skip_geo)


@pytest.fixture
def syntetisk_k1_v1_fabrik(tmp_path: Path) -> Callable[..., Path]:
    """Fabrik som skapar isolerade syntetiska K1/v1-kataloger under `tmp_path`."""
    raknare = 0

    def _skapa(namn: str | None = None, **kwargs: Any) -> Path:
        nonlocal raknare
        raknare += 1
        katalog = namn or f"k1_v1_{raknare}"
        return skriv_syntetisk_k1_v1_mapp(tmp_path / "k1_v1" / katalog, **kwargs)

    return _skapa


@pytest.fixture
def syntetisk_k1_v1_mapp(syntetisk_k1_v1_fabrik: Callable[..., Path]) -> Path:
    """Färdig syntetisk `K1/v1`-katalog i `tmp_path`."""
    return syntetisk_k1_v1_fabrik()


@pytest.fixture
def syntetisk_motor_indata() -> MotorIndata:
    """Deterministisk syntetisk `MotorIndata` med sluttande bassäng i EPSG:3011."""
    return bygg_syntetisk_motor_indata()


@pytest.fixture
def a1_k1_indata() -> Any:
    """Laddar incheckad `testsvit/A1_enkel_sanka/indata` via `las_k1(k1_filer(...))`."""
    return las_k1(k1_filer(A1_INDATA_MAPP))


@pytest.fixture
def a1_facit() -> dict[str, Any]:
    """Laddar analytiskt facit för `testsvit/A1_enkel_sanka`."""
    return dict(json.loads(A1_FACIT_FIL.read_text(encoding="utf-8")))


@pytest.fixture
def a1_regn_serie() -> list[tuple[float, float]]:
    """Laddar `testsvit/A1_enkel_sanka/indata/regn.csv`."""
    return las_regn_csv(A1_INDATA_MAPP / "regn.csv")


@pytest.fixture
def guldheden_tile_mapp() -> Path:
    """Resolver för lokal `goteborg-guldheden@v2` `mm_-209500_6412000`."""
    ruta = guldheden_tile_dir()
    if ruta is None:
        pytest.skip("goteborg-guldheden@v2 (mm_-209500_6412000) saknas på disk")
    return ruta
