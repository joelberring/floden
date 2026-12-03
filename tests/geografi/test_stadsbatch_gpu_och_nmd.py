# ruff: noqa: E501
"""Tester för återupptagbar 2-fas `stadsbatch.py`, GPU-horisont, NMD-inbränning och `goteborg.toml` `centrum-5km`."""

from __future__ import annotations

import importlib.util
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds

from dagsljus.exempelkvarter import bygg_ruta, rektangel
from dagsljus.horisont import las_horisont_profil
from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import LokalLagring
from geografi.mappa import berakna_horisont_for_ruta, brann_in_nmd_i_ruta_markslag
from geografi.modell import las_manifest, trad_hash
from geografi.s3_sync import (
    HORISONT_MANIFEST_FIL,
    K1_MANIFEST_FIL,
    SANKGRAF_K2_MANIFEST_FIL,
    horisont_s3_nyckel,
    k1_s3_nyckel,
    sankgraf_k2_s3_nyckel,
)
from geografi.stadsbatch import (
    KONTRAKT_RUTINDEX,
    RUTINDEX_FIL,
    StadsbatchK38Nekad,
    StadsbatchKonfig,
    kor_stadsbatch,
)
from kommuner.konfig import las_kommun
from markmodell.hinder_oppningar import BERG, BYGGNAD, GRAS, GRUS, HARDGJORT, SKOG, VATTEN
from markmodell.rutnat import Ruta
from testsvit.k1_io import las_geotiff, skriv_geotiff

REPO = Path(__file__).resolve().parents[2]


def _skriv_syntetisk_nmd_geotiff(
    fil: Path,
    bbox_3011: tuple[float, float, float, float],
) -> Path:
    """Skriver en NMD-liknande EPSG:3006 GeoTIFF i 4 kvadranter (gräs=42, skog=111, berg=41, hårdgjort=51)."""
    e0, n0, e1, n1 = transform_bounds(3011, 3006, *bbox_3011, densify_pts=21)
    marg = 50.0
    e0, n0, e1, n1 = e0 - marg, n0 - marg, e1 + marg, n1 + marg
    cell = 5.0
    bredd = max(4, int(np.ceil((e1 - e0) / cell)))
    hojd = max(4, int(np.ceil((n1 - n0) / cell)))
    data = np.full((hojd, bredd), 51, dtype=np.uint8)
    mh = hojd // 2
    mb = bredd // 2
    data[:mh, :mb] = 42   # öppen mark med vegetation -> GRAS (4)
    data[:mh, mb:] = 111  # skog -> SKOG (5)
    data[mh:, :mb] = 41   # öppen mark utan vegetation / hällmark -> BERG (6), aldrig GRUS (7)
    data[mh:, mb:] = 51   # exploaterad -> lämnar HARDGJORT (1)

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


