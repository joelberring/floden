# ruff: noqa: E501
"""Tester för Etapp B: `rutindex.py`, `s3_rutkalla.py`, S3-stöd i `modell.py`, `projekt.py`,
`projektkalla.py` och `projektskapa.py`.

SYNTETISKT: använder `LokalLagring` som mockad S3-bucket över ett 5×5-rutnät (25 rutor à 500×500 m)
i EPSG:3011 utan nätverksanrop. Bevisar:
1. Exakt `floden-rutindex/v1`-schema, validering (kontrakt, EPSG:3011, bbox, SHA-256, path traversal)
   och snabb spatial urvalsfiltrering.
2. `las_manifest(..., verifiera=True)` stöder S3-geografi (verifierar `rutindex.json` + ev. lokala
   tilläggslager) utan att bryta lokala geografier.
3. On-demand rutströmning laddar enbart ned de 4 rutor ett litet projekt berör (aldrig de andra 21),
   ger 100 % cacheträff och 0 S3-anrop vid andra anropet, avvisar korrupt SHA-256, nekar stängd
   geografi (K38 fail-closed), stöder horisont-genväg (`bara_k1_for_horisont_karnrutor=True`) samt
   automatisk LRU-städning och parallell kappkörningssäkerhet.
4. `skapa_projekt` + `bygg_geografikalla` + live-K21-registrering av förberäknad `sankgraf_k2` &
   `horisont` + automatisk återhämtning ur S3 efter rensad cache + `GET /api/geografier`.
"""

from __future__ import annotations

import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from dagsljus.floden_losare import (
    _dsm_sha256,
    _hamta_forberaknad_horisont,
    _k1_dsm_sha256_for_ruta,
    rensa_forberaknad_horisont,
)
from dagsljus.horisont import (
    HORISONT_PROFIL_FIL,
    horisont_riktning_ruta,
    riktningar_rad,
    skriv_horisont_profil,
)
from dagsljus.ruta import bygg_mosaik, fonster_koordinater
from gemensamt.hash import sha256_fil
from gemensamt.objektlagring import LokalLagring, ObjektLagring
from geografi.modell import (
    KONTRAKT_GEOGRAFI,
    STATUS_PUBLICERAD,
    GeografiFel,
    lagra,
    las_manifest,
    skriv_manifest,
    trad_hash,
    versionsmapp,
)
from geografi.rutindex import (
    KONTRAKT_RUTINDEX,
    RUTINDEX_FILNAMN,
    RutIndex,
    RutIndexFel,
    RutPost,
    ar_s3_geografi,
    las_rutindex,
    rutor_for_avgransning,
    skriv_rutindex,
)
from geografi.s3_rutkalla import (
    K38RutKallaNekad,
    S3RutKallaFel,
    sakerstall_rutor_lokalt,
)
from geografi.s3_sync import (
    HORISONT_MANIFEST_FIL,
    HORISONT_MANIFEST_KONTRAKT,
    K1_MANIFEST_FIL,
    K1_MANIFEST_KONTRAKT,
    SANKGRAF_K2_MANIFEST_FIL,
    SANKGRAF_K2_MANIFEST_KONTRAKT,
    K38SyncNekad,
    horisont_s3_nyckel,
    k1_s3_nyckel,
    sankgraf_k2_s3_nyckel,
)
from karna.rutscenario import las_bas
from kommuner.konfig import KommunKonfig, las_kommun
from kommuner.projekt import skapa_projekt
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from sankgraf.typer import skriv_sankgraf_k2
from testsvit.k1_io import skriv_geotiff
from vatten.blaytor import bygg_graf, k1_filer, las_k1
from vatten.losare import (
    _hitta_forberaknad_sankgraf_k2,
    _k1_sha256_for_indata,
    rensa_forberaknad_sankgraf,
)
from webb.fragor import FragaTjanst
from webb.projektkalla import bygg_geografikalla

REPO = Path(__file__).resolve().parents[2]


class _RaknandeLagring(ObjektLagring):
    """Spion-wrapper runt `LokalLagring` som loggar varje S3-nedladdning."""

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


