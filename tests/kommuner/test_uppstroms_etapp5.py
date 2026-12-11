# ruff: noqa: E501
"""Etapp 5: inkoppling av K52-uppströmsförberäkning i `kommuner.projekt` (`_fokus_for_skyfall` och `skriv_fragor`)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from geografi.modell import versionsmapp
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.utredning import las_fraga
from kommuner.konfig import KommunKonfig, tolka_kommun
from kommuner.projekt import _fokus_for_skyfall, _rutor, skriv_fragor
from sankgraf.fyllning import statisk_fyllning
from sankgraf.hierarki import bygg_sankgraf
from sankgraf.uppstroms import forbered, k1_kontrollsummor_for_mapp
from testsvit.k1_io import GeoTransformInfo, las_geotiff, skriv_geotiff

REPO = Path(__file__).resolve().parents[2]


def _liten_goteborg_konfig() -> KommunKonfig:
    with (REPO / "data/kommuner/goteborg.toml").open("rb") as fh:
        d = tomllib.load(fh)
    d["lantmateriet"]["upplosning_m"] = 1.0
    d["lantmateriet"]["kontext_m"] = 10.0
    d["skyfall"]["takvatten"] = False
    return tolka_kommun(d)


def _bygg_syntetisk_k1_geografi(
    tmp: Path, kommun: KommunKonfig
) -> tuple[Path, Path, dict[str, Any], list[tuple[str, tuple[float, float, float, float]]]]:
    """Bygger minimal K1-geografi (80×80 m, 1 m-celler) och dess K52-förberäkning."""
    from kommuner.projekt import _skyfall_regn_m_och_tak

    geo_rot = tmp / "geo"
    k1_mapp = geo_rot / "_lager" / "k1_syntet"
    x0, y0, sida = 100_000.0, 6_400_000.0, 80
    ruta_id = f"mm_{int(x0)}_{int(y0)}"
    rm = k1_mapp / ruta_id
    rm.mkdir(parents=True)

    rr, cc = np.meshgrid(np.arange(sida) + 0.5, np.arange(sida) + 0.5, indexing="ij")
    z = (15.0 - 0.05 * rr + 0.02 * np.abs(cc - 40.0)).astype(np.float32)
    z -= 0.7 * np.clip(1.0 - (np.hypot(rr - 15.0, cc - 40.0) / 5.0) ** 2, 0.0, None)
    z -= 0.8 * np.clip(1.0 - (np.hypot(rr - 42.0, cc - 40.0) / 6.0) ** 2, 0.0, None)
    kw: dict[str, Any] = {"x_min": x0, "y_max": y0 + sida, "pixelstorlek": 1.0}
    skriv_geotiff(rm / "mark.tif", z, **kw)
    skriv_geotiff(rm / "osakerhet.tif", np.full_like(z, 0.02), **kw)
    skriv_geotiff(rm / "markslag.tif", np.ones(z.shape, dtype=np.uint8), **kw)
    (rm / "recept.json").write_text(
        json.dumps({"ruta_id": ruta_id, "overlapp_m": 0.0}) + "\n", encoding="utf-8"
    )

    regn_m, _ = _skyfall_regn_m_och_tak(kommun)
    g_info = GeoTransformInfo(
        bredd=sida, hojd=sida, x_min=x0, y_max=y0 + sida,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )
    graf = bygg_sankgraf(z, np.full_like(z, 0.02), np.ones(z.shape, dtype=np.uint8), g_info, anvand_rust=False)
    res = statisk_fyllning(graf, regn_m)

    ver_mapp = versionsmapp(geo_rot, "gbg-etapp5", "v1")
    forb_mapp = ver_mapp / "forberakningar" / "uppstroms"
    forbered(
        graf, res.nod_niva_rh2000, regn_m, forb_mapp,
        lagrat_m3=res.lagrat_m3, k1_kontrollsummor=k1_kontrollsummor_for_mapp(k1_mapp),
        anvand_rust=False,
    )

    manifest = {
        "kontrakt": "floden-geografi/v1",
        "id": "gbg-etapp5",
        "version": "v1",
        "karna_3011": [x0 + 15.0, y0 + 15.0, x0 + 65.0, y0 + 65.0],
        "gransen_3011": [x0, y0, x0 + sida, y0 + sida],
        "parametrar": {"upplosning_m": 1.0, "ruta_storlek_m": 80.0},
        "lager": {"k1_rutnat": {"sha256": "k1_syntet", "rutor": [ruta_id]}},
        "forberakningar": {"uppstroms": "forberakningar/uppstroms"},
    }
    rutor = [(ruta_id, (x0, y0, x0 + sida, y0 + sida))]
    return geo_rot, k1_mapp, manifest, rutor


def _skriv_projekt_json(
    projekt_mapp: Path, *, x0: float = 100_000.0, y0: float = 6_400_000.0
) -> dict[str, Any]:
    projekt = {
        "kontrakt": "floden-projekt/v1",
        "projekt_id": "etapp5-prov",
        "namn": "Etapp 5 prov",
        "kommun": "goteborg",
        "geografi": "gbg-etapp5@v1",
        "geografi_manifest_sha256": "0" * 64,
        "avgransning_3011": [x0 + 30.0, y0 + 30.0, x0 + 50.0, y0 + 50.0],
        "vatten_ruta_3011": [x0 + 20.0, y0 + 20.0, x0 + 60.0, y0 + 60.0],
    }
    projekt_mapp.mkdir(parents=True, exist_ok=True)
    (projekt_mapp / "projekt.json").write_text(json.dumps(projekt), encoding="utf-8")
    (projekt_mapp / "scenarier.json").write_text(
        json.dumps({"kontrakt": "floden-scenarier/v1", "scenarier": []}), encoding="utf-8"
    )
    return projekt


def test_fokus_for_skyfall_med_och_utan_k52_och_spar_p(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kommun = _liten_goteborg_konfig()
    geo_rot, _, manifest, rutor = _bygg_syntetisk_k1_geografi(tmp_path, kommun)
    projekt = _skriv_projekt_json(tmp_path / "projekt")
    v_ruta = projekt["vatten_ruta_3011"]

    # 1. Utan Spår P aktiverat -> exakt befintligt beteende (ingen ±1 cell).
    monkeypatch.delenv("FLODEN_SPAR_P", raising=False)
    assert _fokus_for_skyfall(rutor, projekt, kommun, manifest, geo_rot=geo_rot) == v_ruta

    # 2. Spår P aktivt via `spar_p=True` eller `konfig` -> [x0 - px, y0 - px, x1 + px, y1 + px].
    fokus_p = _fokus_for_skyfall(rutor, projekt, kommun, manifest, geo_rot=geo_rot, spar_p=True)
    assert fokus_p == [v_ruta[0] - 1.0, v_ruta[1] - 1.0, v_ruta[2] + 1.0, v_ruta[3] + 1.0]

    fokus_konfig = _fokus_for_skyfall(
        rutor, projekt, kommun, manifest, geo_rot=geo_rot, konfig={"uppstroms": {"aktiv": True}}
    )
    assert fokus_konfig == fokus_p

    # 3. Spår P aktivt men ingen förberäkning -> exakt befintligt beteende.
    manifest_utan = dict(manifest)
    manifest_utan["forberakningar"] = {}
    geo_tom = tmp_path / "tom_geo"
    assert _fokus_for_skyfall(rutor, projekt, kommun, manifest_utan, geo_rot=geo_tom, spar_p=True) == v_ruta

    # 4. Upptäckt via standardmappen `<ver_mapp>/forberakningar/uppstroms` även utan fält i manifestet.
    fokus_auto = _fokus_for_skyfall(
        rutor, projekt, kommun, manifest_utan, geo_rot=geo_rot, spar_p=True
    )
    assert fokus_auto == fokus_p

    # 5. Ogiltig K52 (t.ex. fel cellstorlek) -> faller tillbaka säkert till befintligt beteende.
    manifest_fel_px = dict(manifest)
    manifest_fel_px["parametrar"] = {"upplosning_m": 2.0, "ruta_storlek_m": 80.0}
    assert _fokus_for_skyfall(rutor, projekt, kommun, manifest_fel_px, geo_rot=geo_rot, spar_p=True) == v_ruta


def test_skriv_fragor_etapp5_genererar_korbar_skyfallsfraga(tmp_path: Path) -> None:
    kommun = _liten_goteborg_konfig()
    geo_rot, k1_mapp, manifest, _ = _bygg_syntetisk_k1_geografi(tmp_path, kommun)
    pmapp = tmp_path / "projekt"
    projekt = _skriv_projekt_json(pmapp)
    v_ruta = projekt["vatten_ruta_3011"]

    # Utan Spår P: inga `uppstroms_*`-parametrar.
    skriv_fragor(pmapp, kommun, geo_rot, manifest, k1_mapp=k1_mapp, spar_p=False)
    skyfall_av = tomllib.loads((pmapp / "fragor" / "skyfall.toml").read_text(encoding="utf-8"))
    an_av = skyfall_av["analyser"][0]
    assert an_av["fokus"] == v_ruta
    assert "uppstroms_forberakning" not in an_av["parametrar"]

    # Med Spår P + giltig K52: sätter `uppstroms_forberakning`, `uppstroms_projektruta`,
    # fokus +1 cell, och utelämnar `persistens_faktor`. Körs rent via `kor_utredning`.
    skriv_fragor(
        pmapp, kommun, geo_rot, manifest, k1_mapp=k1_mapp, konfig={"uppstroms": {"aktiv": True}}
    )
    skyfall_pa = tomllib.loads((pmapp / "fragor" / "skyfall.toml").read_text(encoding="utf-8"))
    an_pa = skyfall_pa["analyser"][0]
    assert an_pa["fokus"] == [v_ruta[0] - 1.0, v_ruta[1] - 1.0, v_ruta[2] + 1.0, v_ruta[3] + 1.0]
    assert an_pa["parametrar"]["uppstroms_projektruta"] == v_ruta
    assert Path(an_pa["parametrar"]["uppstroms_forberakning"]).is_dir()
    assert "persistens_faktor" not in an_pa["parametrar"]

    fraga = las_fraga(pmapp / "fragor" / "skyfall.toml")
    ut = kor_utredning(fraga, ResultatCache(tmp_path / "cache"), tmp_path / "ut")
    mv = ut.sammanstallning["jobb"][0]["matvarden"]
    assert "uppstroms" in mv
    assert mv["uppstroms"]["yttre_rotsankor"] >= 1
    d, _ = las_geotiff(tmp_path / "ut" / "skyfall" / "bas" / "max_djup.tif")
    assert float(d.max()) > 0.0

    # Avvikande `takvatten_andel_ledning` med `takvatten=True` -> Etapp 5 faller tillbaka.
    from dataclasses import replace

    kommun_led = replace(
        kommun,
        skyfall={**kommun.skyfall, "takvatten": True, "takvatten_andel_ledning": 0.25},
    )
    assert (
        _fokus_for_skyfall(_rutor(k1_mapp), projekt, kommun_led, manifest, geo_rot=geo_rot, spar_p=True)
        == v_ruta
    )


def test_kartverktyg_byter_till_2d_rensar_uppstroms_parametrar() -> None:
    """Byte till `skyfall_metod='2d'` efter Etapp 5 rensar uppströmsnycklar före `TvadLokalTroghet`."""
    from karna.inbyggda import TvadLokalTroghet
    from webb.kartverktyg import _TVAD_EJ_STODDA_NYCKLAR

    assert "uppstroms_forberakning" in _TVAD_EJ_STODDA_NYCKLAR
    assert "uppstroms_projektruta" in _TVAD_EJ_STODDA_NYCKLAR

    etapp5_param = {
        "regn_mm": 60.0,
        "varaktighet_min": 60.0,
        "takvatten": True,
        "uppstroms_forberakning": "/tmp/k52_dummy",
        "uppstroms_projektruta": [100.0, 200.0, 300.0, 400.0],
    }
    for k in _TVAD_EJ_STODDA_NYCKLAR:
        etapp5_param.pop(k, None)
    validerad = TvadLokalTroghet().validera_parametrar(etapp5_param)
    assert validerad["regn_mm"] == 60.0