def test_nmd_inbranning_bevarar_byggnad_och_vatten_och_uppdaterar_run_json(tmp_path: Path) -> None:
    """NMD-inbränning skriver 4 (gräs), 5 (skog), 6 (berg) utan att röra byggnad (9), vatten (8) eller berg (6)."""
    bas = tmp_path / "k1"
    hus = [rektangel(-209980.0, -209965.0, 6413570.0, 6413590.0, 12.0, "hus1")]
    mapp = bygg_ruta(bas, -210000.0, 6413500.0, 100.0, hus, upplosning_m=2.0)

    # Märk en tydlig vattenyta (8) i nordvästra kvadranten (där NMD är gräs=42) och kontrollera byggnad (9)
    slag_fore, geo = las_geotiff(mapp / "markslag.tif")
    slag_u8 = np.asarray(slag_fore, dtype=np.uint8).copy()
    slag_u8[2:6, 2:6] = VATTEN
    bygg_mask = slag_u8 == BYGGNAD
    assert int(np.count_nonzero(bygg_mask)) > 0
    skriv_geotiff(mapp / "markslag.tif", slag_u8, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=2.0)

    # Skriv ett run.json som ska uppdateras automatiskt med ny SHA-256
    gammal_sha = sha256_fil(mapp / "markslag.tif")
    (mapp / "run.json").write_text(
        json.dumps({"utdata": [{"fil": "markslag.tif", "sha256": gammal_sha}]}),
        encoding="utf-8",
    )

    nmd_fil = _skriv_syntetisk_nmd_geotiff(
        tmp_path / "nmd.tif", (-210000.0, 6413500.0, -209900.0, 6413600.0)
    )
    andrade = brann_in_nmd_i_ruta_markslag(mapp, nmd_fil)
    assert andrade > 0

    slag_efter, _ = las_geotiff(mapp / "markslag.tif")
    efter_u8 = np.asarray(slag_efter, dtype=np.uint8)
    # Byggnader (9) och vatten (8) är helt orörda
    assert np.all(efter_u8[bygg_mask] == BYGGNAD)
    assert np.all(efter_u8[2:6, 2:6] == VATTEN)
    # Alla tre natur-/öppenmarksklasser (4, 5, 6) samt orörd hårdgjord (1) finns i rutan; kod 41 blir aldrig GRUS (7)
    klasser = set(int(x) for x in np.unique(efter_u8))
    assert {HARDGJORT, GRAS, SKOG, BERG, VATTEN, BYGGNAD}.issubset(klasser)
    assert GRUS not in klasser

    run_efter = json.loads((mapp / "run.json").read_text(encoding="utf-8"))
    assert run_efter["utdata"][0]["sha256"] == sha256_fil(mapp / "markslag.tif")
    assert run_efter["utdata"][0]["sha256"] != gammal_sha


class _MockGpuXp:
    """Falsk CuPy-liknande backend som räknar VRAM-uppladdningar och utför beräkningen via NumPy."""

    __name__ = "cupy"

    def __init__(self) -> None:
        self.uppladdningar = 0

    def asarray(self, arr: Any, dtype: Any = None) -> np.ndarray[Any, Any]:
        # Räkna enbart riktiga 2D-höjdfältsuppladdningar från host
        a = np.asarray(arr)
        if a.ndim == 2 and a.size >= 100:
            self.uppladdningar += 1
        return np.asarray(arr, dtype=dtype) if dtype is not None else a

    def asnumpy(self, arr: Any) -> np.ndarray[Any, Any]:
        return np.asarray(arr)

    def __getattr__(self, namn: str) -> Any:
        return getattr(np, namn)


def test_gpu_horisont_engangsuppladdning_och_cpu_paritet_med_partiell_nan(tmp_path: Path) -> None:
    """GPU-horisont laddar upp z_m en gång i VRAM för alla K riktningar och matchar CPU även med partiell NaN."""

    @dataclass(frozen=True)
    class _Ref:
        ruta_id: str
        mapp: Path

    bas = tmp_path / "bas"
    hus_a = [rektangel(150015.0, 150030.0, 6576015.0, 6576035.0, 14.0, "hus_a")]
    hus_b = [rektangel(150070.0, 150085.0, 6576020.0, 6576040.0, 18.0, "hus_b")]
    m_a = bygg_ruta(bas, 150000.0, 6576000.0, 60.0, hus_a)
    m_b = bygg_ruta(bas, 150060.0, 6576000.0, 60.0, hus_b)

    # Lägg in partiella NaN i både egen ruta och granne för att bevisa att GPU-vägen inte kraschar
    za, geo_a = las_geotiff(m_a / "terrang.tif")
    za[0:2, 0:2] = np.nan
    skriv_geotiff(m_a / "terrang.tif", za, x_min=geo_a.x_min, y_max=geo_a.y_max, pixelstorlek=1.0)
    zb, geo_b = las_geotiff(m_b / "terrang.tif")
    zb[58:60, 58:60] = np.nan
    skriv_geotiff(m_b / "terrang.tif", zb, x_min=geo_b.x_min, y_max=geo_b.y_max, pixelstorlek=1.0)

    ref_a = _Ref("mm_150000_6576000", m_a)
    ref_b = _Ref("mm_150060_6576000", m_b)

    ut_cpu = tmp_path / "hor_cpu"
    berakna_horisont_for_ruta(
        ref_a,
        [ref_b],
        ut_cpu,
        azimutriktningar=16,
        hojd_max_m=20.0,
        h_min_grader=10.0,
        enhet="cpu",
    )

    mock_xp = _MockGpuXp()
    ut_gpu = tmp_path / "hor_gpu"
    berakna_horisont_for_ruta(
        ref_a,
        [ref_b],
        ut_gpu,
        azimutriktningar=16,
        hojd_max_m=20.0,
        h_min_grader=10.0,
        enhet="cuda",
        xp=mock_xp,
        enhet_namn="cuda",
    )

    # Konstant antal 2D-uppladdningar till VRAM (z_m + ev. terrang_z_m <= 2) för samtliga K=16 riktningar
    assert mock_xp.uppladdningar <= 2

    h_cpu, _ = las_horisont_profil(ut_cpu / "horisont.npz")
    h_gpu, _ = las_horisont_profil(ut_gpu / "horisont.npz")
    assert h_cpu.shape == h_gpu.shape == (16, 60, 60)
    assert np.all(np.isfinite(h_gpu))
    assert float(np.max(np.abs(h_cpu - h_gpu))) < 1e-4

    hj = json.loads((ut_gpu / "horisont.json").read_text(encoding="utf-8"))
    assert hj["berakningsplats"].startswith("cuda_")
    assert hj["form"] == ["riktning", "rad", "kolumn"]
    assert hj["form_dimensioner"] == [16, 60, 60]
    assert hj["egen_nan_celler"] == 4
    assert hj["buffert_nan_celler"] == 4
    assert set(hj["k1_rutor_sha256"]) == {"mm_150000_6576000", "mm_150060_6576000"}