def _skriv_syntetisk_k1_ruta(
    mapp: Path,
    rut_id: str,
    x0: float,
    y0: float,
    *,
    storlek_m: float = 500.0,
    dx: float = 50.0,
) -> Path:
    """Skriver en kompakt (10×10 px, 50 m cell) men 100 % giltig K1 v2-ruta."""
    mapp.mkdir(parents=True, exist_ok=True)
    n = int(round(storlek_m / dx))
    yy, xx = np.mgrid[0:n, 0:n]
    mark = (12.0 + 0.05 * ((yy - n / 2.0) ** 2 + (xx - n / 2.0) ** 2)).astype(np.float32)
    terrang = mark.copy()
    terrang[2:4, 2:4] += 8.0
    osak = np.full((n, n), 0.05, dtype=np.float32)
    slag = np.full((n, n), 4, dtype=np.uint8)
    slag[2:4, 2:4] = 9

    y_max = y0 + storlek_m
    skriv_geotiff(mapp / "mark.tif", mark, x_min=x0, y_max=y_max, pixelstorlek=dx)
    skriv_geotiff(mapp / "terrang.tif", terrang, x_min=x0, y_max=y_max, pixelstorlek=dx)
    skriv_geotiff(mapp / "osakerhet.tif", osak, x_min=x0, y_max=y_max, pixelstorlek=dx)
    skriv_geotiff(mapp / "markslag.tif", slag, x_min=x0, y_max=y_max, pixelstorlek=dx)

    hx0, hy0 = x0 + 2 * dx, y_max - 4 * dx
    hx1, hy1 = x0 + 4 * dx, y_max - 2 * dx
    bygg = (
        ByggnadsPost(
            byggnad_id=f"b-{rut_id}",
            polygon=((hx0, hy0), (hx1, hy0), (hx1, hy1), (hx0, hy1)),
            takhojd_rh2000=20.0,
            markhojd_rh2000=12.0,
            hojd_m=8.0,
            kalla="test",
            hojdkalla="kalla_tak",
            osakerhet_hojd_m=0.1,
        ),
    )
    skriv_byggnader_gpkg(mapp / "byggnader.gpkg", bygg, (x0, y0, x0 + storlek_m, y_max))
    (mapp / "recept.json").write_text(
        json.dumps(
            {
                "kontrakt": "K1/v2",
                "k1_version": 2,
                "ruta_id": rut_id,
                "epsg": 3011,
                "upplosning_m": dx,
                "bbox_3011": [x0, y0, x0 + storlek_m, y0 + storlek_m],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return mapp


def _ladda_upp_rutdel(
    lagring: LokalLagring,
    *,
    kommun: str,
    rut_id: str,
    delnamn: str,
    lokal_mapp: Path,
    kontrakt: str,
    manifest_fil: str,
    nyckel_fn: Any,
    extra_manifest: dict[str, Any] | None = None,
    dataklass: str = "oppen",
) -> str:
    """Laddar upp en rutdel till `LokalLagring` enligt exakt `s3_sync`/`stadsbatch`-kontrakt och returnerar `trad_hash`."""
    poster: list[tuple[str, str, int]] = []
    for f in sorted(lokal_mapp.iterdir()):
        if not f.is_file() or f.name == manifest_fil or f.name == "run.json":
            continue
        sha = sha256_fil(f).lower()
        lagring.ladda_upp_fil(f, nyckel_fn(kommun, rut_id, f.name), sha256=sha)
        poster.append((f.name, sha, int(f.stat().st_size)))

    man: dict[str, Any] = {
        "kontrakt": kontrakt,
        "dataklass": dataklass,
        "kommun": kommun,
        "rut_id": rut_id,
        "filer": [{"fil": n, "sha256": s, "storlek_byte": sz} for n, s, sz in poster],
    }
    if extra_manifest:
        man.update(extra_manifest)
    tmp_man = lokal_mapp / manifest_fil
    tmp_man.write_text(json.dumps(man, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lagring.ladda_upp_fil(tmp_man, nyckel_fn(kommun, rut_id, manifest_fil), sha256=sha256_fil(tmp_man))
    return trad_hash([(n, s) for n, s, _ in poster])


def _bygg_25_rutors_s3_stadsgeografi(
    tmp_path: Path,
    *,
    kommun: str = "goteborg",
    geo_id: str = "goteborg-centrum",
    version: str = "v1",
    oppen_for_mcp: bool = True,
    forberakna_rutor: set[str] | None = None,
    med_trafik_lager: bool = True,
) -> dict[str, Any]:
    """Bygger en 5×5-rutors (25 rutor à 500×500 m, [0..2500]×[0..2500]) S3-stadsgeografi."""
    geo_rot = tmp_path / "geo"
    bucket = LokalLagring(tmp_path / "s3_bucket")
    bygge = tmp_path / "_bygge"
    rut_poster: dict[str, RutPost] = {}
    forb_mangd = forberakna_rutor if forberakna_rutor is not None else {
        "mm_500_500",
        "mm_1000_500",
        "mm_500_1000",
        "mm_1000_1000",
    }

    k1_mappar: dict[str, Path] = {}
    for ix in range(5):
        for iy in range(5):
            x0 = ix * 500.0
            y0 = iy * 500.0
            rut_id = f"mm_{int(x0)}_{int(y0)}"
            k1_dir = _skriv_syntetisk_k1_ruta(bygge / "k1" / rut_id, rut_id, x0, y0)
            k1_mappar[rut_id] = k1_dir

    for ix in range(5):
        for iy in range(5):
            x0 = ix * 500.0
            y0 = iy * 500.0
            rut_id = f"mm_{int(x0)}_{int(y0)}"
            k1_dir = k1_mappar[rut_id]
            k1_sha = _ladda_upp_rutdel(
                bucket,
                kommun=kommun,
                rut_id=rut_id,
                delnamn="k1",
                lokal_mapp=k1_dir,
                kontrakt=K1_MANIFEST_KONTRAKT,
                manifest_fil=K1_MANIFEST_FIL,
                nyckel_fn=k1_s3_nyckel,
            )

            sg_sha: str | None = None
            hor_sha: str | None = None
            if rut_id in forb_mangd:
                # 1. Förberäknad sankgraf_k2
                sg_dir = bygge / "sg" / rut_id
                filer_map = k1_filer(k1_dir)
                graf = bygg_graf(las_k1(filer_map), None)
                skriv_sankgraf_k2(graf, sg_dir, start="1970-01-01T00:00:00Z")
                sg_sha = _ladda_upp_rutdel(
                    bucket,
                    kommun=kommun,
                    rut_id=rut_id,
                    delnamn="sankgraf_k2",
                    lokal_mapp=sg_dir,
                    kontrakt=SANKGRAF_K2_MANIFEST_KONTRAKT,
                    manifest_fil=SANKGRAF_K2_MANIFEST_FIL,
                    nyckel_fn=sankgraf_k2_s3_nyckel,
                    extra_manifest={
                        "persistens_faktor": None,
                        "k1_filer_sha256": _k1_sha256_for_indata(filer_map),
                    },
                )

                # 2. Förberäknad horisont (matchar exakt 4-rutorsmosaiken med 8 riktningar och 100 m radie)
                hor_dir = bygge / "hor" / rut_id
                hor_dir.mkdir(parents=True, exist_ok=True)
                grannar_dirs = tuple(
                    k1_mappar[gid] for gid in sorted(forb_mangd) if gid != rut_id
                )
                mosaik = bygg_mosaik(k1_dir, grannar_dirs, 50.0, "medel", vegetation=False, radie_m=100.0)
                r0, r1, c0, c1 = mosaik.fonster
                antal_k = 8
                h_rad = np.zeros((antal_k, r1 - r0, c1 - c0), dtype=np.float32)
                for idx_k, phi in enumerate(riktningar_rad(antal_k)):
                    h_k, _ = horisont_riktning_ruta(mosaik.falt, float(phi), 100.0, fonster=mosaik.fonster)
                    h_rad[idx_k] = h_k
                skriv_horisont_profil(hor_dir / HORISONT_PROFIL_FIL, h_rad)
                x_min_m, y_max_m = fonster_koordinater(mosaik)
                k1_rutor_sha = {
                    rid: _k1_dsm_sha256_for_ruta(k1_mappar[rid], vegetation=False)
                    for rid in sorted(forb_mangd)
                }
                rut_json = {
                    "kontrakt": "dagsljus-horisont/v1",
                    "azimutriktningar": antal_k,
                    "x_min_m": x_min_m,
                    "y_max_m": y_max_m,
                    "cellstorlek_m": mosaik.falt.cell_m,
                    "omsampling": "medel",
                    "vegetation": False,
                    "epsg": 3011,
                    "max_avstand_m": 100.0,
                    "fonster": list(mosaik.fonster),
                    "form": [int(s) for s in h_rad.shape],
                    "dsm_sha256": _dsm_sha256(mosaik.falt),
                    "dsm0_sha256": "",
                    "har_standardhojd": False,
                    "k1_rutor_sha256": k1_rutor_sha,
                }
                (hor_dir / "horisont.json").write_text(
                    json.dumps(rut_json, indent=2, sort_keys=True) + "\n", encoding="utf-8"
                )
                hor_sha = _ladda_upp_rutdel(
                    bucket,
                    kommun=kommun,
                    rut_id=rut_id,
                    delnamn="horisont",
                    lokal_mapp=hor_dir,
                    kontrakt=HORISONT_MANIFEST_KONTRAKT,
                    manifest_fil=HORISONT_MANIFEST_FIL,
                    nyckel_fn=horisont_s3_nyckel,
                )

            rut_poster[rut_id] = RutPost(
                rut_id=rut_id,
                bbox_3011=(x0, y0, x0 + 500.0, y0 + 500.0),
                k1_sha256=k1_sha,
                sankgraf_k2_sha256=sg_sha,
                horisont_sha256=hor_sha,
                har_nan_i_karna=False,
                nan_andel_karna=0.0,
            )

    index = RutIndex(
        kommun=kommun,
        epsg=3011,
        rutstorlek_m=500.0,
        s3_prefix=f"geografi/{kommun}/",
        rutor=rut_poster,
    )
    vmapp = versionsmapp(geo_rot, geo_id, version)
    vmapp.mkdir(parents=True, exist_ok=True)
    rutindex_fil, rutindex_sha = skriv_rutindex(vmapp / RUTINDEX_FILNAMN, index)

    lager: dict[str, Any] = {
        "k1_rutnat": {
            "lagring": "s3",
            "kommun": kommun,
            "rutindex_fil": RUTINDEX_FILNAMN,
            "rutindex_sha256": rutindex_sha,
            "sha256": rutindex_sha,
            "antal_rutor": len(rut_poster),
            "rutor": sorted(rut_poster),
        }
    }
    if med_trafik_lager:
        trafik_tmp = bygge / "trafik_lager"
        trafik_tmp.mkdir(parents=True, exist_ok=True)
        (trafik_tmp / "trafik.json").write_text('{"strackor": 37}\n', encoding="utf-8")
        lag_tr = lagra(geo_rot, trafik_tmp)
        lager["trafik"] = {"sha256": lag_tr.sha256, "antal_strackor": 37}
        art_tmp = bygge / "artfynd_lager"
        art_tmp.mkdir(parents=True, exist_ok=True)
        (art_tmp / "artfynd.json").write_text('{"observationer": 12}\n', encoding="utf-8")
        lag_art = lagra(geo_rot, art_tmp)
        lager["artfynd_publika"] = {"sha256": lag_art.sha256, "antal": 12}
        trad_tmp = bygge / "tradpunkter_lager"
        trad_tmp.mkdir(parents=True, exist_ok=True)
        (trad_tmp / "tradpunkter.json").write_text('{"trad": 5}\n', encoding="utf-8")
        lag_trad = lagra(geo_rot, trad_tmp)
        lager["tradpunkter"] = {"sha256": lag_trad.sha256, "antal": 5}

    manifest: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": geo_id,
        "version": version,
        "status": STATUS_PUBLICERAD,
        "namn": "Göteborg – Centrum (S3 test)",
        "kommun": kommun,
        "oppen_for_mcp": oppen_for_mcp,
        "karna_3011": [500.0, 500.0, 2000.0, 2000.0],
        "gransen_3011": [0.0, 0.0, 2500.0, 2500.0],
        "buffert": {"vald_m": 500.0, "dagsljus_paverkansradie_m": 685.8},
        "kallor": {
            "hojd": {"kalla": "filpaket", "licens": "CC0-1.0"},
            "byggnader": {"kalla": "filpaket", "licens": "CC0-1.0", "stangd": False},
        },
        "kvalitetsgrind": {"godkand": True, "k1_sha256": rutindex_sha},
        "flaggor": {"kvalitetsgrind_godkand": True},
        "varningar": [],
        "lager": lager,
    }
    manifest_fil, manifest_sha = skriv_manifest(geo_rot, manifest)
    shutil.rmtree(bygge, ignore_errors=True)
    return {
        "geo_rot": geo_rot,
        "bucket": bucket,
        "ref": f"{geo_id}@{version}",
        "manifest": manifest,
        "manifest_fil": manifest_fil,
        "manifest_sha": manifest_sha,
        "rutindex_fil": rutindex_fil,
        "rutindex_sha": rutindex_sha,
        "index": index,
    }


# ---------------------------------------------------------------------------- 1. rutindex.py


def test_rutindex_schema_roundtrip_och_spatial_filtrering(tmp_path: Path) -> None:
    poster: dict[str, RutPost] = {}
    for ix in range(5):
        for iy in range(5):
            rid = f"mm_{ix * 500}_{iy * 500}"
            poster[rid] = RutPost(
                rut_id=rid,
                bbox_3011=(ix * 500.0, iy * 500.0, (ix + 1) * 500.0, (iy + 1) * 500.0),
                k1_sha256=f"{ix:02x}{iy:02x}" + "a" * 60,
                sankgraf_k2_sha256="b" * 64,
                horisont_sha256="c" * 64 if ix < 3 else None,
                har_nan_i_karna=False,
                nan_andel_karna=0.0,
            )
    idx = RutIndex(kommun="goteborg", rutor=poster)
    fil, sha = skriv_rutindex(tmp_path / RUTINDEX_FILNAMN, idx)
    raa = json.loads(fil.read_text(encoding="utf-8"))

    # Exakt floden-rutindex/v1-nyckeluppsättning
    assert set(raa.keys()) == {"kontrakt", "kommun", "epsg", "rutstorlek_m", "s3_prefix", "rutor"}
    assert raa["kontrakt"] == KONTRAKT_RUTINDEX
    assert raa["kommun"] == "goteborg"
    assert raa["epsg"] == 3011
    assert raa["rutstorlek_m"] == 500.0
    assert raa["s3_prefix"] == "geografi/goteborg/"
    ex_post = raa["rutor"]["mm_0_0"]
    assert set(ex_post.keys()) == {
        "bbox_3011",
        "k1_sha256",
        "sankgraf_k2_sha256",
        "horisont_sha256",
        "har_nan_i_karna",
        "nan_andel_karna",
    }

    last = las_rutindex(fil, forvantad_sha256=sha)
    assert last == idx
    assert last.gransen_3011() == (0.0, 0.0, 2500.0, 2500.0)

    # Litet projekt centrerat över korsningen (1000, 1000) -> exakt 4 rutor!
    valda4 = rutor_for_avgransning(last, (950.0, 950.0, 1050.0, 1050.0), buffert_m=0.0)
    assert [p.rut_id for p in valda4] == ["mm_1000_1000", "mm_1000_500", "mm_500_1000", "mm_500_500"]

    # Med 600 m buffert täcks 4×4 = 16 rutor ([350..1650] x [350..1650])
    valda16 = rutor_for_avgransning(last, (950.0, 950.0, 1050.0, 1050.0), buffert_m=600.0)
    assert len(valda16) == 16


def test_rutindex_validering_nekar_ogiltig_indata_och_path_traversal(tmp_path: Path) -> None:
    def _skriv_raa(namn: str, data: dict[str, Any]) -> Path:
        p = tmp_path / namn
        p.write_text(json.dumps(data), encoding="utf-8")
        return p

    bas: dict[str, Any] = {
        "kontrakt": KONTRAKT_RUTINDEX,
        "kommun": "goteborg",
        "epsg": 3011,
        "rutstorlek_m": 500.0,
        "s3_prefix": "geografi/goteborg/",
        "rutor": {
            "mm_0_0": {
                "bbox_3011": [0.0, 0.0, 500.0, 500.0],
                "k1_sha256": "a" * 64,
                "sankgraf_k2_sha256": None,
                "horisont_sha256": None,
                "har_nan_i_karna": False,
                "nan_andel_karna": 0.0,
            }
        },
    }

    # Fel kontrakt
    with pytest.raises(RutIndexFel, match="kontrakt"):
        las_rutindex(_skriv_raa("k.json", {**bas, "kontrakt": "annan/v1"}))
    # Fel EPSG
    with pytest.raises(RutIndexFel, match="epsg"):
        las_rutindex(_skriv_raa("e.json", {**bas, "epsg": 3006}))
    # Ogiltig bbox
    bad_bbox = json.loads(json.dumps(bas))
    bad_bbox["rutor"]["mm_0_0"]["bbox_3011"] = [500.0, 0.0, 500.0, 500.0]
    with pytest.raises(RutIndexFel, match="bbox"):
        las_rutindex(_skriv_raa("b.json", bad_bbox))
    # Ogiltig SHA-256
    bad_sha = json.loads(json.dumps(bas))
    bad_sha["rutor"]["mm_0_0"]["k1_sha256"] = "inte-en-sha"
    with pytest.raises(RutIndexFel, match="SHA-256"):
        las_rutindex(_skriv_raa("s.json", bad_sha))
    # Path traversal i rut_id
    bad_id = json.loads(json.dumps(bas))
    bad_id["rutor"] = {"../etc": bad_id["rutor"]["mm_0_0"]}
    with pytest.raises(RutIndexFel, match="rut_id"):
        las_rutindex(_skriv_raa("t.json", bad_id))
    # Förbjudet dataklass-segment i kommun (K38)
    with pytest.raises(K38SyncNekad):
        las_rutindex(_skriv_raa("dk.json", {**bas, "kommun": "intern", "s3_prefix": "geografi/intern/"}))
    # Fel forvantad_sha256
    giltig = _skriv_raa("ok.json", bas)
    with pytest.raises(RutIndexFel, match="SHA-256"):
        las_rutindex(giltig, forvantad_sha256="f" * 64)

    assert ar_s3_geografi({"lager": {"k1_rutnat": {"lagring": "s3"}}}) is True
    assert ar_s3_geografi({"lager": {"k1_rutnat": {"lagring": "lokal"}}}) is False
    assert ar_s3_geografi({"lager": {"k1_rutnat": {"sha256": "a" * 64}}}) is False


# ---------------------------------------------------------------------------- 2. modell.py


def test_modell_las_manifest_verifierar_s3_geografi_och_lokala_tillaggslager(tmp_path: Path) -> None:
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path)
    d, sha = las_manifest(setup["geo_rot"], setup["ref"], verifiera=True)
    assert sha == setup["manifest_sha"]
    assert ar_s3_geografi(d) is True

    # Manipulerad rutindex.json upptäcks vid verifiera=True
    setup["rutindex_fil"].write_text(setup["rutindex_fil"].read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(GeografiFel, match="SHA-256"):
        las_manifest(setup["geo_rot"], setup["ref"], verifiera=True)


def test_modell_las_manifest_upptacker_andrat_lokalt_tillaggslager_pa_s3_geografi(tmp_path: Path) -> None:
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path, med_trafik_lager=True)
    trafik_sha = setup["manifest"]["lager"]["trafik"]["sha256"]
    (setup["geo_rot"] / "_lager" / trafik_sha / "trafik.json").write_text('{"strackor": 999}\n', encoding="utf-8")
    with pytest.raises(GeografiFel, match="trafik"):
        las_manifest(setup["geo_rot"], setup["ref"], verifiera=True)


# ---------------------------------------------------------------------------- 3. s3_rutkalla.py


def test_s3_rutkalla_hamtar_bara_4_av_25_rutor_och_ger_100_procent_cachetraff(tmp_path: Path) -> None:
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path)
    spion = _RaknandeLagring(setup["bucket"])
    cache_rot = tmp_path / "cache"

    # Litet projekt runt (1000, 1000) -> bara 4 av 25 rutor
    avgr = (950.0, 950.0, 1050.0, 1050.0)
    vy1 = sakerstall_rutor_lokalt(
        setup["geo_rot"],
        setup["manifest"],
        avgr,
        buffert_m=0.0,
        lager=("k1", "sankgraf_k2", "horisont"),
        lagring=spion,
        cache_rot=cache_rot,
        max_arbetare=4,
    )
    forv_4 = ("mm_1000_1000", "mm_1000_500", "mm_500_1000", "mm_500_500")
    assert vy1.rutor_k1 == forv_4
    assert vy1.rutor_sankgraf == forv_4
    assert vy1.rutor_horisont == forv_4
    assert len(vy1.hamtade_fran_s3) == 12  # 4 rutor × 3 lager
    assert vy1.cache_traffar == ()

    # Bevisa att INGEN av de andra 21 rutorna laddades ned från S3!
    nedladdade_rutor = {nyckel.split("/")[2] for nyckel in spion.nedladdade}
    assert nedladdade_rutor == set(forv_4)

    # Inga symlänkar och inga *_manifest.json i den materialiserade K1-vyn
    for f in vy1.k1_rot.rglob("*"):
        assert not f.is_symlink()
        assert not f.name.endswith("_manifest.json")
    assert vy1.sankgraf_k2_rot is not None and (vy1.sankgraf_k2_rot / "sankgraf_k2_meta.json").is_file()
    assert vy1.horisont_rot is not None and (vy1.horisont_rot / "horisont_meta.json").is_file()

    # Andra anropet: 100 % cacheträff och 0 S3-nedladdningar!
    spion.nedladdade.clear()
    vy2 = sakerstall_rutor_lokalt(
        setup["geo_rot"],
        setup["manifest"],
        avgr,
        buffert_m=0.0,
        lager=("k1", "sankgraf_k2", "horisont"),
        lagring=spion,
        cache_rot=cache_rot,
    )
    assert spion.nedladdade == []
    assert vy2.hamtade_fran_s3 == ()
    assert len(vy2.cache_traffar) == 12
    assert vy2.rutor_k1 == forv_4


def test_s3_rutkalla_avvisar_korrupt_sha256_fail_closed(tmp_path: Path) -> None:
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path)
    # Korrumpera en fil i S3 efter att manifest + rutindex skapats
    mark_sokvag = setup["bucket"].rot / k1_s3_nyckel("goteborg", "mm_500_500", "mark.tif")
    mark_sokvag.write_bytes(mark_sokvag.read_bytes() + b"KORRUPT")

    cache_rot = tmp_path / "cache"
    with pytest.raises(S3RutKallaFel, match="SHA-256"):
        sakerstall_rutor_lokalt(
            setup["geo_rot"],
            setup["manifest"],
            (950.0, 950.0, 1050.0, 1050.0),
            lager=("k1",),
            lagring=setup["bucket"],
            cache_rot=cache_rot,
            max_arbetare=1,
        )
    # Korrupt fil får aldrig ha committats till slutliga cachemappen
    assert not (cache_rot / "s3_geo" / "goteborg" / "mm_500_500" / "k1" / "mark.tif").exists()


def test_s3_rutkalla_k38_nekar_stangd_geografi_och_stangt_delmanifest(tmp_path: Path) -> None:
    # 1. oppen_for_mcp = False -> K38RutKallaNekad med 0 S3-anrop
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path / "c1", oppen_for_mcp=False)
    spion = _RaknandeLagring(setup["bucket"])
    with pytest.raises(K38RutKallaNekad):
        sakerstall_rutor_lokalt(
            setup["geo_rot"],
            setup["manifest"],
            (950.0, 950.0, 1050.0, 1050.0),
            lagring=spion,
            cache_rot=tmp_path / "cache1",
        )
    assert spion.nedladdade == []

    # 2. lokal_fil i byggnadskalla -> K38RutKallaNekad
    setup2 = _bygg_25_rutors_s3_stadsgeografi(tmp_path / "c2", oppen_for_mcp=True)
    man_lokal = json.loads(json.dumps(setup2["manifest"]))
    man_lokal["kallor"]["byggnader"]["kalla"] = "lokal_fil"
    with pytest.raises(K38RutKallaNekad):
        sakerstall_rutor_lokalt(
            setup2["geo_rot"],
            man_lokal,
            (950.0, 950.0, 1050.0, 1050.0),
            lagring=setup2["bucket"],
            cache_rot=tmp_path / "cache2",
        )

    # 3. Delmanifest i S3 som ändrats till dataklass="intern" -> K38RutKallaNekad
    man_fil = setup2["bucket"].rot / k1_s3_nyckel("goteborg", "mm_500_500", K1_MANIFEST_FIL)
    man_data = json.loads(man_fil.read_text(encoding="utf-8"))
    man_data["dataklass"] = "intern"
    man_fil.write_text(json.dumps(man_data), encoding="utf-8")
    with pytest.raises(K38RutKallaNekad):
        sakerstall_rutor_lokalt(
            setup2["geo_rot"],
            setup2["manifest"],
            (950.0, 950.0, 1050.0, 1050.0),
            lager=("k1",),
            lagring=setup2["bucket"],
            cache_rot=tmp_path / "cache3",
            max_arbetare=1,
        )


