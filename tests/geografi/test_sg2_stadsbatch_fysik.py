# ruff: noqa: E501
"""Wave 2-tester för PR 1 (`sg2-stadsbatch-fysik`): P0-1, P0-5, P0-6, P0-8, P0-9, P1-1, P1-2, P1-3, 1.6, P2-1, A18.

SYNTETISKT: använder `LokalLagring`, syntetiska filpaket (ZIP), syntetisk NMD och syntetiska K1-rutor
utan nätverksanrop.
"""

from __future__ import annotations

import importlib.util
import json
import math
import zipfile
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds
from shapely.geometry import LineString

import geografi.mappa as mappa_mod
import geografi.stadsbatch as stadsbatch_mod
from dagsljus.exempelkvarter import bygg_ruta, rektangel
from dagsljus.floden_losare import SvfMark
from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import LokalLagring, ObjektLagring
from geografi.mappa_horisont import (
    berakna_horisont_for_ruta,
    brann_in_nmd_i_ruta_markslag,
    dagsljus_paverkansradie_med_cell_m,
    hitta_dagsljus_grannrutor_euklidiskt,
    nmd_till_gronyte_markslag,
)
from geografi.modell import las_manifest, trad_filer, trad_hash
from geografi.rutindex import RutPost, las_rutindex
from geografi.s3_sync import (
    HORISONT_MANIFEST_FIL,
    SANKGRAF_K2_MANIFEST_FIL,
    horisont_s3_nyckel,
    k1_s3_nyckel,
    sankgraf_k2_s3_nyckel,
)
from geografi.stadsbatch import (
    KONTRAKT_S3_LAGER,
    LAGER_FILER_FIL,
    StadsbatchKonfig,
    kor_stadsbatch,
)
from karna.rutscenario import Ruta as ScenarioRuta
from karna.rutscenario import RutScenario
from kommuner.skapa import skriv_omrade_gpkg
from markmodell.hinder_oppningar import BERG, BYGGNAD, GRAS, GRUS, SKOG, VATTEN
from markmodell.rutnat import Ruta
from testsvit.k1_io import las_geotiff, skriv_geotiff

REPO = Path(__file__).resolve().parents[2]
HOJD_URL = "https://opengeodata.goteborg.se/downloads/hojdmodell/sg2_test.zip"
BASK_URL = "https://opengeodata.goteborg.se/downloads/baskarta/baskarta_shp_v2.zip"
NMD_URL = "https://geodata.naturvardsverket.se/nedladdning/marktacke/NMD2018/bas_lan_ogen/O_lan_nmd2018bas_ogeneraliserad_v1_1.zip"


class _RaknandeLagring(ObjektLagring):
    """Spion-wrapper runt `LokalLagring` som räknar varje `ladda_ner_fil`-anrop."""

    def __init__(self, inre: LokalLagring) -> None:
        self._inre = inre
        self.nedladdade: list[str] = []

    def finns(self, nyckel: str) -> bool:
        return self._inre.finns(nyckel)

    def ladda_upp_fil(self, lokal_fil: str | Path, nyckel: str, *, sha256: str | None = None) -> str:
        return self._inre.ladda_upp_fil(lokal_fil, nyckel, sha256=sha256)

    def ladda_ner_fil(self, nyckel: str, lokal_fil: str | Path) -> Path:
        self.nedladdade.append(nyckel)
        return self._inre.ladda_ner_fil(nyckel, lokal_fil)

    def radera_prefix(self, prefix: str) -> int:
        return self._inre.radera_prefix(prefix)

    def lista_prefix(self, prefix: str = "") -> list[str]:
        return self._inre.lista_prefix(prefix)

    def presigned_url(self, nyckel: str, giltig_s: int = 3600) -> str:
        return self._inre.presigned_url(nyckel, giltig_s=giltig_s)


class _FalskFilhamtare:
    def __init__(self, filer: dict[str, bytes]) -> None:
        self.filer = filer
        self.anrop: list[str] = []

    def __call__(self, url: str, mal: Path) -> None:
        self.anrop.append(url)
        mal.parent.mkdir(parents=True, exist_ok=True)
        mal.write_bytes(self.filer[url])


def _skriv_ren_nmd_tif(fil: Path, bbox_3011: tuple[float, float, float, float], kod: int) -> Path:
    e0, n0, e1, n1 = transform_bounds(3011, 3006, *bbox_3011, densify_pts=21)
    marg = 50.0
    e0, n0, e1, n1 = e0 - marg, n0 - marg, e1 + marg, n1 + marg
    cell = 5.0
    bredd = max(4, int(math.ceil((e1 - e0) / cell)))
    hojd = max(4, int(math.ceil((n1 - n0) / cell)))
    data = np.full((hojd, bredd), kod, dtype=np.uint8)
    fil.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        fil,
        "w",
        driver="GTiff",
        height=hojd,
        width=bredd,
        count=1,
        dtype="uint8",
        crs="EPSG:3006",
        transform=from_origin(e0, n0 + hojd * cell, cell, cell),
    ) as ds:
        ds.write(data, 1)
    return fil