def test_stadsbatch_aterupptagbar_tvafas_exakt_rutindex_och_nmd(tmp_path: Path) -> None:
    """Bevisar återupptagbar 2-fas stadsbatch mot LokalLagring, exakt floden-rutindex/v1 och NMD-inbränning."""
    from kommuner.skapa import skriv_omrade_gpkg

    # 2 × 1 rutor (100×100 m med upplösning 5 m -> snabbt men riktigt 2-rutorstest med grannhorisont)
    omrade_fil = skriv_omrade_gpkg(
        (-209990.0, 6413510.0, -209810.0, 6413590.0), tmp_path / "omrade.gpkg"
    )
    nmd_fil = _skriv_syntetisk_nmd_geotiff(
        tmp_path / "nmd.tif", (-210000.0, 6413500.0, -209800.0, 6413600.0)
    )

    byggda_anrop: list[str] = []

    def _bygg_k1_ruta(ruta: Ruta, ut_rot: Path) -> Path:
        byggda_anrop.append(ruta.namn)
        hus = [
            rektangel(
                ruta.e_min_m + 20.0,
                ruta.e_min_m + 40.0,
                ruta.n_min_m + 20.0,
                ruta.n_min_m + 40.0,
                12.0,
                f"hus_{ruta.namn}",
            )
        ]
        mapp = bygg_ruta(
            ut_rot,
            ruta.e_min_m,
            ruta.n_min_m,
            ruta.storlek_m,
            hus,
            upplosning_m=ruta.upplosning_m,
        )
        # Lägg in 2 vatten-celler (8) och 2 NaN-celler i första rutan
        slag, geo = las_geotiff(mapp / "markslag.tif")
        slag_u8 = np.asarray(slag, dtype=np.uint8).copy()
        slag_u8[0:2, 0:2] = VATTEN
        skriv_geotiff(
            mapp / "markslag.tif", slag_u8, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=ruta.upplosning_m
        )
        if ruta.e_min_m == -210000.0:
            zt, _ = las_geotiff(mapp / "terrang.tif")
            zt[-2:, -1] = np.nan
            skriv_geotiff(
                mapp / "terrang.tif", zt, x_min=geo.x_min, y_max=geo.y_max, pixelstorlek=ruta.upplosning_m
            )
        return mapp

    lagring = LokalLagring(tmp_path / "s3")
    geo_rot = tmp_path / "geo"
    konfig = StadsbatchKonfig(
        kommun_id="goteborg",
        geografi_id="goteborg-centrum",
        version="v1",
        geo_rot=geo_rot,
        enhet="cpu",
        rutstorlek_m=100.0,
        upplosning_m=5.0,
        azimutriktningar=16,
        hojd_max_m=15.0,
        h_min_grader=10.0,
        dagsljus_cell_m=5.0,
        nmd_fil=nmd_fil,
        omrade_fil=omrade_fil,
        kommun_rot=REPO,
    )

    # Körning 1: bygger allt (2 rutor × K1 + sankgraf_k2 + horisont)
    res1 = kor_stadsbatch(konfig, objektlagring=lagring, k1_rutbyggare=_bygg_k1_ruta, skriv=lambda _: None)
    assert res1.antal_rutor == 2
    assert res1.k1_byggda == 2 and res1.k1_hoppade == 0
    assert res1.sankgraf_byggda == 2 and res1.sankgraf_hoppade == 0
    assert res1.horisont_byggda == 2 and res1.horisont_hoppade == 0
    assert len(byggda_anrop) == 2

    # Kontrollera EXAKT floden-rutindex/v1-schema
    assert res1.rutindex_fil is not None and res1.rutindex_fil.is_file()
    rutindex = json.loads(res1.rutindex_fil.read_text(encoding="utf-8"))
    assert list(rutindex.keys()) == sorted(
        ["kontrakt", "kommun", "epsg", "rutstorlek_m", "s3_prefix", "rutor"]
    )
    assert rutindex["kontrakt"] == KONTRAKT_RUTINDEX
    assert rutindex["kommun"] == "goteborg"
    assert rutindex["epsg"] == 3011
    assert rutindex["rutstorlek_m"] == 100.0
    assert rutindex["s3_prefix"] == "geografi/goteborg/"
    assert set(rutindex["rutor"]) == {"mm_-210000_6413500", "mm_-209900_6413500"}

    for rid, post in rutindex["rutor"].items():
        assert set(post.keys()) == {
            "bbox_3011",
            "k1_sha256",
            "sankgraf_k2_sha256",
            "horisont_sha256",
            "har_nan_i_karna",
            "nan_andel_karna",
        }
        assert len(post["bbox_3011"]) == 4
        assert len(post["k1_sha256"]) == 64
        assert len(post["sankgraf_k2_sha256"]) == 64
        assert len(post["horisont_sha256"]) == 64

        # Verifiera att varje SHA-256 i rutindex matchar trad_hash av S3-manifestets filer
        for man_nyckel, forv_sha in (
            (k1_s3_nyckel("goteborg", rid, K1_MANIFEST_FIL), post["k1_sha256"]),
            (sankgraf_k2_s3_nyckel("goteborg", rid, SANKGRAF_K2_MANIFEST_FIL), post["sankgraf_k2_sha256"]),
            (horisont_s3_nyckel("goteborg", rid, HORISONT_MANIFEST_FIL), post["horisont_sha256"]),
        ):
            dl = tmp_path / f"chk_{rid}_{Path(man_nyckel).name}"
            lagring.ladda_ner_fil(man_nyckel, dl)
            mdata = json.loads(dl.read_text(encoding="utf-8"))
            ber = trad_hash(sorted((f["fil"], f["sha256"]) for f in mdata["filer"]))
            assert ber == forv_sha
            if man_nyckel.endswith(SANKGRAF_K2_MANIFEST_FIL):
                assert isinstance(mdata["antal_noder"], int)
                assert isinstance(mdata["antal_lovnoder"], int)
                assert isinstance(mdata["max_sankvolym_m3"], float)

    assert rutindex["rutor"]["mm_-210000_6413500"]["har_nan_i_karna"] is True
    assert rutindex["rutor"]["mm_-210000_6413500"]["nan_andel_karna"] > 0.0
    assert rutindex["rutor"]["mm_-209900_6413500"]["har_nan_i_karna"] is False
    assert rutindex["rutor"]["mm_-209900_6413500"]["nan_andel_karna"] == 0.0

    # Verifiera NMD-inbränning i uppladdat markslag.tif (4/5/6 inbrända, 8 och 9 orörda, aldrig GRUS=7)
    dl_slag = tmp_path / "dl_markslag.tif"
    lagring.ladda_ner_fil(k1_s3_nyckel("goteborg", "mm_-210000_6413500", "markslag.tif"), dl_slag)
    slag_s3, _ = las_geotiff(dl_slag)
    slag_s3_u8 = np.asarray(slag_s3, dtype=np.uint8)
    assert np.all(slag_s3_u8[0:2, 0:2] == VATTEN)
    assert BYGGNAD in np.unique(slag_s3_u8)
    assert any(k in np.unique(slag_s3_u8) for k in (GRAS, SKOG, BERG))
    assert GRUS not in np.unique(slag_s3_u8)

    # Verifiera K46 manifest.json (lagring: "s3", rutindex_sha256, oppen_for_mcp, tillrinning) och S3-uppladdning
    manifest, _ = las_manifest(geo_rot, "goteborg-centrum@v1", verifiera=True)
    k1_lager = manifest["lager"]["k1_rutnat"]
    assert k1_lager["lagring"] == "s3"
    assert k1_lager["kommun"] == "goteborg"
    assert k1_lager["rutindex_fil"] == RUTINDEX_FIL
    assert k1_lager["rutindex_sha256"] == res1.rutindex_sha256
    assert k1_lager["sha256"] == res1.rutindex_sha256
    assert k1_lager["antal_rutor"] == 2
    assert manifest["oppen_for_mcp"] is True
    assert isinstance(manifest["forberakningar"]["tillrinning"], dict)
    assert lagring.finns("geografi/goteborg/rutindex.json")
    assert lagring.finns("geografi/goteborg/manifest/goteborg-centrum/v1/manifest.json")
    assert lagring.finns("geografi/goteborg/manifest/goteborg-centrum/v1/rutindex.json")
    assert lagring.finns("geografi/goteborg/manifest/goteborg-centrum/v1/oppenhet.toml")
    nmd_sha_lager = manifest["lager"]["nmd"]["sha256"]
    assert lagring.finns(f"geografi/goteborg/lager/{nmd_sha_lager}/lager_filer.json")
    assert lagring.finns(f"geografi/goteborg/lager/{nmd_sha_lager}/nmd.tif")

    # Körning 2 (återupptagbarhet): 0 byggda, alla hoppade!
    res2 = kor_stadsbatch(konfig, objektlagring=lagring, k1_rutbyggare=_bygg_k1_ruta, skriv=lambda _: None)
    assert res2.k1_byggda == 0 and res2.k1_hoppade == 2
    assert res2.sankgraf_byggda == 0 and res2.sankgraf_hoppade == 2
    assert res2.horisont_byggda == 0 and res2.horisont_hoppade == 2
    assert len(byggda_anrop) == 2  # inget nytt anrop!

    # Körning 3 (simulerat avbrott i Fas 2 för 1 ruta): bygger bara den saknade horisonten
    lagring.radera_prefix("geografi/goteborg/mm_-209900_6413500/horisont/")
    res3 = kor_stadsbatch(konfig, objektlagring=lagring, k1_rutbyggare=_bygg_k1_ruta, skriv=lambda _: None)
    assert res3.k1_byggda == 0 and res3.k1_hoppade == 2
    assert res3.sankgraf_byggda == 0 and res3.sankgraf_hoppade == 2
    assert res3.horisont_byggda == 1 and res3.horisont_hoppade == 1
    assert len(byggda_anrop) == 2