def test_s3_rutkalla_horisont_genvag_hoppar_over_yttre_buffertrutor(tmp_path: Path) -> None:
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path)
    avgr = (950.0, 950.0, 1050.0, 1050.0)
    spion_genvag = _RaknandeLagring(setup["bucket"])

    # Med bara_k1_for_horisont_karnrutor=True och 685 m buffert hämtas BARA de 4 kärnrutorna!
    vy_snabb = sakerstall_rutor_lokalt(
        setup["geo_rot"],
        setup["manifest"],
        avgr,
        buffert_m=685.0,
        lager=("k1", "horisont"),
        lagring=spion_genvag,
        cache_rot=tmp_path / "cache_snabb",
        bara_k1_for_horisont_karnrutor=True,
    )
    assert len(vy_snabb.rutor_k1) == 4
    assert len(vy_snabb.rutor_horisont) == 4
    assert {n.split("/")[2] for n in spion_genvag.nedladdade} == set(vy_snabb.rutor_k1)

    # Utan genvägen hämtas samtliga överlappande rutor inom 685 m (16 rutor!)
    vy_full = sakerstall_rutor_lokalt(
        setup["geo_rot"],
        setup["manifest"],
        avgr,
        buffert_m=685.0,
        lager=("k1", "horisont"),
        lagring=setup["bucket"],
        cache_rot=tmp_path / "cache_full",
        bara_k1_for_horisont_karnrutor=False,
    )
    assert len(vy_full.rutor_k1) == 16
    assert len(vy_full.rutor_horisont) == 4