def _bygg_syntetiskt_goteborg_filpaket(
    tmp: Path,
    *,
    e0_3011: float,
    n0_3011: float,
    bredd_m: float,
    hojd_m: float,
    z_fn: Any,
    strandlinjer_3011: list[list[tuple[float, float, float]]] | None = None,
    med_gator: bool = False,
    nmd_kod: int | None = None,
    upplosning_hojd_m: float = 2.0,
) -> tuple[Path, dict[str, bytes]]:
    """Bygger temporär `kommun_rot` med modifierad `goteborg.toml` samt ZIP-paket i EPSG:3007/3006."""
    kommun_rot = tmp / "kommun_rot"
    (kommun_rot / "data" / "kommuner").mkdir(parents=True, exist_ok=True)
    toml_txt = (REPO / "data" / "kommuner" / "goteborg.toml").read_text(encoding="utf-8")
    toml_txt = toml_txt.replace("urlar = []", f'urlar = ["{HOJD_URL}"]', 1)
    (kommun_rot / "data" / "kommuner" / "goteborg.toml").write_text(toml_txt, encoding="utf-8")

    # Höjdmodell i EPSG:3007 som täcker hela området med god marginal
    marg = 40.0
    b3007 = transform_bounds(
        3011, 3007, e0_3011 - marg, n0_3011 - marg, e0_3011 + bredd_m + marg, n0_3011 + hojd_m + marg, densify_pts=21
    )
    x0, y0, x1, y1 = b3007
    nx = max(8, int(math.ceil((x1 - x0) / upplosning_hojd_m)))
    ny = max(8, int(math.ceil((y1 - y0) / upplosning_hojd_m)))
    tr_3007_till_3011 = Transformer.from_crs(3007, 3011, always_xy=True)
    xs = x0 + (np.arange(nx, dtype=np.float64) + 0.5) * upplosning_hojd_m
    ys = (y0 + ny * upplosning_hojd_m) - (np.arange(ny, dtype=np.float64) + 0.5) * upplosning_hojd_m
    gx, gy = np.meshgrid(xs, ys)
    e_3011, n_3011 = tr_3007_till_3011.transform(gx, gy)
    z_arr = np.asarray(z_fn(e_3011, n_3011), dtype=np.float32)

    hojd_tif = tmp / "hojd_src.tif"
    with rasterio.open(
        hojd_tif,
        "w",
        driver="GTiff",
        height=ny,
        width=nx,
        count=1,
        dtype="float32",
        crs="EPSG:3007",
        transform=from_origin(x0, y0 + ny * upplosning_hojd_m, upplosning_hojd_m, upplosning_hojd_m),
        nodata=-9999.0,
    ) as ds:
        ds.write(z_arr, 1)
    hojd_zip = tmp / "hojd.zip"
    with zipfile.ZipFile(hojd_zip, "w") as zf:
        zf.write(hojd_tif, "hojd/platta_1.tif")

    # Baskarta i EPSG:3007 (byggnad_l + valfri hydrografi_l + valfri kommunikation)
    tr_3011_till_3007 = Transformer.from_crs(3011, 3007, always_xy=True)

    def _linje_3007(pts3: list[tuple[float, float, float]]) -> LineString:
        ut_pts = []
        for ex, ny_, zz in pts3:
            bx, by = tr_3011_till_3007.transform(ex, ny_)
            ut_pts.append((float(bx), float(by), float(zz)))
        return LineString(ut_pts)

    shp_dir = tmp / "baskarta_shp"
    shp_dir.mkdir(parents=True, exist_ok=True)
    hus_ring = [
        (e0_3011 + 8.0, n0_3011 + 8.0, 20.0),
        (e0_3011 + 18.0, n0_3011 + 8.0, 20.0),
        (e0_3011 + 18.0, n0_3011 + 18.0, 20.0),
        (e0_3011 + 8.0, n0_3011 + 18.0, 20.0),
        (e0_3011 + 8.0, n0_3011 + 8.0, 20.0),
    ]
    gpd.GeoDataFrame(
        {"typ": ["Takkontur"]},
        geometry=[_linje_3007(hus_ring)],
        crs="EPSG:3007",
    ).to_file(shp_dir / "byggnad_l.shp")

    if strandlinjer_3011:
        gpd.GeoDataFrame(
            {"typ": ["Strandlinje"] * len(strandlinjer_3011)},
            geometry=[_linje_3007(ln) for ln in strandlinjer_3011],
            crs="EPSG:3007",
        ).to_file(shp_dir / "hydrografi_l.shp")

    if med_gator:
        gata_linje = [
            (e0_3011 + 5.0, n0_3011 + 30.0, 5.0),
            (e0_3011 + bredd_m - 5.0, n0_3011 + 30.0, 5.0),
        ]
        gpd.GeoDataFrame(
            {"typ": ["Vägkant"]},
            geometry=[_linje_3007(gata_linje)],
            crs="EPSG:3007",
        ).to_file(shp_dir / "kommunikation.shp")

    bask_zip = tmp / "baskarta.zip"
    with zipfile.ZipFile(bask_zip, "w") as zf:
        for f in sorted(shp_dir.iterdir()):
            zf.write(f, f"baskarta/{f.name}")

    filer: dict[str, bytes] = {
        HOJD_URL: hojd_zip.read_bytes(),
        BASK_URL: bask_zip.read_bytes(),
    }
    if nmd_kod is not None:
        nmd_tif = _skriv_ren_nmd_tif(
            tmp / "nmd_auto.tif",
            (e0_3011 - marg, n0_3011 - marg, e0_3011 + bredd_m + marg, n0_3011 + hojd_m + marg),
            nmd_kod,
        )
        nmd_zip = tmp / "nmd_auto.zip"
        with zipfile.ZipFile(nmd_zip, "w") as zf:
            zf.write(nmd_tif, "nmd2018bas.tif")
        filer[NMD_URL] = nmd_zip.read_bytes()

    return kommun_rot, filer


# ---------------------------------------------------------------------------- P1-2: NMD 41 -> BERG=6


