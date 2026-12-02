# ruff: noqa: E501
"""Tester för Etapp 1B (förlustförval, stråkklassning, sann fara.tif) och Etapp 1C (tröskelläge)."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from karna.resultatcache import ResultatCache
from karna.rutscenario import materialisera_scenario
from karna.utredning import las_fraga
from markmodell.byggnadsregister import ByggnadsPost, skriv_byggnader_gpkg
from sankgraf.avrinningsnat import Stracka
from tests.konto.conftest import ANNA, Miljo
from testsvit.k1_io import skriv_geotiff
from webb.analysvektor import flodesvag_bredd_klass, flodesvagar_fran_strackor
from webb.api import FlodenApiApp
from webb.fel import FlodenWebbFel
from webb.fragor import FragaTjanst
from webb.kartverktyg import (
    FORLUST_PROFIL_EGET,
    FORLUST_PROFIL_KONSERVATIV,
    FORLUST_PROFIL_P110,
    FORLUST_PROFIL_SMHI,
    _forlust_profil,
    _infiltration,
    _los_forluster,
)
from webb.rapportjobb import _tolka_skyfall_troskel
from webb.resultatlager import (
    VATTEN_VARNINGSMASK_ALFA,
    VATTEN_VARNINGSMASK_FARG,
    LagerFel,
    Mosaik,
    Utbredning,
    fara_mosaik,
    rita_bild,
    rita_png,
    teckenforklaring,
)

REPO = Path(__file__).resolve().parents[2]
BO = {"sub": "sub-bo-troskel", "email": "bo@example.test", "email_verified": True, "name": "Bo"}


def _rgba(png: bytes) -> np.ndarray[Any, Any]:
    return np.asarray(Image.open(BytesIO(png)).convert("RGBA"))


def _skapa_syntetisk_korning(
    rot: Path,
    *,
    korning_id: str,
    projekt_id: str | None,
    djup_fore: np.ndarray[Any, Any],
    djup_efter: np.ndarray[Any, Any] | None = None,
    mark_z: np.ndarray[Any, Any] | None = None,
    markslag: np.ndarray[Any, Any] | None = None,
    recipient_mask: np.ndarray[Any, Any] | None = None,
    byggnader: list[ByggnadsPost] | None = None,
    hastighet_fore: np.ndarray[Any, Any] | None = None,
    fara_fore: np.ndarray[Any, Any] | None = None,
    x_min: float = 1000.0,
    y_max: float = 2010.0,
    pixel_m: float = 1.0,
) -> Path:
    """Bygger en minimal, deterministisk K20-körning på disk för test av tröskel- och fara-API."""
    rader, kol = djup_fore.shape
    bas_mapp = rot / "bas" / korning_id
    ruta_mapp = bas_mapp / "rutor" / "r0"
    ruta_mapp.mkdir(parents=True, exist_ok=True)

    mz = (
        mark_z
        if mark_z is not None
        else np.full((rader, kol), 10.0, dtype=np.float32)
    )
    ms = (
        markslag
        if markslag is not None
        else np.full((rader, kol), 2, dtype=np.uint8)
    )
    skriv_geotiff(ruta_mapp / "mark.tif", mz, x_min=x_min, y_max=y_max, pixelstorlek=pixel_m)
    skriv_geotiff(
        ruta_mapp / "osakerhet.tif",
        np.full((rader, kol), 0.05, dtype=np.float32),
        x_min=x_min,
        y_max=y_max,
        pixelstorlek=pixel_m,
    )
    skriv_geotiff(
        ruta_mapp / "markslag.tif",
        ms,
        x_min=x_min,
        y_max=y_max,
        pixelstorlek=pixel_m,
    )
    if recipient_mask is not None:
        skriv_geotiff(
            ruta_mapp / "recipient.tif",
            np.asarray(recipient_mask, dtype=np.uint8),
            x_min=x_min,
            y_max=y_max,
            pixelstorlek=pixel_m,
        )
    (ruta_mapp / "recept.json").write_text('{"ruta_id": "r0"}\n', encoding="utf-8")
    if byggnader:
        skriv_geotiff(ruta_mapp / "terrang.tif", mz, x_min=x_min, y_max=y_max, pixelstorlek=pixel_m)
        skriv_byggnader_gpkg(
            ruta_mapp / "byggnader.gpkg",
            byggnader,
            (x_min, y_max - rader * pixel_m, x_min + kol * pixel_m, y_max),
        )

    fraga_fil = rot / "fragor" / f"fraga-{korning_id}.json"
    fraga_fil.parent.mkdir(parents=True, exist_ok=True)
    fraga_scenarier: dict[str, Any] = {"fore": {"bas": str(ruta_mapp)}}
    if djup_efter is not None:
        fraga_scenarier["efter"] = {"bas": str(ruta_mapp)}
    fraga_fil.write_text(
        json.dumps(
            {
                "kontrakt": "K20/v1",
                "fraga_id": f"fraga-{korning_id}",
                "beskrivning": "Syntetiskt tröskeltest",
                "scenarier": fraga_scenarier,
                "analyser": [
                    {
                        "id": "skyfall",
                        "losare": "vatten.2d" if hastighet_fore is not None else "vatten.statisk_fyllning",
                        "parametrar": {"regn_mm": 68.0},
                    }
                ],
                "jamforelser": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    fraga_obj = las_fraga(fraga_fil)
    cache = ResultatCache(rot / "cache")
    nyckel_per_scen = {
        sid: materialisera_scenario(spec, cache).nyckel
        for sid, spec in fraga_obj.scenarier.items()
    }

    kmapp = rot / "korningar" / korning_id
    utmapp = kmapp / "resultat"
    jobb_lista: list[dict[str, Any]] = []
    scenarier: dict[str, Any] = {}

    def _skriv_scen(
        sid: str,
        djup: np.ndarray[Any, Any],
        hast: np.ndarray[Any, Any] | None = None,
        fara_arr: np.ndarray[Any, Any] | None = None,
    ) -> None:
        jmapp = utmapp / "skyfall" / sid / "r0"
        jmapp.mkdir(parents=True, exist_ok=True)
        skriv_geotiff(
            jmapp / "max_djup.tif",
            djup.astype(np.float32),
            x_min=x_min,
            y_max=y_max,
            pixelstorlek=pixel_m,
        )
        utdata: list[dict[str, Any]] = [{"roll": "max_djup", "fil": "max_djup.tif", "sha256": "0" * 64}]
        if hast is not None:
            skriv_geotiff(
                jmapp / "hastighet.tif",
                hast.astype(np.float32),
                x_min=x_min,
                y_max=y_max,
                pixelstorlek=pixel_m,
            )
            utdata.append({"roll": "hastighet", "fil": "hastighet.tif", "sha256": "1" * 64})
        if fara_arr is not None:
            skriv_geotiff(
                jmapp / "fara.tif",
                fara_arr.astype(np.float32),
                x_min=x_min,
                y_max=y_max,
                pixelstorlek=pixel_m,
            )
            utdata.append({"roll": "fara", "fil": "fara.tif", "sha256": "2" * 64})
        (jmapp / "run.json").write_text(
            json.dumps(
                {
                    "kontrakt": "K0/v1",
                    "modul": "vatten.2d" if hast is not None else "vatten.statisk_fyllning",
                    "parametrar": {"regn_mm": 68.0},
                    "indata": [],
                    "utdata": utdata,
                    "matvarden": {"max_djup_m": float(np.nanmax(djup))},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        jobb_lista.append(
            {
                "analys": "skyfall",
                "scenario": sid,
                "ruta": "r0",
                "losare": "vatten.2d" if hast is not None else "vatten.statisk_fyllning",
                "version": "1",
                "mapp": str(jmapp.relative_to(utmapp)),
                "fran_cache": False,
                "kortid_s": 0.1,
                "matvarden": {"max_djup_m": float(np.nanmax(djup))},
                "varningar": [],
            }
        )
        scenarier[sid] = {
            "nyckel": nyckel_per_scen[sid],
            "rutor": [{"ruta_id": "r0", "mapp": str(ruta_mapp)}],
        }

    _skriv_scen("fore", djup_fore, hast=hastighet_fore, fara_arr=fara_fore)
    if djup_efter is not None:
        _skriv_scen("efter", djup_efter)

    (utmapp / "sammanstallning.json").write_text(
        json.dumps(
            {
                "kontrakt": "K20-resultat/v1",
                "fraga_id": f"fraga-{korning_id}",
                "beskrivning": "Syntetiskt tröskeltest",
                "sammanfattning": "ok",
                "scenarier": scenarier,
                "jobb": jobb_lista,
                "jamforelser": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (kmapp / "korning.json").write_text(
        json.dumps(
            {
                "korning_id": korning_id,
                "ref": f"fraga-{korning_id}",
                "fraga_id": f"fraga-{korning_id}",
                "fraga_fil": str(fraga_fil),
                "projekt_id": projekt_id,
                "status": "klar",
                "skapad": "2026-01-01T00:00:00Z",
                "start": "2026-01-01T00:00:00Z",
                "slut": "2026-01-01T00:00:01Z",
                "fel": None,
                "jobb_totalt": len(jobb_lista),
                "plan_nyckel": "0" * 64,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return kmapp


def _skriv_projekt_json(projektrot: Path, projekt_id: str, poly_ring: list[list[float]]) -> None:
    pmapp = projektrot / projekt_id
    pmapp.mkdir(parents=True, exist_ok=True)
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "projekt_id": projekt_id,
                "register_id": projekt_id,
                "namn": f"Projekt {projekt_id}",
                "avgransning_polygon_3011": {"type": "Polygon", "coordinates": [poly_ring]},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


# ------------------------------------------------------------------ 1. resultatlager: tröskel & varningsmask


def test_vatten_troskel_klasser_och_varningsmask() -> None:
    v = np.array([[0.0, 0.02, 0.15, 0.20, 0.35, 0.70, 1.20]], dtype=np.float32)

    # Klasser vid >= 20 cm: < 0.20 helt transparent, >= 0.20 bevarar 6-stegsskalan.
    bild_k = _rgba(rita_png(v, "vatten", lo=0.0, hi=1.2, min_djup_m=0.20, mask_lage="klasser")[0])
    assert list(bild_k[0, :, 3]) == [0, 0, 0, 255, 255, 255, 255]
    assert tuple(bild_k[0, 3, :3]) == (0x2F, 0x8B, 0xE6)  # 0.20–0.30
    assert tuple(bild_k[0, 4, :3]) == (0x1A, 0x52, 0xB8)  # 0.30–0.50
    assert tuple(bild_k[0, 5, :3]) == (0x18, 0x2B, 0x7A)  # 0.50–1.00
    assert tuple(bild_k[0, 6, :3]) == (0x3B, 0x13, 0x63)  # > 1.00

    # Varningsmask vid >= 20 cm: #b4462b med alfa 191 över tröskel, transparent under.
    bild_v = _rgba(rita_bild(v, "vatten", lo=0.0, hi=1.2, min_djup_m=0.20, mask_lage="varningsmask").png)
    assert list(bild_v[0, :, 3]) == [0, 0, 0, VATTEN_VARNINGSMASK_ALFA, VATTEN_VARNINGSMASK_ALFA, VATTEN_VARNINGSMASK_ALFA, VATTEN_VARNINGSMASK_ALFA]
    for kol in (3, 4, 5, 6):
        assert tuple(bild_v[0, kol, :3]) == (0xB4, 0x46, 0x2B)

    # Teckenförklaring i båda lägen
    tf_k = teckenforklaring("vatten", 0.0, 1.2, min_djup_m=0.20, mask_lage="klasser")
    assert tf_k["typ"] == "klasser"
    assert [k["fran"] for k in tf_k["klasser"]] == [0.2, 0.3, 0.5, 1.0]

    tf_mellan = teckenforklaring("vatten", 0.0, 1.2, min_djup_m=0.15, mask_lage="klasser")
    assert tf_mellan["klasser"][0]["fran"] == pytest.approx(0.15)
    assert tf_mellan["klasser"][0]["farg"] == "#7ec4f8"

    tf_v = teckenforklaring("vatten", 0.0, 1.2, min_djup_m=0.20, mask_lage="varningsmask")
    assert tf_v["typ"] == "klasser"
    assert tf_v["mask_lage"] == "varningsmask"
    assert tf_v["klasser"] == [
        {"fran": 0.2, "farg": VATTEN_VARNINGSMASK_FARG, "etikett": "≥ 0,20 m · varningsmask"}
    ]

    # Strikt validering (inga tysta fel)
    for fel_djup in (0.01, 5.01, float("nan"), float("inf"), True):
        with pytest.raises(LagerFel):
            rita_png(v, "vatten", lo=0.0, hi=1.0, min_djup_m=fel_djup)  # type: ignore[arg-type]
    with pytest.raises(LagerFel):
        rita_png(v, "vatten", lo=0.0, hi=1.0, min_djup_m=0.20, mask_lage="ogiltigt")


# ------------------------------------------------------------------ 2. Sann tidssammanfallande fara.tif


def test_fara_mosaik_och_fragor_foredrar_sann_fara_tif(tmp_path: Path) -> None:
    utb = Utbredning(1000.0, 2000.0, 1004.0, 2004.0)
    djup = np.full((4, 4), 1.0, dtype=np.float32)
    hast = np.full((4, 4), 2.0, dtype=np.float32)
    # Tidssammanfallande max_t(h·v) = 0.65 (lägre än max(h)*max(v) = 2.0)
    fara_sann = np.full((4, 4), 0.65, dtype=np.float32)

    m_sann = fara_mosaik(Mosaik(djup, utb, 1.0), Mosaik(hast, utb, 1.0), fara=Mosaik(fara_sann, utb, 1.0))
    assert np.allclose(m_sann.raster, 0.65)

    m_reserv = fara_mosaik(Mosaik(djup, utb, 1.0), Mosaik(hast, utb, 1.0))
    assert np.allclose(m_reserv.raster, 2.0)

    # Fullt byggflöde i FragaTjanst: med fara.tif -> exakt 0.65, utan fara.tif -> reserv 2.0
    _skapa_syntetisk_korning(
        tmp_path,
        korning_id="k-fara-sann",
        projekt_id=None,
        djup_fore=djup,
        hastighet_fore=hast,
        fara_fore=fara_sann,
        y_max=2004.0,
    )
    _skapa_syntetisk_korning(
        tmp_path,
        korning_id="k-fara-reserv",
        projekt_id=None,
        djup_fore=djup,
        hastighet_fore=hast,
        fara_fore=None,
        y_max=2004.0,
    )
    ft = FragaTjanst(
        rot=tmp_path,
        fragemappar=[tmp_path / "fragor"],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
    )

    res_sann = ft.resultat("k-fara-sann")
    fara_lager = next(la for la in res_sann["lager"] if la["roll"] == "fara")
    raster_sann = ft.lager_raster("k-fara-sann", fara_lager["id"])["raster"]
    assert np.allclose(raster_sann, 0.65)

    res_reserv = ft.resultat("k-fara-reserv")
    fara_reserv = next(la for la in res_reserv["lager"] if la["roll"] == "fara")
    raster_reserv = ft.lager_raster("k-fara-reserv", fara_reserv["id"])["raster"]
    assert np.allclose(raster_reserv, 2.0)


# ------------------------------------------------------------------ 3. /api/analys/troskel & /bild + artefaktvarning


def test_troskel_endpoint_exakta_m2_byggnader_cache_och_schaktvarning(tmp_path: Path) -> None:
    # 10x10 rutnät (1 m/pixel), x=[1000,1010], y=[2000,2010]
    # Projektpolygon: västra halvan x=[1000, 1005], y=[2000, 2010] (50 celler = 50 m²)
    djup = np.zeros((10, 10), dtype=np.float32)
    # Inne i projektet (kol 0..4):
    djup[1, 1] = 0.05  # < 0.20 m
    djup[2, 1] = 0.25  # >= 0.20 m, granne till byggnad B1 (x=[1002,1004], y=[2007,2009])
    djup[3, 1] = 0.35  # >= 0.20 m
    djup[5, 1] = 0.60  # >= 0.50 m, y=[2004,2005] -> 2 m från både B1 (y>=2007) och B2 (y<=2002)
    # Under tak (byggnad B1 täcker rad 1..2, kol 2..3): ska maskas bort som tak!
    djup[1:3, 2:4] = 0.90
    # Utanför projektet (kol 5..9):
    djup[5, 8] = 0.80  # >= 0.50 m

    markslag = np.full((10, 10), 2, dtype=np.uint8)
    markslag[1:3, 2:4] = 9  # MARKSLAG_BYGGNAD -> 4 takceller inne i projektet (markyta = 46 m²)

    # Byggnad B1: x=[1002,1004], y=[2007,2009] -> rad 1..2, kol 2..3 (inom 1 m från cell [2,1] på x=1001.5, y=2007.5)
    # Byggnad B2: x=[1002,1004], y=[2000.5,2002] -> långt bort (> 3 m från vatten)
    byggnader = [
        ByggnadsPost(
            byggnad_id="B1",
            polygon=((1002.0, 2007.0), (1004.0, 2007.0), (1004.0, 2009.0), (1002.0, 2009.0)),
            takhojd_rh2000=22.0,
            markhojd_rh2000=10.0,
            hojd_m=12.0,
            kalla="test",
        ),
        ByggnadsPost(
            byggnad_id="B2",
            polygon=((1002.0, 2000.5), (1004.0, 2000.5), (1004.0, 2002.0), (1002.0, 2002.0)),
            takhojd_rh2000=22.0,
            markhojd_rh2000=10.0,
            hojd_m=12.0,
            kalla="test",
        ),
    ]

    _skapa_syntetisk_korning(
        tmp_path,
        korning_id="k-troskel-1",
        projekt_id="proj-a",
        djup_fore=djup,
        markslag=markslag,
        byggnader=byggnader,
    )
    projektrot = tmp_path / "projekt"
    _skriv_projekt_json(
        projektrot,
        "proj-a",
        [[1000.0, 2000.0], [1005.0, 2000.0], [1005.0, 2010.0], [1000.0, 2010.0], [1000.0, 2000.0]],
    )
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.projektrot = projektrot

    # >= 20 cm, klasser
    st, _, body = app.hantera_forfragan(
        "GET",
        "/api/analys/troskel?projekt=proj-a&korning_id=k-troskel-1&scenario=fore&min_djup_m=0.20&mask_lage=klasser",
        b"",
    )
    assert st == 200
    d = json.loads(body)
    assert d["format"] == "floden-troskel/v1"
    assert d["har_projektpolygon"] is True
    assert d["min_djup_m"] == pytest.approx(0.20)
    assert d["mask_lage"] == "klasser"
    # Projektet: 46 markceller (50 - 4 tak), varav 3 celler >= 0.20 m ([2,1]=0.25, [3,1]=0.35, [4,1]=0.60)
    assert d["projektomrade"]["yta_m2"] == pytest.approx(3.0)
    assert d["projektomrade"]["markyta_totalt_m2"] == pytest.approx(46.0)
    assert d["projektomrade"]["andel_markyta_pct"] == pytest.approx(round(100.0 * 3.0 / 46.0, 2))
    assert d["projektomrade"]["max_djup_m"] == pytest.approx(0.60)
    assert d["projektomrade"]["antal_byggnader_inom_1m"] == 1
    assert d["projektomrade"]["byggnad_ids"] == ["B1"]
    # Hela området: 96 markceller (100 - 4 tak), varav 4 celler >= 0.20 m (3 i proj + [5,8]=0.80)
    assert d["hela_omradet"]["yta_m2"] == pytest.approx(4.0)
    assert d["hela_omradet"]["max_djup_m"] == pytest.approx(0.80)
    assert d["schakt_artefakt_varning"] is None

    # PNG-endpointen returnerar cachad bild med rätt Content-Type och pixlar
    st_b, hdr_b, png_b = app.hantera_forfragan("GET", d["bild_url"], b"")
    assert st_b == 200
    assert hdr_b["Content-Type"] == "image/png"
    arr = _rgba(png_b)
    assert arr.shape == (10, 10, 4)
    assert arr[1, 1, 3] == 0  # 0.05 m dold vid >= 20 cm
    assert arr[1, 2, 3] == 0  # tak dold
    assert arr[2, 1, 3] == 255  # 0.25 m synlig
    assert (tmp_path / "korningar" / "k-troskel-1" / "webb" / "troskel" / "fore_200mm_klasser.png").is_file()

    # Varningsmask vid >= 50 cm: bara [4,1] (0.60 m) i projektet och [5,8] (0.80 m) utanför
    st_v, _, body_v = app.hantera_forfragan(
        "GET",
        "/api/analys/troskel?projekt=proj-a&korning_id=k-troskel-1&scenario=fore&min_djup_m=0.50&mask_lage=varningsmask",
        b"",
    )
    assert st_v == 200
    dv = json.loads(body_v)
    assert dv["projektomrade"]["yta_m2"] == pytest.approx(1.0)
    assert dv["projektomrade"]["antal_byggnader_inom_1m"] == 0
    assert dv["hela_omradet"]["yta_m2"] == pytest.approx(2.0)
    st_vb, _, png_vb = app.hantera_forfragan("GET", dv["bild_url"], b"")
    assert st_vb == 200
    arr_v = _rgba(png_vb)
    assert tuple(arr_v[5, 1]) == (0xB4, 0x46, 0x2B, VATTEN_VARNINGSMASK_ALFA)
    assert arr_v[2, 1, 3] == 0

    # Felhantering: ogiltiga parametrar -> 400, saknat efter-scenario -> 404, fel projekt -> 404
    for bad_q in (
        "/api/analys/troskel",
        "/api/analys/troskel?korning_id=k-troskel-1&min_djup_m=0.01",
        "/api/analys/troskel?korning_id=k-troskel-1&min_djup_m=6.0",
        "/api/analys/troskel?korning_id=k-troskel-1&min_djup_m=abc",
        "/api/analys/troskel?korning_id=k-troskel-1&mask_lage=fel",
        "/api/analys/troskel?korning_id=k-troskel-1&scenario=fel",
    ):
        assert app.hantera_forfragan("GET", bad_q, b"")[0] == 400, bad_q
    assert app.hantera_forfragan("GET", "/api/analys/troskel?korning_id=k-troskel-1&scenario=efter", b"")[0] == 404
    assert app.hantera_forfragan("GET", "/api/analys/troskel?projekt=fel-proj&korning_id=k-troskel-1", b"")[0] == 404

    # Schaktartefaktvarning när djupaste cellen ligger vid mark_z < -1.0 m RH 2000
    mark_schakt = np.full((10, 10), 10.0, dtype=np.float32)
    mark_schakt[5, 1] = -2.5
    _skapa_syntetisk_korning(
        tmp_path,
        korning_id="k-troskel-schakt",
        projekt_id="proj-a",
        djup_fore=djup,
        mark_z=mark_schakt,
        markslag=markslag,
    )
    st_s, _, body_s = app.hantera_forfragan(
        "GET",
        "/api/analys/troskel?projekt=proj-a&korning_id=k-troskel-schakt&scenario=fore&min_djup_m=0.20",
        b"",
    )
    assert st_s == 200
    ds = json.loads(body_s)
    assert ds["schakt_artefakt_varning"] is not None
    assert "−1,0 m" in ds["schakt_artefakt_varning"]
    assert "−2,50" in ds["schakt_artefakt_varning"]

    # Känd vattenyta (markslag == 8, t.ex. älv/kanal/hav) med botten under -1,0 m ska INTE flaggas som schaktartefakt
    djup_alv = np.zeros((10, 10), dtype=np.float32)
    djup_alv[5, 1] = 4.20
    mark_alv = np.full((10, 10), 10.0, dtype=np.float32)
    mark_alv[5, 1] = -4.0
    markslag_alv = np.full((10, 10), 2, dtype=np.uint8)
    markslag_alv[5, 1] = 8  # MARKSLAG_VATTEN
    _skapa_syntetisk_korning(
        tmp_path,
        korning_id="k-troskel-alv",
        projekt_id="proj-a",
        djup_fore=djup_alv,
        mark_z=mark_alv,
        markslag=markslag_alv,
    )
    st_alv, _, body_alv = app.hantera_forfragan(
        "GET",
        "/api/analys/troskel?projekt=proj-a&korning_id=k-troskel-alv&scenario=fore&min_djup_m=0.20",
        b"",
    )
    assert st_alv == 200
    d_alv = json.loads(body_alv)
    assert d_alv["schakt_artefakt_varning"] is None


# ------------------------------------------------------------------ 4. RBAC & IDOR på /api/analys/troskel


def test_troskel_rbac_och_idor_skydd(miljo: Miljo, tmp_path: Path) -> None:
    org = miljo.register.skapa_organisation("Testkommun")
    super_id = miljo.register.forbered_konto("super@example.test")
    miljo.register.ge_superadmin(super_id)
    anna_id = miljo.register.forbered_konto("anna@example.test")
    bo_id = miljo.register.forbered_konto("bo@example.test")
    miljo.register.lagg_till_medlem(anna_id, org, None, "test")
    miljo.register.lagg_till_medlem(bo_id, org, None, "test")
    proj_a = miljo.register.skapa_projekt(org, "Projekt A")
    proj_b = miljo.register.skapa_projekt(org, "Projekt B")
    # Anna är läsare i proj_a men har ingen roll i proj_b; Bo äger proj_b men har ingen roll i proj_a.
    miljo.register.ge_projektroll(super_id, anna_id, proj_a, "lasare")
    miljo.register.ge_projektroll(super_id, bo_id, proj_b, "agare")

    djup = np.full((6, 6), 0.30, dtype=np.float32)
    _skapa_syntetisk_korning(tmp_path, korning_id="k-pa", projekt_id=proj_a, djup_fore=djup, y_max=2006.0)
    _skapa_syntetisk_korning(tmp_path, korning_id="k-pb", projekt_id=proj_b, djup_fore=djup, y_max=2006.0)

    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
        konto=miljo.adapter,
    )
    w_anna = miljo.webblasare()
    assert w_anna.logga_in(miljo.idp, ANNA)[0] == 302
    w_bo = miljo.webblasare()
    assert w_bo.logga_in(miljo.idp, BO)[0] == 302

    def _get(w: Any, url: str) -> tuple[int, bytes]:
        rub = {"Cookie": "; ".join(f"{k}={v}" for k, v in w.kakor.items())} if w is not None else {}
        st, _, kropp = app.hantera_http("GET", url, rub, lambda: b"")
        return st, kropp

    # 1. Oinloggad -> 401 på både JSON och bild
    assert _get(None, f"/api/analys/troskel?projekt={proj_a}&korning_id=k-pa")[0] == 401
    assert _get(None, f"/api/analys/troskel/bild?projekt={proj_a}&korning_id=k-pa")[0] == 401

    # 2. Anna har läsroll i proj_a -> 200 på både JSON och bild
    st_ok, kropp_ok = _get(w_anna, f"/api/analys/troskel?projekt={proj_a}&korning_id=k-pa&min_djup_m=0.20")
    assert st_ok == 200
    assert _get(w_anna, json.loads(kropp_ok)["bild_url"])[0] == 200

    # 3. Anna försöker nå proj_b med ?projekt=proj_b -> 403
    assert _get(w_anna, f"/api/analys/troskel?projekt={proj_b}&korning_id=k-pb")[0] == 403
    assert _get(w_anna, f"/api/analys/troskel/bild?projekt={proj_b}&korning_id=k-pb")[0] == 403

    # 4. IDOR: Anna skickar sitt eget projekt men Bo:s korning_id -> 404 (ingen enumerering!)
    assert _get(w_anna, f"/api/analys/troskel?projekt={proj_a}&korning_id=k-pb")[0] == 404
    assert _get(w_anna, f"/api/analys/troskel/bild?projekt={proj_a}&korning_id=k-pb")[0] == 404

    # 5. IDOR utan ?projekt: Anna skickar bara Bo:s korning_id -> 404
    assert _get(w_anna, "/api/analys/troskel?korning_id=k-pb")[0] == 404
    assert _get(w_anna, "/api/analys/troskel/bild?korning_id=k-pb")[0] == 404

    # 6. Bo når sin egen körning i proj_b -> 200
    assert _get(w_bo, f"/api/analys/troskel?projekt={proj_b}&korning_id=k-pb")[0] == 200


# ------------------------------------------------------------------ 5. Förlustförval i kartverktyg.py


def test_forlustprofiler_validering_och_losning() -> None:
    assert _forlust_profil(None) is None
    assert _forlust_profil("konservativ") == FORLUST_PROFIL_KONSERVATIV
    assert _forlust_profil("p110_schablon") == FORLUST_PROFIL_P110
    assert _forlust_profil("smhi_lik") == FORLUST_PROFIL_SMHI
    assert _forlust_profil("eget") == FORLUST_PROFIL_EGET
    with pytest.raises(FlodenWebbFel) as exc_p:
        _forlust_profil("okand")
    assert exc_p.value.status_kod == 400

    assert _infiltration(None) is None
    assert _infiltration({"jordart": "sand", "initial_mm": 4.0, "hog_markfukt": True, "tjale": False}) == {
        "jordart": "sand",
        "initial_mm": 4.0,
        "hog_markfukt": True,
        "tjale": False,
    }
    for bad_inf in (
        {"jordart": "granit"},
        {"jordart": "moran", "initial_mm": -1.0},
        {"jordart": "moran", "initial_mm": 150.0},
        {"jordart": "moran", "initial_mm": float("nan")},
        {"jordart": "moran", "okand": 1},
    ):
        with pytest.raises(FlodenWebbFel) as exc_i:
            _infiltration(bad_inf)
        assert exc_i.value.status_kod == 400

    # P110 schablon: graf får 20 mm/h och ingen infiltration; 2D får 20 mm/h + morän/2 mm infiltration
    assert _los_forluster("vatten.statisk_fyllning", None, FORLUST_PROFIL_P110, None) == (20.0, None)
    avt_p110_2d, inf_p110_2d = _los_forluster("vatten.2d", None, FORLUST_PROFIL_P110, None)
    assert avt_p110_2d == pytest.approx(20.0)
    assert inf_p110_2d == {"jordart": "moran", "initial_mm": 2.0, "hog_markfukt": False, "tjale": False}

    # SMHI-lik: graf får 18 mm/h; 2D får 0 mm/h + 18 mm initialt/morän
    assert _los_forluster("vatten.statisk_fyllning", None, FORLUST_PROFIL_SMHI, None) == (18.0, None)
    avt_smhi_2d, inf_smhi_2d = _los_forluster("vatten.2d", None, FORLUST_PROFIL_SMHI, None)
    assert avt_smhi_2d == pytest.approx(0.0)
    assert inf_smhi_2d == {"jordart": "moran", "initial_mm": 18.0, "hog_markfukt": False, "tjale": False}

    # Konservativ: oförändrat förval (0 / None)
    assert _los_forluster("vatten.statisk_fyllning", None, FORLUST_PROFIL_KONSERVATIV, None) == (None, None)
    assert _los_forluster("vatten.2d", None, FORLUST_PROFIL_KONSERVATIV, None) == (None, None)

    # Eget: vidarebefordrar användarens avtappning och 2D-infiltration
    egen_inf = {"jordart": "sand", "initial_mm": 5.0, "hog_markfukt": False, "tjale": False}
    assert _los_forluster("vatten.statisk_fyllning", 12.0, FORLUST_PROFIL_EGET, egen_inf) == (12.0, None)
    assert _los_forluster("vatten.2d", 12.0, FORLUST_PROFIL_EGET, egen_inf) == (12.0, egen_inf)


# ------------------------------------------------------------------ 6. bredd_klass i analysvektor.py


def test_flodesvag_bredd_klass_granser_och_geojson() -> None:
    assert flodesvag_bredd_klass(500.0) == 1
    assert flodesvag_bredd_klass(2499.9) == 1
    assert flodesvag_bredd_klass(2500.0) == 2
    assert flodesvag_bredd_klass(10000.0) == 2
    assert flodesvag_bredd_klass(10000.1) == 3
    assert flodesvag_bredd_klass(50000.0) == 3

    strackor = [
        Stracka(
            id=1,
            koordinater=((1000.0, 2000.0), (1010.0, 2000.0)),
            tillrinning_m2=800.0,
            ordning=1,
            langd_m=10.0,
            lutning=0.02,
            typ="markstrak",
        ),
        Stracka(
            id=2,
            koordinater=((1010.0, 2000.0), (1020.0, 2000.0)),
            tillrinning_m2=4500.0,
            ordning=2,
            langd_m=10.0,
            lutning=0.015,
            typ="rannsten",
        ),
        Stracka(
            id=3,
            koordinater=((1020.0, 2000.0), (1030.0, 2000.0)),
            tillrinning_m2=18000.0,
            ordning=3,
            langd_m=10.0,
            lutning=0.01,
            typ="markstrak",
        ),
    ]
    res = flodesvagar_fran_strackor(strackor, min_yta_m2=500.0)
    klasser = [f["properties"]["bredd_klass"] for f in res["features"]]
    assert klasser == [1, 2, 3]


# ------------------------------------------------------------------ 7. skyfall_troskel_m i rapportjobb


def test_rapportjobb_tolkar_och_vidarebefordrar_skyfall_troskel_bakatkompatibelt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _tolka_skyfall_troskel({}, "skyfall") is None
    assert _tolka_skyfall_troskel({"skyfall_troskel_m": 0.2}, "skyfall") == pytest.approx(0.2)
    assert _tolka_skyfall_troskel({"installningar": {"skyfall_troskel_m": 0.35}}, "skyfall") == pytest.approx(0.35)
    assert _tolka_skyfall_troskel(
        {"skyfall_troskel_m": 0.2, "installningar": {"skyfall_troskel_m": 0.2}}, "skyfall"
    ) == pytest.approx(0.2)

    # Ogiltiga indata -> 400 (inklusive skydd mot godtyckliga fält som `logotyp` i installningar!)
    for bad_d, amne in (
        ({"skyfall_troskel_m": 0.2}, "dagsljus"),
        ({"skyfall_troskel_m": 0.01}, "skyfall"),
        ({"skyfall_troskel_m": 5.5}, "skyfall"),
        ({"skyfall_troskel_m": math.nan}, "skyfall"),
        ({"skyfall_troskel_m": True}, "skyfall"),
        ({"installningar": {"logotyp": "/etc/passwd"}}, "skyfall"),
        ({"skyfall_troskel_m": 0.2, "installningar": {"skyfall_troskel_m": 0.3}}, "skyfall"),
    ):
        with pytest.raises(FlodenWebbFel) as exc:
            _tolka_skyfall_troskel(bad_d, amne)
        assert exc.value.status_kod == 400

    # Verifiera att _kor_inre skickar installningar={"skyfall_troskel_m": 0.2} när RapportInstallningar stöder det,
    # och utelämnar (installningar=None) före merge när fältet ännu saknas!
    import rapport.installningar as r_inst

    @dataclass(frozen=True)
    class _AldreInst:
        pass

    @dataclass(frozen=True)
    class _FramtidaInst:
        skyfall_troskel_m: float | None = None

    mottagna: list[Any] = []

    class _FakeRt:
        def skapa(self, **kwargs: Any) -> Any:
            mottagna.append(kwargs.get("installningar"))

            class _R:
                rapport_id = "r-test"

            return _R()

        def lagg_till_pastaende(self, *args: Any, **kwargs: Any) -> None:
            return None

        def kontrollera(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"godkand": False, "punkter": []}

    from webb.rapportjobb import RapportJobbTjanst

    app_dummy = type("_App", (), {"rapportmapp": Path("/tmp/floden-dummy-rp")})()
    tjanst = RapportJobbTjanst(app_dummy)  # type: ignore[arg-type]
    tjanst._rt = _FakeRt()  # type: ignore[assignment]  # noqa: SLF001
    monkeypatch.setattr(tjanst, "_satt", lambda *a, **k: {})
    import rapport.webbflode as r_wf

    monkeypatch.setattr(r_wf, "pastaenden_for", lambda *a, **k: [])

    post = {
        "jobb_id": "j-000000000001",
        "projekt": "demo",
        "amne": "skyfall",
        "korning_id": "k-1",
        "bestallning_id": "b-1",
        "skyfall_troskel_m": 0.2,
    }
    # 1. Utan fältet i RapportInstallningar (före merge): installningar=None (kraschar inte!)
    monkeypatch.setattr(r_inst, "RapportInstallningar", _AldreInst)
    monkeypatch.setattr(
        r_inst,
        "NYCKLAR",
        tuple(k for k in r_inst.NYCKLAR if k != "skyfall_troskel_m"),
    )
    tjanst._kor_inre(post)  # noqa: SLF001
    assert mottagna[-1] is None

    # 2. Med fältet i RapportInstallningar (efter merge): installningar={"skyfall_troskel_m": 0.2}
    monkeypatch.setattr(r_inst, "RapportInstallningar", _FramtidaInst)
    monkeypatch.setattr(
        r_inst,
        "NYCKLAR",
        tuple(dict.fromkeys((*r_inst.NYCKLAR, "skyfall_troskel_m"))),
    )
    tjanst._kor_inre(post)  # noqa: SLF001
    assert mottagna[-1] == {"skyfall_troskel_m": 0.2}
    tjanst.stang(vanta=False)


def test_troskel_analys_och_marksiffror_exkluderar_vatten_och_recipient(tmp_path: Path) -> None:
    """`troskel_analys`, PNG och `marksiffror` för `vatten.*` exkluderar `markslag == 8 | recipient.tif`."""
    hojd, bredd = 10, 10
    djup_fore = np.zeros((hojd, bredd), dtype=np.float32)
    djup_fore[:3, :] = 3.30  # hamnbassäng (30 celler)
    djup_fore[3:5, 4:6] = 2.50  # brosektion över recipient där markslag råkar vara 2 (4 celler)
    djup_fore[7, 7] = 0.05  # torr mark under 20 cm-tröskel

    djup_efter = djup_fore.copy()
    djup_efter[:3, :] = 4.30  # muddring +1,00 m i hamnbassäng
    djup_efter[3:5, 4:6] = 3.10  # +0,60 m under bro i recipient

    markslag = np.full((hojd, bredd), 2, dtype=np.uint8)
    markslag[:3, :] = 8  # MARKSLAG_VATTEN

    kmapp = _skapa_syntetisk_korning(
        tmp_path,
        korning_id="k-kust-webb",
        projekt_id="proj-kust",
        djup_fore=djup_fore,
        djup_efter=djup_efter,
        markslag=markslag,
    )
    ruta_mapp = tmp_path / "bas" / "k-kust-webb" / "rutor" / "r0"
    rec = np.zeros((hojd, bredd), dtype=np.uint8)
    rec[:3, :] = 1
    rec[3:5, 4:6] = 1
    skriv_geotiff(
        ruta_mapp / "recipient.tif",
        rec,
        x_min=1000.0,
        y_max=2010.0,
        pixelstorlek=1.0,
    )

    # Skriv skillnadslager och jämförelsepost i sammanstallning.json & webb/
    webb_dir = kmapp / "webb"
    webb_dir.mkdir(parents=True, exist_ok=True)
    diff = (djup_efter - djup_fore).astype(np.float32)
    np.save(webb_dir / "skillnad.skyfall_max_djup_efter_minus_fore.npy", diff)
    sam_fil = kmapp / "resultat" / "sammanstallning.json"
    sam = json.loads(sam_fil.read_text(encoding="utf-8"))
    sam["jamforelser"] = [
        {
            "namn": "skyfall_max_djup_efter_minus_fore",
            "analys": "skyfall",
            "utdata": "max_djup",
            "fore": "fore",
            "efter": "efter",
            "troskel": 0.01,
            "max_okning": 1.0,
            "max_minskning": 0.0,
            "yta_okning_m2": 34.0,
            "yta_minskning_m2": 0.0,
            "rutor": 1,
        }
    ]
    sam_fil.write_text(json.dumps(sam, ensure_ascii=False), encoding="utf-8")

    projektrot = tmp_path / "projekt"
    _skriv_projekt_json(
        projektrot,
        "proj-kust",
        [[1000.0, 2000.0], [1010.0, 2000.0], [1010.0, 2010.0], [1000.0, 2010.0], [1000.0, 2000.0]],
    )
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.projektrot = projektrot

    tr = app.fragor.troskel_analys("k-kust-webb", scenario="fore", min_djup_m=0.20, projekt="proj-kust")
    assert tr["projektomrade"]["max_djup_m"] == pytest.approx(0.05)
    assert tr["projektomrade"]["yta_m2"] == pytest.approx(0.0)
    assert tr["projektomrade"]["markyta_totalt_m2"] == pytest.approx(66.0)
    assert tr["hela_omradet"]["max_djup_m"] == pytest.approx(0.05)
    assert tr["hela_omradet"]["yta_m2"] == pytest.approx(0.0)

    png_bytes = app.fragor.troskel_bild_png("k-kust-webb", scenario="fore", min_djup_m=0.20)
    rgba = _rgba(png_bytes)
    assert np.all(rgba[:3, :, 3] == 0)
    assert np.all(rgba[3:5, 4:6, 3] == 0)

    lager = {
        "id": "skillnad.skyfall_max_djup_efter_minus_fore",
        "analys": "skyfall",
        "roll": "max_djup",
        "fore": "fore",
        "efter": "efter",
        "pixelstorlek_m": 1.0,
        "utbredning": {"x_min": 1000.0, "y_min": 2000.0, "x_max": 1010.0, "y_max": 2010.0},
    }
    ms = app.fragor.marksiffror("k-kust-webb", lager, 0.01)
    assert ms is not None
    assert ms["max_okning"] == pytest.approx(0.0)
    assert ms["yta_okning_m2"] == pytest.approx(0.0)
    assert ms["max_minskning"] == pytest.approx(0.0)
    assert ms["yta_minskning_m2"] == pytest.approx(0.0)

    # Icke-vattenlager (t.ex. soltimmar) påverkas inte av vattenmasken i marksiffror
    np.save(webb_dir / "skillnad.sol_efter_minus_fore.npy", diff)
    sol_lager = {
        "id": "skillnad.sol_efter_minus_fore",
        "analys": "sol",
        "roll": "soltimmar",
        "fore": "fore",
        "efter": "efter",
        "pixelstorlek_m": 1.0,
        "utbredning": {"x_min": 1000.0, "y_min": 2000.0, "x_max": 1010.0, "y_max": 2010.0},
    }
    ms_sol = app.fragor.marksiffror("k-kust-webb", sol_lager, 0.01)
    assert ms_sol is not None
    assert ms_sol["max_okning"] == pytest.approx(1.0)
    assert ms_sol["yta_okning_m2"] == pytest.approx(34.0)


def test_lager_png_och_omradesstatistik_exkluderar_vatten_och_recipient(tmp_path: Path) -> None:
    """Gap C3 & C4: `lager_png` (bas + skillnad + tak) och `omradesstatistik` exkluderar vatten/recipient men bevarar sol/kontroll."""
    hojd, bredd = 10, 10
    djup_fore = np.zeros((hojd, bredd), dtype=np.float32)
    djup_fore[:3, :] = 3.30  # hamnbassäng (30 celler, markslag == 8)
    djup_fore[3:5, 4:6] = 2.50  # brosektion över recipient (4 celler, recipient == 1)
    djup_fore[8, 8] = 0.25  # riktig vattensamling på torr mark
    djup_fore[6:8, 1:3] = 0.90  # under byggnadstak (4 celler, markslag == 9)

    djup_efter = djup_fore.copy()
    djup_efter[:3, :] = 4.30  # muddring +1,00 m i hamn
    djup_efter[3:5, 4:6] = 3.10  # muddring +0,60 m under bro
    djup_efter[8, 7] = 0.08  # liten verklig ökning på torr mark

    mark_z = np.full((hojd, bredd), 4.0, dtype=np.float32)
    mark_z[9, 9] = np.float32("nan")  # 1 cell osäker data på torr mark -> härleder osaker_data

    markslag = np.full((hojd, bredd), 2, dtype=np.uint8)
    markslag[:3, :] = 8  # MARKSLAG_VATTEN
    markslag[6:8, 1:3] = 9  # MARKSLAG_BYGGNAD

    byggnader = [
        ByggnadsPost(
            byggnad_id="B-kaj",
            polygon=((1001.0, 2002.0), (1003.0, 2002.0), (1003.0, 2004.0), (1001.0, 2004.0)),
            takhojd_rh2000=14.0,
            markhojd_rh2000=4.0,
            hojd_m=10.0,
            kalla="test",
        )
    ]

    rec = np.zeros((hojd, bredd), dtype=np.uint8)
    rec[:3, :] = 1
    rec[3:5, 4:6] = 1

    kmapp = _skapa_syntetisk_korning(
        tmp_path,
        korning_id="k-c3c4-webb",
        projekt_id="proj-c3c4",
        djup_fore=djup_fore,
        djup_efter=djup_efter,
        mark_z=mark_z,
        markslag=markslag,
        recipient_mask=rec,
        byggnader=byggnader,
        hastighet_fore=np.zeros((hojd, bredd), dtype=np.float32),
    )

    utmapp = kmapp / "resultat"
    # Lägg till skillnads-GeoTIFF och ett icke-vattenlager (dagsljus.soltimmar) i samma körning
    jf_namn = "skyfall_max_djup_efter_minus_fore"
    jf_dir = utmapp / "jamforelser" / jf_namn
    jf_dir.mkdir(parents=True, exist_ok=True)
    skriv_geotiff(
        jf_dir / "diff.tif",
        (djup_efter - djup_fore).astype(np.float32),
        x_min=1000.0,
        y_max=2010.0,
        pixelstorlek=1.0,
    )

    sol_dir = utmapp / "sol" / "fore" / "r0"
    sol_dir.mkdir(parents=True, exist_ok=True)
    sol_arr = np.full((hojd, bredd), 6.0, dtype=np.float32)
    sol_arr[:3, :] = 8.5  # höga soltimmar över hamnvatten — ska INTE maskas bort
    skriv_geotiff(
        sol_dir / "soltimmar.tif",
        sol_arr,
        x_min=1000.0,
        y_max=2010.0,
        pixelstorlek=1.0,
    )
    (sol_dir / "run.json").write_text(
        json.dumps(
            {
                "kontrakt": "K0/v1",
                "modul": "dagsljus.soltimmar",
                "parametrar": {},
                "indata": [],
                "utdata": [{"roll": "soltimmar", "fil": "soltimmar.tif", "sha256": "3" * 64}],
                "matvarden": {"medel_soltimmar": 6.0},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    sam_fil = utmapp / "sammanstallning.json"
    sam = json.loads(sam_fil.read_text(encoding="utf-8"))
    sam["jobb"].append(
        {
            "analys": "sol",
            "scenario": "fore",
            "ruta": "r0",
            "losare": "dagsljus.soltimmar",
            "version": "1",
            "mapp": str(sol_dir.relative_to(utmapp)),
            "fran_cache": False,
            "kortid_s": 0.1,
            "matvarden": {},
            "varningar": [],
        }
    )
    sam["jamforelser"] = [
        {
            "namn": jf_namn,
            "analys": "skyfall",
            "utdata": "max_djup",
            "fore": "fore",
            "efter": "efter",
            "troskel": 0.01,
            "max_okning": 1.0,
            "max_minskning": 0.0,
            "yta_okning_m2": 35.0,
            "yta_minskning_m2": 0.0,
            "rutor": 1,
        }
    ]
    sam_fil.write_text(json.dumps(sam, ensure_ascii=False), encoding="utf-8")

    projektrot = tmp_path / "projekt"
    ring = [[1000.0, 2000.0], [1010.0, 2000.0], [1010.0, 2010.0], [1000.0, 2010.0], [1000.0, 2000.0]]
    _skriv_projekt_json(projektrot, "proj-c3c4", ring)
    app = FlodenApiApp(
        testsvit_rot=REPO / "testsvit",
        konfig_fil=REPO / "config.toml",
        fragemappar=[],
        cachemapp=tmp_path / "cache",
        korningsmapp=tmp_path / "korningar",
        kartverktygsmapp=tmp_path / "kartverktyg",
    )
    app.fragor.projektrot = projektrot

    # Gap C4: bas max_djup, .tak.png och skillnad PNG döljer vatten/bro-recipient men visar land
    rgba_fore = _rgba(app.fragor.lager_png("k-c3c4-webb", "skyfall.fore.max_djup"))
    assert np.all(rgba_fore[:3, :, 3] == 0)
    assert np.all(rgba_fore[3:5, 4:6, 3] == 0)
    assert np.all(rgba_fore[6:8, 1:3, 3] == 0)  # tak
    assert rgba_fore[8, 8, 3] == 255  # översvämning på torr mark

    rgba_tak = _rgba(app.fragor.lager_png("k-c3c4-webb", "skyfall.fore.max_djup.tak"))
    assert np.all(rgba_tak[:3, :, 3] == 0)
    assert np.all(rgba_tak[3:5, 4:6, 3] == 0)
    assert np.all(rgba_tak[6:8, 1:3, 3] == 255)  # tak visas i .tak.png

    rgba_diff = _rgba(app.fragor.lager_png("k-c3c4-webb", f"skillnad.{jf_namn}"))
    assert np.all(rgba_diff[:3, :, 3] == 0)
    assert np.all(rgba_diff[3:5, 4:6, 3] == 0)
    assert rgba_diff[8, 7, 3] == 255  # verklig ökning på torr mark

    # Icke-vatten (soltimmar) och kontrollager (osaker_data) lämnas orörda
    rgba_sol = _rgba(app.fragor.lager_png("k-c3c4-webb", "sol.fore.soltimmar"))
    assert np.all(rgba_sol[:3, :, 3] == 255)
    assert np.all(rgba_sol[3:5, 4:6, 3] == 255)

    rgba_osak = _rgba(app.fragor.lager_png("k-c3c4-webb", "skyfall.fore.osaker_data"))
    assert rgba_osak[9, 9, 3] > 0

    # Gap C3: omradesstatistik för bas och skillnad exkluderar hamn & bro-recipient (34 celler)
    st_fore = app.fragor.omradesstatistik("k-c3c4-webb", "skyfall.fore.max_djup", ring)
    assert st_fore["antal_celler_tak_uteslutna"] == 4
    assert st_fore["antal_celler_vatten_uteslutna"] == 34
    assert st_fore["antal_celler_med_varde"] == 62
    assert st_fore["max"] == pytest.approx(0.25)

    st_diff = app.fragor.omradesstatistik("k-c3c4-webb", f"skillnad.{jf_namn}", ring)
    assert st_diff["antal_celler_vatten_uteslutna"] == 34
    assert st_diff["max"] == pytest.approx(0.08, abs=1e-5)
    assert st_diff["yta_okning_m2"] == pytest.approx(1.0)

    # Icke-vatten (soltimmar) i omradesstatistik exkluderar INTE vatten
    st_sol = app.fragor.omradesstatistik("k-c3c4-webb", "sol.fore.soltimmar", ring)
    assert st_sol["antal_celler_vatten_uteslutna"] == 0
    assert st_sol["max"] == pytest.approx(8.5)
    assert st_sol["antal_celler_med_varde"] == 96
    app.stang()