def test_s3_rutkalla_parallell_kappkorning_och_lru_stadning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path)
    cache_rot = tmp_path / "cache_par"
    avgr = (950.0, 950.0, 1050.0, 1050.0)

    def _kor(_i: int) -> tuple[str, ...]:
        vy = sakerstall_rutor_lokalt(
            setup["geo_rot"],
            setup["manifest"],
            avgr,
            lager=("k1",),
            lagring=setup["bucket"],
            cache_rot=cache_rot,
            max_arbetare=4,
        )
        return vy.rutor_k1

    with ThreadPoolExecutor(max_workers=4) as pool:
        res = list(pool.map(_kor, range(4)))
    assert all(r == ("mm_1000_1000", "mm_1000_500", "mm_500_1000", "mm_500_500") for r in res)

    # Lägg in en gammal oanvänd fil i cachen och sätt extremt lågt max-tak -> triggar automatisk LRU-städning
    gammal_fil = cache_rot / "s3_geo" / "goteborg" / "mm_0_0" / "k1" / "mark.tif"
    gammal_fil.parent.mkdir(parents=True, exist_ok=True)
    gammal_fil.write_bytes(b"0" * 4096)
    os.utime(gammal_fil, (1_600_000_000.0, 1_600_000_000.0))

    monkeypatch.setenv("FLODEN_LOKAL_CACHE_MAX_GB", "0.000001")
    sakerstall_rutor_lokalt(
        setup["geo_rot"],
        setup["manifest"],
        (2050.0, 2050.0, 2150.0, 2150.0),
        lager=("k1",),
        lagring=setup["bucket"],
        cache_rot=cache_rot,
    )
    assert not gammal_fil.exists()