def test_p1_2_nmd_kod_41_blir_alltid_berg_aldrig_grus_och_ingen_dubbel_inbranning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-2: NMD-kod 41 mappas alltid till BERG=6 (aldrig GRUS=7); befintligt BERG=6 bevaras; ingen dubbel inbränning i filpaket."""
    # 1. Direkt kontroll av översättningstabellen
    koder = np.array([2, 3, 41, 42, 51, 61, 111, 128], dtype=np.uint8)
    ut = nmd_till_gronyte_markslag(koder)
    assert list(ut) == [GRAS, GRAS, BERG, GRAS, 0, 0, SKOG, SKOG]
    assert GRUS not in ut

    # 2. Direkt kontroll av brann_in_nmd_i_ruta_markslag på ren NMD-kod 41 och bevarat BERG=6
    bas = tmp_path / "k1"
    hus = [rektangel(-209980.0, -209965.0, 6413570.0, 6413590.0, 12.0, "hus1")]
    mapp = bygg_ruta(bas, -210000.0, 6413500.0, 100.0, hus, upplosning_m=2.0)

    nmd41 = _skriv_ren_nmd_tif(tmp_path / "nmd_41.tif", (-210000.0, 6413500.0, -209900.0, 6413600.0), 41)
    andrade = brann_in_nmd_i_ruta_markslag(mapp, nmd41)
    assert andrade > 0
    slag1, _ = las_geotiff(mapp / "markslag.tif")
    slag1_u8 = np.asarray(slag1, dtype=np.uint8)
    assert BERG in np.unique(slag1_u8)
    assert GRUS not in np.unique(slag1_u8)
    assert BYGGNAD in np.unique(slag1_u8)

    # Befintligt BERG=6 får ALDRIG skrivas över ens av NMD gräs=42
    nmd42 = _skriv_ren_nmd_tif(tmp_path / "nmd_42.tif", (-210000.0, 6413500.0, -209900.0, 6413600.0), 42)
    andrade_over_berg = brann_in_nmd_i_ruta_markslag(mapp, nmd42)
    assert andrade_over_berg == 0
    slag2, _ = las_geotiff(mapp / "markslag.tif")
    assert np.array_equal(np.asarray(slag2, dtype=np.uint8), slag1_u8)

    # 3. Filpaket-vägen i kor_stadsbatch: 0 dubbla anrop till brann_in_nmd_i_ruta_markslag och kod 41 -> BERG=6
    e0, n0 = -210000.0, 6413520.0
    kommun_rot, filer = _bygg_syntetiskt_goteborg_filpaket(
        tmp_path / "fp",
        e0_3011=e0,
        n0_3011=n0,
        bredd_m=60.0,
        hojd_m=60.0,
        z_fn=lambda e, n: np.full_like(e, 10.0, dtype=np.float32),
        nmd_kod=41,
    )
    omrade_fil = skriv_omrade_gpkg((e0 + 5.0, n0 + 5.0, e0 + 55.0, n0 + 55.0), tmp_path / "omr41.gpkg")
    anrop_efterhand: list[Path] = []
    orig_brann = stadsbatch_mod.brann_in_nmd_i_ruta_markslag

    def _spion_brann(rm: Path, nf: Path) -> int:
        anrop_efterhand.append(rm)
        return orig_brann(rm, nf)

    monkeypatch.setattr(stadsbatch_mod, "brann_in_nmd_i_ruta_markslag", _spion_brann)

    lagring = LokalLagring(tmp_path / "s3_fp41")
    konfig = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-nmd41",
        version="v1",
        geo_rot=tmp_path / "geo_fp41",
        enhet="cpu",
        rutstorlek_m=60.0,
        upplosning_m=2.0,
        bygg_sankgraf=False,
        bygg_horisont=False,
        omrade_fil=omrade_fil,
        kommun_rot=kommun_rot,
    )
    res = kor_stadsbatch(
        konfig,
        objektlagring=lagring,
        filhamtare=_FalskFilhamtare(filer),
        skriv=lambda _: None,
    )
    assert res.k1_byggda == 1
    assert anrop_efterhand == []  # Ingen dubbel NMD-inbränning i filpaket-vägen!

    dl = tmp_path / "dl_fp41_markslag.tif"
    lagring.ladda_ner_fil(k1_s3_nyckel("goteborg", res.rutor[0].rut_id, "markslag.tif"), dl)
    slag_fp, _ = las_geotiff(dl)
    slag_fp_u8 = np.asarray(slag_fp, dtype=np.uint8)
    assert BERG in np.unique(slag_fp_u8)
    assert GRUS not in np.unique(slag_fp_u8)


# ---------------------------------------------------------------------------- P1-1: Vattenytekontinuitet


def test_p1_1_vattenytekontinuitet_over_rutgranser_utan_strandlinje_i_rB(tmp_path: Path) -> None:
    """P1-1: Öppen vattenruta `rB` utan egen strandlinje som gränsar till strandruta `rA` får 100 % vattenceller och samma RH 2000-nivå."""
    # 3 rutor i rad (öst-väst), 60×60 m, 2 m cell:
    # rA [e0..e0+60]: land (z=5.0) på x < e0+30, älvbotten (z=-4.0) på x >= e0+30; strandlinje vid x=e0+30 (z=0.2 m)
    # rB [e0+60..e0+120]: 100 % öppet vatten (z=-4.0), INGEN egen strandlinje (strandlinjen ligger 30 m västerut i rA!)
    # rC [e0+120..e0+180]: torrt land (z=5.0) med en sluten grop på land (z=-2.0) utan kontakt med älven -> 0 % vatten
    e0, n0 = -210000.0, 6413520.0
    vatten_niva = 0.2

    def _z_alv(e: np.ndarray[Any, Any], n: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
        z = np.full(e.shape, 5.0, dtype=np.float32)
        # Älv från x = e0 + 30 till x = e0 + 120 (hela rB + östra halvan av rA)
        alv = (e >= e0 + 30.0) & (e < e0 + 120.0)
        z[alv] = -4.0
        # Isolerad grop mitt på land i rC (ingen strandlinjekontakt)
        grop = (e >= e0 + 140.0) & (e <= e0 + 160.0) & (n >= n0 + 20.0) & (n <= n0 + 40.0)
        z[grop] = -2.0
        return z

    strand = [[(e0 + 30.0, n0 - 20.0, vatten_niva), (e0 + 30.0, n0 + 80.0, vatten_niva)]]
    kommun_rot, filer = _bygg_syntetiskt_goteborg_filpaket(
        tmp_path / "alv_fp",
        e0_3011=e0,
        n0_3011=n0,
        bredd_m=180.0,
        hojd_m=60.0,
        z_fn=_z_alv,
        strandlinjer_3011=strand,
        upplosning_hojd_m=1.0,
    )
    omrade_fil = skriv_omrade_gpkg((e0 + 5.0, n0 + 5.0, e0 + 175.0, n0 + 55.0), tmp_path / "alv_omr.gpkg")
    lagring = LokalLagring(tmp_path / "s3_alv")
    konfig = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-alv",
        version="v1",
        geo_rot=tmp_path / "geo_alv",
        enhet="cpu",
        rutstorlek_m=60.0,
        upplosning_m=1.0,
        bygg_sankgraf=False,
        bygg_horisont=False,
        omrade_fil=omrade_fil,
        kommun_rot=kommun_rot,
    )
    res = kor_stadsbatch(
        konfig,
        objektlagring=lagring,
        filhamtare=_FalskFilhamtare(filer),
        skriv=lambda _: None,
    )
    assert res.antal_rutor == 3
    rutor_e = sorted(res.rutor, key=lambda p: p.bbox_3011[0])
    id_a, id_b, id_c = rutor_e[0].rut_id, rutor_e[1].rut_id, rutor_e[2].rut_id

    def _las_s3_ruta(rid: str) -> tuple[np.ndarray[Any, Any], np.ndarray[Any, Any]]:
        m_fil = tmp_path / f"{rid}_mark.tif"
        s_fil = tmp_path / f"{rid}_slag.tif"
        lagring.ladda_ner_fil(k1_s3_nyckel("goteborg", rid, "mark.tif"), m_fil)
        lagring.ladda_ner_fil(k1_s3_nyckel("goteborg", rid, "markslag.tif"), s_fil)
        zm, _ = las_geotiff(m_fil)
        sm, _ = las_geotiff(s_fil)
        return np.asarray(zm, dtype=np.float32), np.asarray(sm, dtype=np.uint8)

    z_a, slag_a = _las_s3_ruta(id_a)
    z_b, slag_b = _las_s3_ruta(id_b)
    _, slag_c = _las_s3_ruta(id_c)

    # rA har både land och älv (vattenyta på 0,2 m)
    vatten_a = slag_a == VATTEN
    assert 0 < int(np.count_nonzero(vatten_a)) < slag_a.size
    assert float(np.max(np.abs(z_a[vatten_a] - vatten_niva))) < 1e-4

    # rB saknar egen strandlinje men ska ha 100 % vattenceller och identisk RH 2000-nivå (0 m skarv!)
    assert int(np.count_nonzero(slag_b == VATTEN)) == slag_b.size
    assert float(np.max(np.abs(z_b - vatten_niva))) < 1e-4

    # rC har en isolerad landgrop utan strandlinjekontakt -> 0 vattenceller!
    assert int(np.count_nonzero(slag_c == VATTEN)) == 0

    # Partiell återupptagning: radera bara rB i S3 och kör om — rB får fortfarande 100 % vatten via kluster med rA!
    lagring.radera_prefix(f"geografi/goteborg/{id_b}/")
    res_resume = kor_stadsbatch(
        konfig,
        objektlagring=lagring,
        filhamtare=_FalskFilhamtare(filer),
        skriv=lambda _: None,
    )
    assert res_resume.k1_byggda == 1 and res_resume.k1_hoppade == 2
    z_b2, slag_b2 = _las_s3_ruta(id_b)
    assert int(np.count_nonzero(slag_b2 == VATTEN)) == slag_b2.size
    assert float(np.max(np.abs(z_b2 - vatten_niva))) < 1e-4


# ---------------------------------------------------------------------------- P0-9: Euklidiskt 20-grannars urval


def test_p0_9_euklidiskt_20_grannars_urval_matchar_mappa_och_floden_losare(tmp_path: Path) -> None:
    """P0-9: På 500 m-rutnät vid standardparametrar väljs exakt 20 grannar (ej 24 Chebyshev), identiskt med floden_losare."""
    # 1. Exakt geometri- och paritetskontroll på 5×5-rutnät (500 m rutor)
    bbox_karta: dict[str, tuple[float, float, float, float]] = {}
    scen_rutor: list[ScenarioRuta] = []
    for ix in range(5):
        for iy in range(5):
            rid = f"mm_{ix * 500}_{iy * 500}"
            bb = (ix * 500.0, iy * 500.0, (ix + 1) * 500.0, (iy + 1) * 500.0)
            bbox_karta[rid] = bb
            scen_rutor.append(ScenarioRuta(rid, tmp_path / rid, "h", *bb))

    pav_floden = SvfMark().paverkansradie_m(
        {"hojd_max_m": 60.0, "h_min_grader": 5.0, "cellstorlek_m": 1.0}
    )
    assert pav_floden is not None
    pav_mappa = dagsljus_paverkansradie_med_cell_m(60.0, 5.0, 1.0)
    assert pav_mappa == pytest.approx(pav_floden, abs=1e-12)

    mitt_id = "mm_1000_1000"
    valda = hitta_dagsljus_grannrutor_euklidiskt(mitt_id, bbox_karta[mitt_id], bbox_karta, pav_mappa)
    scenario = RutScenario("s", "n", tuple(scen_rutor))
    forv_scenario = sorted(r.ruta_id for r in scenario.grannar(scenario.ruta(mitt_id), pav_floden))

    assert len(valda) == 20
    assert valda == forv_scenario
    for horn in ("mm_0_0", "mm_0_2000", "mm_2000_0", "mm_2000_2000"):
        assert horn not in valda  # 4 yttre diagonalhörn på hypot(500,500) = 707,1 m exkluderas!

    # 2. Verifiera i skarp 5×5-körning av stadsbatch Fas 2 (skalad 100 m ruta -> 100 < 134,2 < 141,4 m -> exakt 20 grannar!)
    omrade_fil = skriv_omrade_gpkg((10.0, 10.0, 490.0, 490.0), tmp_path / "grid5x5.gpkg")

    def _bygg_snabb_k1(ruta: Ruta, ut_rot: Path) -> Path:
        return bygg_ruta(ut_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, [], upplosning_m=ruta.upplosning_m)

    lagring = LokalLagring(tmp_path / "s3_5x5")
    konfig = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-eukl",
        version="v1",
        geo_rot=tmp_path / "geo_5x5",
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=10.0,
        azimutriktningar=8,
        hojd_max_m=10.5,
        h_min_grader=5.0,
        dagsljus_cell_m=10.0,
        bygg_sankgraf=False,
        bygg_horisont=True,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res = kor_stadsbatch(konfig, objektlagring=lagring, k1_rutbyggare=_bygg_snabb_k1, skriv=lambda _: None)
    assert res.antal_rutor == 25
    assert res.horisont_byggda == 25

    man_dl = tmp_path / "mitt_hor_manifest.json"
    lagring.ladda_ner_fil(horisont_s3_nyckel("goteborg", "mm_200_200", HORISONT_MANIFEST_FIL), man_dl)
    hor_man = json.loads(man_dl.read_text(encoding="utf-8"))
    grann_nycklar = set(hor_man["k1_grannar_sha256"])
    assert len(grann_nycklar) == 21  # egen ruta + exakt 20 Euklidiska grannar!
    for horn in ("mm_0_0", "mm_0_400", "mm_400_0", "mm_400_400"):
        assert horn not in grann_nycklar


# ---------------------------------------------------------------------------- P1-3: Fas 2 LRU-rutcache


def test_p1_3_fas2_lru_rutcache_minimerar_s3_get_anrop_och_begransar_storlek(tmp_path: Path) -> None:
    """P1-3: Varje K1-ruta laddas ned från S3 högst 1 gång i Fas 2 (i stället för 9 gånger på 3×3-nät) och begränsad LRU fungerar."""
    omrade_fil = skriv_omrade_gpkg((10.0, 10.0, 290.0, 290.0), tmp_path / "grid3x3.gpkg")

    def _bygg_k1(ruta: Ruta, ut_rot: Path) -> Path:
        return bygg_ruta(ut_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, [], upplosning_m=ruta.upplosning_m)

    inre = LokalLagring(tmp_path / "s3_lru")
    spion = _RaknandeLagring(inre)
    konfig = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-lru",
        version="v1",
        geo_rot=tmp_path / "geo_lru",
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=20.0,
        azimutriktningar=8,
        hojd_max_m=20.0,
        h_min_grader=5.0,
        dagsljus_cell_m=20.0,
        bygg_sankgraf=False,
        bygg_horisont=True,
        max_cache_rutor=64,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res = kor_stadsbatch(konfig, objektlagring=spion, k1_rutbyggare=_bygg_k1, skriv=lambda _: None)
    assert res.antal_rutor == 9 and res.horisont_byggda == 9

    # Räkna S3-GET för terrang.tif under hela körningen: exakt 1 per ruta (9 st, ej 81!)
    terrang_gets = [k for k in spion.nedladdade if k.endswith("/k1/terrang.tif")]
    assert len(terrang_gets) == 9
    assert len(set(terrang_gets)) == 9

    # Verifiera även liten begränsad cache (max_cache_rutor=2 < 8 grannar) utan krasch!
    spion2 = _RaknandeLagring(inre)
    konfig_liten = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-lru",
        version="v2",
        geo_rot=tmp_path / "geo_lru2",
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=20.0,
        azimutriktningar=8,
        hojd_max_m=20.0,
        h_min_grader=5.0,
        dagsljus_cell_m=20.0,
        bygg_sankgraf=False,
        bygg_horisont=True,
        tvinga_omrakning=True,
        max_cache_rutor=2,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res2 = kor_stadsbatch(konfig_liten, objektlagring=spion2, k1_rutbyggare=_bygg_k1, skriv=lambda _: None)
    assert res2.horisont_byggda == 9


# ---------------------------------------------------------------------------- P0-6: InstangtOmradeFel per ruta


def test_p0_6_instangt_omrade_fel_fongas_per_ruta_utan_batchkrasch(tmp_path: Path) -> None:
    """P0-6: En NaN-instängd kustficka som kastar `InstangtOmradeFel` i `bygg_graf` registreras per ruta utan att krascha batchen."""
    omrade_fil = skriv_omrade_gpkg((10.0, 10.0, 190.0, 90.0), tmp_path / "kust2.gpkg")

    def _bygg_kust(ruta: Ruta, ut_rot: Path) -> Path:
        mapp = bygg_ruta(ut_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, [], upplosning_m=ruta.upplosning_m)
        if ruta.e_min_m == 100.0:
            # Skapa en giltig 2×2-ö helt omgiven av NaN -> triggar äkta InstangtOmradeFel i bygg_sankgraf!
            zm, geo = las_geotiff(mapp / "mark.tif")
            arr = np.asarray(zm, dtype=np.float32).copy()
            arr[2:8, 2:8] = np.nan
            arr[4:6, 4:6] = 10.0
            skriv_geotiff(mapp / "mark.tif", arr, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=ruta.upplosning_m)
            skriv_geotiff(mapp / "terrang.tif", arr, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=ruta.upplosning_m)
        return mapp

    lagring = LokalLagring(tmp_path / "s3_instangt")
    konfig = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-kust",
        version="v1",
        geo_rot=tmp_path / "geo_kust",
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=10.0,
        bygg_sankgraf=True,
        bygg_horisont=False,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res = kor_stadsbatch(konfig, objektlagring=lagring, k1_rutbyggare=_bygg_kust, skriv=lambda _: None)
    assert res.antal_rutor == 2
    assert res.sankgraf_byggda == 1
    assert res.sankgraf_felade == 1
    assert dict(res.sankgraf_fel)["mm_100_0"].startswith("InstangtOmradeFel")

    # Kontrollera rutindex.json-roundtrip via las_rutindex
    assert res.rutindex_fil is not None
    idx = las_rutindex(res.rutindex_fil, forvantad_sha256=res.rutindex_sha256)
    assert idx.rutor["mm_0_0"].sankgraf_k2_sha256 is not None
    assert idx.rutor["mm_0_0"].sankgraf_k2_fel is None
    assert idx.rutor["mm_100_0"].sankgraf_k2_sha256 is None
    assert idx.rutor["mm_100_0"].sankgraf_k2_fel is not None
    assert "InstangtOmradeFel" in idx.rutor["mm_100_0"].sankgraf_k2_fel

    # Kontrollera komplett sankgraf_k2_manifest.json på den lyckade rutan (P0-5)
    sg_dl = tmp_path / "sg_ok_manifest.json"
    lagring.ladda_ner_fil(sankgraf_k2_s3_nyckel("goteborg", "mm_0_0", SANKGRAF_K2_MANIFEST_FIL), sg_dl)
    sg_man = json.loads(sg_dl.read_text(encoding="utf-8"))
    assert isinstance(sg_man["antal_noder"], int) and sg_man["antal_noder"] >= 0
    assert isinstance(sg_man["antal_lovnoder"], int) and sg_man["antal_lovnoder"] >= 0
    assert isinstance(sg_man["max_sankvolym_m3"], float) and sg_man["max_sankvolym_m3"] >= 0.0

    manifest, _ = las_manifest(tmp_path / "geo_kust", "goteborg-kust@v1", verifiera=True)
    assert manifest["forberakningar"]["sankgraf"]["antal_felade"] == 1
    assert "mm_100_0" in manifest["forberakningar"]["sankgraf"]["felade_rutor"]


# ---------------------------------------------------------------------------- P0-8: Per-ruta kvalitetsgrind


def test_p0_8_per_ruta_kvalitetsgrind_i_rutindex_och_stadsbatch(tmp_path: Path) -> None:
    """P0-8: 1 kantruta med >= 50 % NaN underkänner INTE hela staden; RutPost.godkand_for_projekt styr per ruta."""
    p_ok0 = RutPost("mm_0_0", (0.0, 0.0, 500.0, 500.0), "a" * 64, har_nan_i_karna=False, nan_andel_karna=0.0)
    p_ok10 = RutPost("mm_500_0", (500.0, 0.0, 1000.0, 500.0), "a" * 64, har_nan_i_karna=True, nan_andel_karna=0.10)
    p_bad50 = RutPost("mm_1000_0", (1000.0, 0.0, 1500.0, 500.0), "a" * 64, har_nan_i_karna=True, nan_andel_karna=0.50)
    assert p_ok0.godkand_for_projekt is True
    assert p_ok10.godkand_for_projekt is True
    assert p_bad50.godkand_for_projekt is False

    omrade_fil = skriv_omrade_gpkg((10.0, 10.0, 290.0, 90.0), tmp_path / "grind3.gpkg")

    def _bygg_3_nivaer(ruta: Ruta, ut_rot: Path) -> Path:
        mapp = bygg_ruta(ut_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, [], upplosning_m=ruta.upplosning_m)
        zt, geo = las_geotiff(mapp / "terrang.tif")
        arr = np.asarray(zt, dtype=np.float32).copy()
        if ruta.e_min_m == 100.0:
            arr[:1, :] = np.nan  # 10 % NaN -> godkänd med rött raster
        elif ruta.e_min_m == 200.0:
            arr[:6, :] = np.nan  # 60 % NaN -> underkänd kantruta
        skriv_geotiff(mapp / "terrang.tif", arr, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=ruta.upplosning_m)
        skriv_geotiff(mapp / "mark.tif", arr, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=ruta.upplosning_m)
        return mapp

    lagring = LokalLagring(tmp_path / "s3_grind")
    konfig = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-grind",
        version="v1",
        geo_rot=tmp_path / "geo_grind",
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=10.0,
        bygg_sankgraf=False,
        bygg_horisont=False,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    res = kor_stadsbatch(konfig, objektlagring=lagring, k1_rutbyggare=_bygg_3_nivaer, skriv=lambda _: None)
    assert res.antal_rutor == 3
    manifest, _ = las_manifest(tmp_path / "geo_grind", "goteborg-grind@v1", verifiera=True)
    kg = manifest["kvalitetsgrind"]
    assert kg["godkand"] is True
    assert manifest["flaggor"]["kvalitetsgrind_godkand"] is True
    assert kg["antal_godkanda_rutor"] == 2
    assert kg["antal_underkanda_rutor"] == 1
    assert kg["underkanda_rutor"] == ["mm_200_0"]

    assert res.rutindex_fil is not None
    idx = las_rutindex(res.rutindex_fil, forvantad_sha256=res.rutindex_sha256)
    assert idx.rutor["mm_0_0"].godkand_for_projekt is True
    assert idx.rutor["mm_100_0"].godkand_for_projekt is True
    assert idx.rutor["mm_200_0"].godkand_for_projekt is False

    # Om ALLA rutor har >= 50 % NaN blir kvalitetsgrind.godkand False
    def _bygg_alla_underkanda(ruta: Ruta, ut_rot: Path) -> Path:
        mapp = bygg_ruta(ut_rot, ruta.e_min_m, ruta.n_min_m, ruta.storlek_m, [], upplosning_m=ruta.upplosning_m)
        zt, geo = las_geotiff(mapp / "terrang.tif")
        arr = np.asarray(zt, dtype=np.float32).copy()
        arr[:7, :] = np.nan  # 70 % NaN
        skriv_geotiff(mapp / "terrang.tif", arr, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=ruta.upplosning_m)
        return mapp

    konfig_bad = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-grind-bad",
        version="v1",
        geo_rot=tmp_path / "geo_grind_bad",
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=10.0,
        bygg_sankgraf=False,
        bygg_horisont=False,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )
    kor_stadsbatch(
        konfig_bad,
        objektlagring=LokalLagring(tmp_path / "s3_grind_bad"),
        k1_rutbyggare=_bygg_alla_underkanda,
        skriv=lambda _: None,
    )
    m_bad, _ = las_manifest(tmp_path / "geo_grind_bad", "goteborg-grind-bad@v1", verifiera=True)
    assert m_bad["kvalitetsgrind"]["godkand"] is False
    assert m_bad["flaggor"]["kvalitetsgrind_godkand"] is False
    assert m_bad["kvalitetsgrind"]["antal_godkanda_rutor"] == 0
    assert m_bad["kvalitetsgrind"]["antal_underkanda_rutor"] == 3


# ---------------------------------------------------------------------------- P0-1 + 1.6 + P0-5 + P2-1


def test_p0_1_extra_lager_s3_upload_oppenhet_tillrinning_och_aterupptagning_1_6(tmp_path: Path) -> None:
    """P0-1 + 1.6: Laddar upp oppenhet.toml & extra _lager/<sha>/ + lager_filer.json, skriver tillrinning och bevarar auto-NMD + gator.gpkg vid 100 % återupptagen Fas 1."""
    e0, n0 = -210000.0, 6413520.0
    kommun_rot, filer = _bygg_syntetiskt_goteborg_filpaket(
        tmp_path / "fp_p01",
        e0_3011=e0,
        n0_3011=n0,
        bredd_m=60.0,
        hojd_m=60.0,
        z_fn=lambda e, n: np.full_like(e, 12.0, dtype=np.float32),
        med_gator=True,
        nmd_kod=42,
    )
    omrade_fil = skriv_omrade_gpkg((e0 + 5.0, n0 + 5.0, e0 + 55.0, n0 + 55.0), tmp_path / "omr_p01.gpkg")
    lagring = LokalLagring(tmp_path / "s3_p01")
    fh = _FalskFilhamtare(filer)

    konfig1 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-p01",
        version="v1",
        geo_rot=tmp_path / "geo_p01_run1",
        enhet="cpu",
        rutstorlek_m=60.0,
        upplosning_m=2.0,
        azimutriktningar=8,
        hojd_max_m=10.0,
        h_min_grader=10.0,
        dagsljus_cell_m=2.0,
        trafik_fran_baskarta=True,
        omrade_fil=omrade_fil,
        kommun_rot=kommun_rot,
    )
    res1 = kor_stadsbatch(konfig1, objektlagring=lagring, filhamtare=fh, skriv=lambda _: None)
    assert res1.k1_byggda == 1 and res1.sankgraf_byggda == 1 and res1.horisont_byggda == 1

    man1, _ = las_manifest(tmp_path / "geo_p01_run1", "goteborg-p01@v1", verifiera=True)
    # P0-1: tillrinning i manifestet
    tillr = man1["forberakningar"]["tillrinning"]
    assert isinstance(tillr, dict)
    assert tillr["nar_kanten"] is False
    assert tillr["yta_m2"] > 0.0

    # P0-1: oppenhet.toml uppladdad till S3
    assert lagring.finns("geografi/goteborg/manifest/goteborg-p01/v1/oppenhet.toml")

    # P0-1: extra lager (nmd, gator, trafik) uppladdade med exakt floden-s3-lager/v1 lager_filer.json
    for lager_namn in ("nmd", "gator", "trafik"):
        assert lager_namn in man1["lager"], f"Saknar extra lager {lager_namn}"
        sha = man1["lager"][lager_namn]["sha256"]
        lf_nyckel = f"geografi/goteborg/lager/{sha}/{LAGER_FILER_FIL}"
        assert lagring.finns(lf_nyckel)
        lf_lokal = tmp_path / f"lf_{lager_namn}.json"
        lagring.ladda_ner_fil(lf_nyckel, lf_lokal)
        lf_data = json.loads(lf_lokal.read_text(encoding="utf-8"))
        assert lf_data["kontrakt"] == KONTRAKT_S3_LAGER
        assert lf_data["sha256"] == sha
        assert lf_data["lager_namn"] == lager_namn
        assert isinstance(lf_data["filer"], list) and lf_data["filer"]

        # Återskapa lokalt ur S3 och verifiera varje fil-SHA256 + hel lagrets trad_hash
        rekonstruerad = tmp_path / f"rekon_{lager_namn}"
        for fpost in lf_data["filer"]:
            assert set(fpost.keys()) == {"rel_sokvag", "sha256", "storlek_bytes"}
            mal_fil = rekonstruerad / fpost["rel_sokvag"]
            lagring.ladda_ner_fil(f"geografi/goteborg/lager/{sha}/{fpost['rel_sokvag']}", mal_fil)
            assert sha256_fil(mal_fil).lower() == fpost["sha256"]
            assert int(mal_fil.stat().st_size) == fpost["storlek_bytes"]
        assert trad_hash(trad_filer(rekonstruerad)) == sha

    # P2-1: horisont.json i S3 har form_dimensioner = [K, H, W]
    hor_j = tmp_path / "p01_horisont.json"
    lagring.ladda_ner_fil(horisont_s3_nyckel("goteborg", res1.rutor[0].rut_id, "horisont.json"), hor_j)
    hj = json.loads(hor_j.read_text(encoding="utf-8"))
    assert hj["form"] == ["riktning", "rad", "kolumn"]
    assert hj["form_dimensioner"] == [8, 30, 30]

    # 1.6 Återupptagningsbugg: kör om mot ny ren geo_rot där Fas 1 är 100 % återupptagen (k1_byggda == 0)!
    konfig2 = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-p01",
        version="v2",
        geo_rot=tmp_path / "geo_p01_run2",
        enhet="cpu",
        rutstorlek_m=60.0,
        upplosning_m=2.0,
        azimutriktningar=8,
        hojd_max_m=10.0,
        h_min_grader=10.0,
        dagsljus_cell_m=2.0,
        trafik_fran_baskarta=True,
        omrade_fil=omrade_fil,
        kommun_rot=kommun_rot,
    )
    res2 = kor_stadsbatch(konfig2, objektlagring=lagring, filhamtare=fh, skriv=lambda _: None)
    assert res2.k1_byggda == 0 and res2.k1_hoppade == 1
    assert res2.sankgraf_byggda == 0 and res2.sankgraf_hoppade == 1
    assert res2.horisont_byggda == 0 and res2.horisont_hoppade == 1

    man2, _ = las_manifest(tmp_path / "geo_p01_run2", "goteborg-p01@v2", verifiera=True)
    # Trots 100 % återupptagen Fas 1 måste nmd, gator och trafik finnas kvar (och laddas upp till S3)!
    assert "nmd" in man2["lager"]
    assert "gator" in man2["lager"]
    assert "trafik" in man2["lager"]
    assert man2["lager"]["nmd"]["sha256"] == man1["lager"]["nmd"]["sha256"]
    assert man2["lager"]["trafik"]["sha256"] == man1["lager"]["trafik"]["sha256"]
    gator2_sha = man2["lager"]["gator"]["sha256"]
    assert (tmp_path / "geo_p01_run2" / "_lager" / gator2_sha / "gator.gpkg").is_file()
    assert lagring.finns(f"geografi/goteborg/lager/{gator2_sha}/{LAGER_FILER_FIL}")
    assert lagring.finns(f"geografi/goteborg/lager/{gator2_sha}/gator.gpkg")


# ---------------------------------------------------------------------------- colab_forberakna + A18


def test_colab_forberakna_default_upplosning_none_och_a18_mappa_radantal() -> None:
    """`colab_forberakna.py` skriver inte över kommunens TOML `upplosning_m`; `mappa.py` är < 1 900 rader med fulla re-exports."""
    skript = REPO / "scripts" / "colab_forberakna.py"
    spec = importlib.util.spec_from_file_location("colab_forberakna_sg2", skript)
    assert spec is not None and spec.loader is not None
    colab_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(colab_mod)

    parser = colab_mod.bygg_parser()
    assert parser.get_default("upplosning_m") is None

    args_sb = parser.parse_args(["--stadsgeografi", "--kommun", "goteborg"])
    assert args_sb.upplosning_m is None
    sb_konfig = colab_mod.skapa_stadsbatch_konfig(args_sb)
    assert sb_konfig.upplosning_m is None

    args_sb_exp = parser.parse_args(["--stadsgeografi", "--kommun", "goteborg", "--upplosning-m", "2.5"])
    assert colab_mod.skapa_stadsbatch_konfig(args_sb_exp).upplosning_m == 2.5

    args_legacy = parser.parse_args(["--omrade", "a.geojson", "--utdata", "out"])
    assert args_legacy.upplosning_m == 1.0

    # A18: mappa.py < 1 900 rader (< 2 000) och 0 brutna re-exports
    mappa_fil = REPO / "src" / "geografi" / "mappa.py"
    rader = len(mappa_fil.read_text(encoding="utf-8").splitlines())
    assert rader < 1900, f"src/geografi/mappa.py har {rader} rader (krav < 1900 / < 2000)"

    assert mappa_mod.berakna_horisont_for_ruta is berakna_horisont_for_ruta
    assert mappa_mod.brann_in_nmd_i_ruta_markslag is brann_in_nmd_i_ruta_markslag
    assert mappa_mod.nmd_till_gronyte_markslag is nmd_till_gronyte_markslag
    assert mappa_mod.hitta_dagsljus_grannrutor_euklidiskt is hitta_dagsljus_grannrutor_euklidiskt