def test_stadsbatch_k38_fail_closed_vagrande_stangd_kommun(tmp_path: Path) -> None:
    """Stängda kommuner (t.ex. Stockholm med lokal baskarta) vägras hårt (K38) utan att läcka namn."""
    lagring = LokalLagring(tmp_path / "s3_stangd")
    konfig = StadsbatchKonfig(
        kommun_id="stockholm",
        geografi_id="stockholm-test",
        geo_rot=tmp_path / "geo",
        kommun_rot=REPO,
    )
    with pytest.raises(StadsbatchK38Nekad) as exc_info:
        kor_stadsbatch(konfig, objektlagring=lagring, skriv=lambda _: None)
    assert "stockholm" not in str(exc_info.value).lower()
    assert lagring.lista_prefix("") == []


def test_goteborg_centrum_5km_tacker_referensomraden_och_colab_cli(tmp_path: Path) -> None:
    """`goteborg.toml` `centrum-5km` täcker Haga, Lindholmen och Guldheden; `colab_forberakna.py --stadsgeografi` fungerar."""
    kfg = las_kommun("goteborg", rot=REPO)
    assert "centrum-5km" in kfg.omraden
    assert "goteborg-centrum" in kfg.geografier
    assert kfg.geografier["goteborg-centrum"].omrade == "centrum-5km"

    c0, c1, c2, c3 = kfg.omrade("centrum-5km").bbox
    assert c2 - c0 == pytest.approx(5000.0)
    assert c3 - c1 == pytest.approx(5000.0)
    for ref_namn in ("haga", "lindholmen", "guldheden"):
        r0, r1, r2, r3 = kfg.omrade(ref_namn).bbox
        assert c0 < r0 and r2 < c2, f"{ref_namn} utanför E-gräns"
        assert c1 < r1 and r3 < c3, f"{ref_namn} utanför N-gräns"

    # Ladda scripts/colab_forberakna.py och verifiera --stadsgeografi --torrkor och K38-spärr
    skript = REPO / "scripts" / "colab_forberakna.py"
    spec = importlib.util.spec_from_file_location("colab_forberakna_stads", skript)
    assert spec is not None and spec.loader is not None
    colab_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(colab_mod)

    rc_torr = colab_mod.main(
        [
            "--stadsgeografi",
            "--kommun",
            "goteborg",
            "--geografi-id",
            "goteborg-centrum",
            "--omrade-namn",
            "centrum-5km",
            "--enhet",
            "cpu",
            "--geo-rot",
            str(tmp_path / "geo_torr"),
            "--torrkor",
        ],
        objektlagring=LokalLagring(tmp_path / "s3_torr"),
    )
    assert rc_torr == 0

    # Stängd kommun nekas med returkod 2
    rc_stangd = colab_mod.main(
        [
            "--stadsgeografi",
            "--kommun",
            "stockholm",
            "--geografi-id",
            "stockholm-test",
            "--geo-rot",
            str(tmp_path / "geo_stangd"),
            "--torrkor",
        ],
        objektlagring=LokalLagring(tmp_path / "s3_stangd"),
    )
    assert rc_stangd == 2
    shutil.rmtree(tmp_path / "s3_stangd", ignore_errors=True)