# ---------------------------------------------------------------------------- 4. End-to-end projekt + webb


def test_skapa_projekt_och_bygg_geografikalla_med_s3_och_forberakningar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path)
    spion = _RaknandeLagring(setup["bucket"])
    cache_rot = tmp_path / "cache"
    projektrot = tmp_path / "projekt"
    kommun: KommunKonfig = las_kommun("goteborg", rot=REPO)

    monkeypatch.setenv("FLODEN_LAGRING_ROT", str(setup["bucket"].rot))
    monkeypatch.setenv("FLODEN_S3_TYP", "lokal")
    monkeypatch.setenv("FLODEN_LOKAL_CACHE_MAPP", str(cache_rot))

    rensa_forberaknad_horisont()
    rensa_forberaknad_sankgraf()
    try:
        # 1. skapa_projekt över [950..1050] (med kontext_m=100 -> vatten_ruta [850..1150] = exakt 4 rutor!)
        res = skapa_projekt(
            kommun,
            ref=setup["ref"],
            avgransning=(950.0, 950.0, 1050.0, 1050.0),
            namn="Haga S3",
            konto_id=None,
            geo_rot=setup["geo_rot"],
            projektrot=projektrot,
            konfig={},
            konfig_fil=REPO / "config.toml",
            skriv=lambda _t: None,
            lagring=spion,
            cache_rot=cache_rot,
        )
        assert res.nytt is True
        forv_4 = {"mm_500_500", "mm_1000_500", "mm_500_1000", "mm_1000_1000"}
        assert {n.split("/")[2] for n in spion.nedladdade} == forv_4
        assert (res.mapp / "fragor" / "skyfall.toml").is_file()
        assert (res.mapp / "fragor" / "dagsljus.toml").is_file()

        # 2. bygg_geografikalla träffar cachen (0 S3-nedladdningar) och registrerar sankgraf_k2 + horisont
        spion.nedladdade.clear()
        fragor = FragaTjanst(
            rot=tmp_path,
            fragemappar=[res.mapp / "fragor"],
            cachemapp=tmp_path / "fcache",
            korningsmapp=tmp_path / "korningar",
            projektrot=projektrot,
        )
        kalla = bygg_geografikalla(
            res.projekt_id,
            res.mapp,
            geomapp=setup["geo_rot"],
            fragor=fragor,
            lagring=spion,
            cache_rot=cache_rot,
        )
        assert spion.nedladdade == []
        assert kalla.slag == "geografi"
        assert kalla.oppen is True
        assert set(kalla.mallar) >= {"vatten", "dagsljus"}
        assert {r.ruta_id for r in kalla.mallar["dagsljus"].rutor} == forv_4

        # 3. Verifiera att live-K21 direkt återanvänder förberäknad sankgraf_k2 och horisont!
        k1_vy_rot = res.mapp / "_s3_vy" / "k1"
        sg_traff = _hitta_forberaknad_sankgraf_k2(k1_filer(k1_vy_rot / "mm_500_500"), None)
        assert sg_traff is not None

        rutor_vy = las_bas(k1_vy_rot)
        egen = next(r for r in rutor_vy if r.ruta_id == "mm_500_500")
        grannar = tuple(r for r in rutor_vy if r.ruta_id != "mm_500_500")
        mosaik = bygg_mosaik(egen.mapp, tuple(g.mapp for g in grannar), 50.0, "medel", vegetation=False, radie_m=100.0)

        class _FakeKontext:
            ruta = egen
            parametrar: dict[str, Any] = {"vegetation": False, "omsampling": "medel"}

            def __init__(self) -> None:
                self.grannar = grannar

        hor_traff = _hamta_forberaknad_horisont(
            _FakeKontext(),  # type: ignore[arg-type]
            mosaik,
            dsm_sha=_dsm_sha256(mosaik.falt),
            dsm0_sha="",
            antal=8,
            radie=100.0,
        )
        assert hor_traff is not None
        assert hor_traff[0].shape == (8, 10, 10)

        # 4. Rensa både lokal LRU-cache och _s3_vy -> bygg_geografikalla återskapar rutorna automatiskt ur S3!
        shutil.rmtree(cache_rot)
        shutil.rmtree(res.mapp / "_s3_vy")
        kalla_ater = bygg_geografikalla(
            res.projekt_id,
            res.mapp,
            geomapp=setup["geo_rot"],
            fragor=fragor,
            lagring=spion,
            cache_rot=cache_rot,
        )
        assert {n.split("/")[2] for n in spion.nedladdade} == forv_4
        assert {r.ruta_id for r in kalla_ater.mallar["vatten"].rutor} == forv_4
    finally:
        rensa_forberaknad_horisont()
        rensa_forberaknad_sankgraf()


def test_api_geografier_och_projekt_skapa_for_s3_stadsgeografi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from konto.adapter import KontoAdapter
    from konto.konfig import KontoKonfig
    from webb.api import FlodenApiApp

    setup = _bygg_25_rutors_s3_stadsgeografi(tmp_path, med_trafik_lager=True)
    # Skapa även en vanlig lokal geografi i samma geo_rot för att testa båda lagringstyperna
    lokal_tmp = tmp_path / "_lokal_k1"
    _skriv_syntetisk_k1_ruta(lokal_tmp / "mm_0_0", "mm_0_0", 0.0, 0.0)
    lag_lokal = lagra(setup["geo_rot"], lokal_tmp)
    skriv_manifest(
        setup["geo_rot"],
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": "goteborg-lokal",
            "version": "v1",
            "status": STATUS_PUBLICERAD,
            "namn": "Göteborg lokal test",
            "kommun": "goteborg",
            "oppen_for_mcp": True,
            "karna_3011": [0.0, 0.0, 500.0, 500.0],
            "gransen_3011": [0.0, 0.0, 500.0, 500.0],
            "kvalitetsgrind": {"godkand": True, "k1_sha256": lag_lokal.sha256},
            "flaggor": {"kvalitetsgrind_godkand": True},
            "varningar": [],
            "lager": {"k1_rutnat": {"sha256": lag_lokal.sha256, "rutor": ["mm_0_0"]}},
        },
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

    cache_rot = tmp_path / "api_cache"
    monkeypatch.setenv("FLODEN_LAGRING_ROT", str(setup["bucket"].rot))
    monkeypatch.setenv("FLODEN_S3_TYP", "lokal")
    monkeypatch.setenv("FLODEN_LOKAL_CACHE_MAPP", str(cache_rot))

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "wcache",
        korningsmapp=tmp_path / "korningar",
        konto=adapter,
        geomapp=setup["geo_rot"],
        projektmapp=tmp_path / "projekt",
        rapportmapp=tmp_path / "rapporter",
    )
    svar = app.projekt_skapa.geografier(konto_id)
    per_ref = {g["ref"]: g for g in svar["geografier"]}
    assert setup["ref"] in per_ref and "goteborg-lokal@v1" in per_ref

    g_s3 = per_ref[setup["ref"]]
    assert g_s3["lagring"] == "s3"
    assert g_s3["antal_rutor"] == 25
    assert g_s3["tillaggslager"] == ["horisont", "sankgraf_k2", "artfynd_publika", "tradpunkter", "trafik"]

    g_lok = per_ref["goteborg-lokal@v1"]
    assert g_lok["lagring"] == "lokal"
    assert g_lok["antal_rutor"] == 1
    assert g_lok["tillaggslager"] == []

    # Verifiera även POST /api/projekt-vägen (`ProjektSkapaTjanst.skapa`) rakt mot S3-stadsgeografin
    rensa_forberaknad_horisont()
    rensa_forberaknad_sankgraf()
    try:
        skapat = app.projekt_skapa.skapa(
            konto_id,
            {
                "geografi": setup["ref"],
                "namn": "Lindholmen S3 webb",
                "avgransning": [950.0, 950.0, 1050.0, 1050.0],
            },
        )
        assert skapat["kontrakt"] == "K48/v1"
        assert skapat["geografi"] == setup["ref"]
        assert (tmp_path / "projekt" / "lindholmen-s3-webb" / "_s3_vy" / "k1").is_dir()
    finally:
        rensa_forberaknad_horisont()
        rensa_forberaknad_sankgraf()