def test_gpu_horisont_terrang_rawkernel_packning_och_cpu_paritet() -> None:
    """Fuserad `floden_horisont_terrang_alla_f32` RawKernel hanterar lutande terräng + hinder + partiell NaN."""
    from dagsljus.horisont import (
        Hojdfalt,
        horisont_alla_riktningar_pa_enhet,
        horisont_riktning_ruta,
        riktningar_rad,
    )

    ny, nx = 28, 28
    x_idx = np.arange(nx, dtype=np.float32)
    terr_raw = np.broadcast_to(10.0 + 0.35 * x_idx, (ny, nx)).copy()
    z_raw = terr_raw.astype(np.float64).copy()
    # Byggnad (hinder över tröskel) + partiell NaN-maskning som `bygg_mosaik` gör
    z_raw[10:15, 14:19] = 24.0
    terr_raw[0:2, 0:2] = np.nan
    z_raw[0:2, 0:2] = np.nan

    giltig = np.isfinite(z_raw)
    under = float(np.min(z_raw[giltig])) - 1000.0
    z_fylld = np.where(giltig, z_raw, under)
    terr_fylld = np.where(np.isfinite(terr_raw), terr_raw, np.float32(under))

    falt = Hojdfalt(
        z_m=z_fylld,
        cell_m=1.0,
        x_min_m=0.0,
        y_max_m=float(ny),
        terrang_z_m=terr_fylld,
    )
    fonster = (4, 24, 4, 24)
    phi_alla = riktningar_rad(8)
    anrop: list[tuple[Any, Any, int, int]] = []

    class _FakeTerrangRawKernel:
        def __init__(self, code: str, name: str) -> None:
            assert "floden_horisont_terrang_alla_f32" in code
            assert name == "floden_horisont_terrang_alla_f32"

        def __call__(self, grid: Any, block: Any, args: tuple[Any, ...]) -> None:
            assert len(args) == 24
            (
                z_c,
                terr_c,
                ny_i,
                nx_i,
                r_a,
                c_a,
                fh,
                fw,
                antal_k,
                offsets,
                bilin_slut,
                di,
                dj,
                w,
                n_bilin,
                b_i0,
                b_j0,
                b_w00,
                b_w01,
                b_w10,
                b_w11,
                b_inv_s,
                hinder_troskel,
                ut,
            ) = args
            anrop.append((grid, block, int(antal_k), int(n_bilin)))
            for k in range(int(antal_k)):
                s0, s_split, s1 = int(offsets[k]), int(bilin_slut[k]), int(offsets[k + 1])
                b0 = k * int(n_bilin)
                for r_loc in range(int(fh)):
                    for c_loc in range(int(fw)):
                        r, c = int(r_a) + r_loc, int(c_a) + c_loc
                        zb = float(z_c[r, c])
                        best = 0.0
                        for b in range(b0, b0 + int(n_bilin)):
                            ri0, cj0 = r + int(b_i0[b]), c + int(b_j0[b])
                            if 0 <= ri0 < int(ny_i) - 1 and 0 <= cj0 < int(nx_i) - 1:
                                zt = (
                                    float(terr_c[ri0, cj0]) * float(b_w00[b])
                                    + float(terr_c[ri0, cj0 + 1]) * float(b_w01[b])
                                    + float(terr_c[ri0 + 1, cj0]) * float(b_w10[b])
                                    + float(terr_c[ri0 + 1, cj0 + 1]) * float(b_w11[b])
                                )
                                v = (zt - zb) * float(b_inv_s[b])
                                if v > best:
                                    best = v
                        for s in range(s0, s_split):
                            rr, cc = r + int(di[s]), c + int(dj[s])
                            if 0 <= rr < int(ny_i) and 0 <= cc < int(nx_i):
                                zs = float(z_c[rr, cc])
                                if (zs - float(terr_c[rr, cc])) > float(hinder_troskel):
                                    v = (zs - zb) * float(w[s])
                                    if v > best:
                                        best = v
                        for s in range(s_split, s1):
                            rr, cc = r + int(di[s]), c + int(dj[s])
                            if 0 <= rr < int(ny_i) and 0 <= cc < int(nx_i):
                                v = (float(z_c[rr, cc]) - zb) * float(w[s])
                                if v > best:
                                    best = v
                        ut[k, r_loc, c_loc] = np.float32(np.arctan(best))

    class _FakeCuPyTerrang:
        float32 = np.float32
        int32 = np.int32
        RawKernel = _FakeTerrangRawKernel

        @staticmethod
        def ascontiguousarray(arr: Any, dtype: Any = None) -> np.ndarray[Any, Any]:
            return np.ascontiguousarray(arr, dtype=dtype)

        @staticmethod
        def asarray(arr: Any, dtype: Any = None) -> np.ndarray[Any, Any]:
            return np.asarray(arr, dtype=dtype)

        @staticmethod
        def empty(shape: Any, dtype: Any = None) -> np.ndarray[Any, Any]:
            return np.empty(shape, dtype=dtype)

    h_gpu = horisont_alla_riktningar_pa_enhet(
        falt,
        z_fylld.astype(np.float32),
        phi_alla,
        20.0,
        fonster=fonster,
        xp=_FakeCuPyTerrang(),
    )
    assert len(anrop) == 1
    assert anrop[0][2] == 8 and anrop[0][3] == 20
    assert np.all(np.isfinite(h_gpu))
    for k, phi in enumerate(phi_alla):
        h_ref, _ = horisont_riktning_ruta(falt, float(phi), 20.0, fonster=fonster)
        np.testing.assert_allclose(h_gpu[k], h_ref, atol=1e-4, rtol=0.0)

