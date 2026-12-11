"""P1c: uppströmsmetoden (`sankgraf.uppstroms`) bakom de avstängda parametrarna `uppstroms_*`.

1. Förvalet är oförändrat: utan parametrarna ger `vatten.statisk_fyllning` och `vatten.dynamik`
   samma maxdjup som på `main` (kontrollsummor tagna på `main` @ 8cd6aef, se nedan).
2. Med parametrarna ger kärnans väg samma djup i projektrutan som hela världen räknad på en gång
   (facit), och samma som modulens funktioner anropade direkt (prototypens väg).
3. (E) Kärnans `_extrahera_uppstroms_for_k21` lämnar celler utan höjd i projektets egna K1-rutor
   utanför `fokus`. Det är ett känt fel som INTE rättas här (det ändrar 2D-resultat); testet är
   markerat som förväntat fel.

Världen är påhittad: 3 x 3 K1-rutor à 30 x 30 m, marken stiger mot norr, en skål uppströms som
rinner över in i projektrutan och en skål som korsar projektrutans norra kant.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from karna import inbyggda as inb
from karna.korplan import kor_utredning
from karna.resultatcache import ResultatCache
from karna.utredning import fraga_fran_dict
from testsvit.k1_io import GeoTransformInfo, las_geotiff, skriv_geotiff

X0, Y0, RUTA, N = 100_000.0, 6_400_000.0, 30, 3
PROJEKT = [X0 + 30.0, Y0, X0 + 60.0, Y0 + 45.0]
REGN_MM = 60.0


def _varld() -> np.ndarray:
    sida = RUTA * N
    x = np.arange(sida) + 0.5
    y = sida - (np.arange(sida) + 0.5)
    xx, yy = np.meshgrid(x, y)
    z = 10.0 + 0.02 * yy + 0.003 * xx + 0.001 * np.sin(0.7 * xx + 1.3 * yy)
    for cx, cy, r, d in ((45.0, 72.0, 8.0, 0.6), (44.0, 45.0, 6.0, 0.5), (20.0, 60.0, 5.0, 0.3)):
        rr = np.hypot(xx - cx, yy - cy)
        z -= d * np.clip(1.0 - (rr / r) ** 2, 0.0, None)
    return z.astype(np.float32)


def _skapa_rutor(rot: Path) -> Path:
    bas = rot / "k1"
    z = _varld()
    sida = RUTA * N
    for ix in range(N):
        for iy in range(N):
            x0, y0 = X0 + ix * RUTA, Y0 + iy * RUTA
            r0 = sida - (iy + 1) * RUTA
            zz = z[r0 : r0 + RUTA, ix * RUTA : (ix + 1) * RUTA]
            rm = bas / f"mm_{int(x0)}_{int(y0)}"
            rm.mkdir(parents=True)
            kw: dict[str, Any] = {"x_min": x0, "y_max": y0 + RUTA, "pixelstorlek": 1.0}
            skriv_geotiff(rm / "mark.tif", zz, **kw)
            skriv_geotiff(rm / "osakerhet.tif", np.full_like(zz, 0.02), **kw)
            skriv_geotiff(rm / "markslag.tif", np.ones(zz.shape, dtype=np.uint8), **kw)
            (rm / "recept.json").write_text(
                json.dumps({"ruta_id": rm.name, "overlapp_m": 0.0}) + "\n", encoding="utf-8"
            )
    return bas


def _kor(tmp: Path, bas: Path, losare: str, fokus: list[float], extra: dict[str, Any]) -> Any:
    p: dict[str, Any] = {"takvatten": False, **extra}
    if losare == "vatten.statisk_fyllning":
        p["regn_mm"] = REGN_MM
    else:
        p.update({"regn_tid_s": [0.0, 3600.0], "regn_mm_h": [REGN_MM, REGN_MM]})
    namn = f"{losare.split('.')[1]}-{abs(hash(json.dumps(extra, sort_keys=True))) % 10_000}"
    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": namn,
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [{"id": "a", "losare": losare, "fokus": fokus, "parametrar": p}],
        },
        tmp,
    )
    res = kor_utredning(fraga, ResultatCache(tmp / f"cache-{namn}"), tmp / f"ut-{namn}")
    d, geo = las_geotiff(tmp / f"ut-{namn}" / "a" / "bas" / "max_djup.tif")
    return np.asarray(d), geo, res.sammanstallning["jobb"][0]["matvarden"]


def _projektdel(d: np.ndarray, geo: Any) -> np.ndarray:
    c0 = int(round((PROJEKT[0] - geo.x_min) / geo.pixelstorlek_x))
    r0 = int(round((geo.y_max - PROJEKT[3]) / geo.pixelstorlek_y))
    return np.asarray(d[r0 : r0 + 45, c0 : c0 + 30], dtype=np.float64)


def _forbered(tmp: Path) -> Path:
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.uppstroms import forbered

    z = _varld()
    geo = GeoTransformInfo(
        bredd=z.shape[1], hojd=z.shape[0], x_min=X0, y_max=Y0 + RUTA * N,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )  # fmt: skip
    graf = bygg_sankgraf(
        z, np.full_like(z, 0.02), np.ones(z.shape, dtype=np.uint8), geo, anvand_rust=False
    )
    res = statisk_fyllning(graf, REGN_MM / 1000.0)
    mapp = tmp / "forb"
    from gemensamt.hash import sha256_fil

    summor = {d.name: sha256_fil(d / "mark.tif") for d in sorted((tmp / "k1").iterdir())}
    forbered(
        graf, res.nod_niva_rh2000, REGN_MM / 1000.0, mapp, lagrat_m3=res.lagrat_m3,
        k1_kontrollsummor=summor,
    )  # fmt: skip
    return mapp


def _sha(a: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(a, dtype=np.float32).tobytes()).hexdigest()


# Kontrollsummor (sha256 av maxdjupet som float32) för förvalet, tagna med exakt samma
# hjälpfunktioner på `main` @ 8cd6aef (före P1c). Statisk och dynamik ger samma maxdjup här
# (blockregn, ingen avtappning).
FORVAL_SHA = {
    "vatten.statisk_fyllning": "df469ce41663d86d700926e5e24b6cd731777363a8f519c7f034c2831ac2db4b",
    "vatten.dynamik": "df469ce41663d86d700926e5e24b6cd731777363a8f519c7f034c2831ac2db4b",
}


@pytest.mark.parametrize("losare", ["vatten.statisk_fyllning", "vatten.dynamik"])
def test_forvalet_ar_oforandrat_mot_main(tmp_path: Path, losare: str) -> None:
    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    d, _, mv = _kor(tmp_path, bas, losare, PROJEKT, {})
    assert "uppstroms" not in mv
    assert _sha(d) == FORVAL_SHA[losare]


def test_validering_utan_uppstroms_ger_samma_parametrar() -> None:
    p = inb.StatiskFyllning().validera_parametrar({"regn_mm": 10.0})
    assert not any(k.startswith("uppstroms") for k in p)
    with pytest.raises(inb.LosarFel, match="tillsammans"):
        inb.StatiskFyllning().validera_parametrar(
            {"regn_mm": 10.0, "uppstroms_projektruta": [0.0, 0.0, 1.0, 1.0]}
        )


@pytest.mark.parametrize("losare", ["vatten.statisk_fyllning", "vatten.dynamik"])
def test_nya_vagen_ger_facit_i_projektrutan(tmp_path: Path, losare: str) -> None:
    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    mapp = _forbered(tmp_path)
    hela = [X0, Y0, X0 + RUTA * N, Y0 + RUTA * N]
    facit = _projektdel(*_kor(tmp_path, bas, losare, hela, {})[:2])
    idag = _projektdel(*_kor(tmp_path, bas, losare, PROJEKT, {})[:2])
    fokus = [PROJEKT[0] - 1, PROJEKT[1] - 1, PROJEKT[2] + 1, PROJEKT[3] + 1]
    extra = {"uppstroms_forberakning": str(mapp), "uppstroms_projektruta": PROJEKT}
    d, geo, mv = _kor(tmp_path, bas, losare, fokus, extra)
    ny = _projektdel(d, geo)
    # Fallet är meningsfullt: i dag saknas vatten vid norra kanten.
    assert float((facit - idag).max()) > 0.1
    assert float(np.abs(ny - facit).max()) < 1e-4
    info = mv["uppstroms"]
    assert info["yttre_rotsankor"] >= 1 and info["regn_pa_yttre_lov_m3"] > 0.0


def test_karnans_vag_ger_modulens_resultat(tmp_path: Path) -> None:
    """Kärnans väg = modulens funktioner direkt (som prototypen i bench/tillrinning anropar dem)."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.uppstroms import Forberakning, skarva

    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    mapp = _forbered(tmp_path)
    fokus = [PROJEKT[0] - 1, PROJEKT[1] - 1, PROJEKT[2] + 1, PROJEKT[3] + 1]
    extra = {"uppstroms_forberakning": str(mapp), "uppstroms_projektruta": PROJEKT}
    d_karna, geo_k, _ = _kor(tmp_path, bas, "vatten.statisk_fyllning", fokus, extra)

    f = Forberakning.las(mapp)
    prc = f.rc(*PROJEKT)
    r0, r1, c0, c1 = f.bbox(prc)
    z = _varld()[r0:r1, c0:c1]
    x0, _, _, y1 = f.xy(r0, r1, c0, c1)
    geo = GeoTransformInfo(
        bredd=z.shape[1], hojd=z.shape[0], x_min=x0, y_max=y1,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )  # fmt: skip
    sk = skarva(
        f, prc, z, np.ones(z.shape, dtype=np.uint8), geo, anvand_rust=False, k1_rotter=[bas]
    )
    res = statisk_fyllning(sk.graf, sk.regn_raster(REGN_MM / 1000.0), extra_lov_m3=sk.extra_lov_m3)
    assert (geo_k.x_min, geo_k.y_max) == (geo.x_min, geo.y_max)
    assert np.array_equal(np.asarray(d_karna, dtype=np.float32), res.djup_m)


def test_andrad_terrang_langt_fran_rutan_ger_fel(tmp_path: Path) -> None:
    """Granskarens fall 4d: en K1-ruta långt från projektrutan ändras efter förberäkningen.
    Bär: kontrollen av K1-rutornas kontrollsummor vid körning (före: −0,32 m utan varning)."""
    from sankgraf.uppstroms import Forberakning, UppstromsFel, skarva_med_utokning

    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    mapp = _forbered(tmp_path)
    fjarran = bas / f"mm_{int(X0)}_{int(Y0 + 2 * RUTA)}" / "mark.tif"
    z, geo = las_geotiff(fjarran)
    skriv_geotiff(fjarran, np.asarray(z, dtype=np.float32) - 0.5, x_min=geo.x_min,
                  y_max=geo.y_max, pixelstorlek=1.0)  # fmt: skip
    fokus = [PROJEKT[0] - 1, PROJEKT[1] - 1, PROJEKT[2] + 1, PROJEKT[3] + 1]
    extra = {"uppstroms_forberakning": str(mapp), "uppstroms_projektruta": PROJEKT}
    with pytest.raises(Exception, match="annan markmodell"):
        _kor(tmp_path, bas, "vatten.statisk_fyllning", fokus, extra)

    # Direkt anrop till sankgraf.uppstroms ska också slå larm på fall 4d.
    f = Forberakning.las(mapp)
    prc = f.rc(*PROJEKT)
    r0, r1, c0, c1 = f.bbox(prc)
    zb = _varld()[r0:r1, c0:c1]
    x0, _, _, y1 = f.xy(r0, r1, c0, c1)
    geob = GeoTransformInfo(
        bredd=zb.shape[1], hojd=zb.shape[0], x_min=x0, y_max=y1,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )
    with pytest.raises(UppstromsFel, match="annan markmodell"):
        skarva_med_utokning(
            f, prc, zb, np.ones(zb.shape, dtype=np.uint8), geob, REGN_MM / 1000.0,
            anvand_rust=False, k1_rotter=[bas],
        )


def test_e_yttre_mosaiken_har_hojd_i_egna_rutor_utanfor_fokus(tmp_path: Path) -> None:
    import tvad.uppstroms_inflode as ui

    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    fokus = (X0 + 35.0, Y0 + 5.0, X0 + 55.0, Y0 + 50.0)  # två mittenrutor, inte på rutkant
    rutor = [r for r in _alla_rutor(tmp_path, bas) if _overlappar(r, fokus)]
    geo, mark, _, slag, bryt, _, _ = inb._las_sammanfogade_rutor_med_recipient("e", rutor)
    geo, mark, _, slag, _ = inb._beskar_mosaik_till_fokus(geo, mark, None, slag, None, fokus)
    fangat: dict[str, Any] = {}

    class Fangad(Exception):
        pass

    def fanga(z: Any, ms: Any, g: Any, mal: Any, *a: Any, **k: Any) -> Any:
        fangat.update({"z": np.array(z), "geo": g})
        raise Fangad

    orig = ui.extrahera_uppstroms_inflode
    ui.extrahera_uppstroms_inflode = fanga  # type: ignore[assignment]
    try:
        with pytest.raises(Fangad):
            inb._extrahera_uppstroms_for_k21(
                "e", scenario_rutor=rutor, mal_mark_z=mark, mal_markslag=slag, mal_geo=geo,
                mal_brytlinjer=bryt, tider=[0.0, 600.0], mm_h=[50.0, 50.0], slut_tid_s=None,
                spec={"metod": "tid_area_manning", "min_tillrinning_m2": 1.0,
                      "dt_hydrograf_s": 60.0, "grov_subgrid_faktor": 1},
                avtappning_mm_h=0.0, infiltration_spec=None, takvatten_aktiv=False,
                takvatten_andel_ledning=0.0,
            )  # fmt: skip
    finally:
        ui.extrahera_uppstroms_inflode = orig  # type: ignore[assignment]
    z = fangat["z"]
    # Hela världen (3 x 3 rutor) ska ha höjd; bandet mellan fokus och de egna rutornas kant saknas.
    assert np.isfinite(z).all(), f"{int((~np.isfinite(z)).sum())} celler utan höjd"


def _alla_rutor(tmp: Path, bas: Path) -> list[Any]:
    from karna.korplan import planera

    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "rutor",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [{"id": "a", "losare": "vatten.statisk_fyllning",
                          "parametrar": {"regn_mm": 1.0, "takvatten": False}}],
        },
        tmp,
    )  # fmt: skip
    return list(planera(fraga, ResultatCache(tmp / "cache-rutor")).jobb[0].scenario.rutor)


def _overlappar(r: Any, fokus: tuple[float, float, float, float]) -> bool:
    from karna.korplan import _overlappar_fokus

    return bool(_overlappar_fokus(r, fokus))


def test_e_en_stor_ruta_mindre_fokus_utan_yttre_rutor(tmp_path: Path) -> None:
    """Bugg E-rättelse: även med bara 1 K1-ruta och mindre `fokus` får bandet ingen NaN."""
    import tvad.uppstroms_inflode as ui

    inb.rensa_sankgraf_cache()
    bas = tmp_path / "k1_stor"
    rm = bas / f"mm_{int(X0)}_{int(Y0)}"
    rm.mkdir(parents=True)
    z = _varld()
    kw: dict[str, Any] = {"x_min": X0, "y_max": Y0 + RUTA * N, "pixelstorlek": 1.0}
    skriv_geotiff(rm / "mark.tif", z, **kw)
    skriv_geotiff(rm / "osakerhet.tif", np.full_like(z, 0.02), **kw)
    skriv_geotiff(rm / "markslag.tif", np.ones(z.shape, dtype=np.uint8), **kw)
    (rm / "recept.json").write_text(
        json.dumps({"ruta_id": rm.name, "overlapp_m": 0.0}) + "\n", encoding="utf-8"
    )
    fokus = (X0 + 20.0, Y0 + 20.0, X0 + 70.0, Y0 + 70.0)
    rutor = _alla_rutor(tmp_path, bas)
    assert len(rutor) == 1
    geo, mark, _, slag, bryt, _, _ = inb._las_sammanfogade_rutor_med_recipient("e1", rutor)
    geo, mark, _, slag, _ = inb._beskar_mosaik_till_fokus(geo, mark, None, slag, None, fokus)
    fangat: dict[str, Any] = {}

    class Fangad(Exception):
        pass

    def fanga(z_in: Any, ms: Any, g: Any, mal: Any, *a: Any, **k: Any) -> Any:
        fangat.update({"z": np.array(z_in), "geo": g})
        raise Fangad

    orig = ui.extrahera_uppstroms_inflode
    ui.extrahera_uppstroms_inflode = fanga  # type: ignore[assignment]
    try:
        with pytest.raises(Fangad):
            inb._extrahera_uppstroms_for_k21(
                "e1", scenario_rutor=rutor, mal_mark_z=mark, mal_markslag=slag, mal_geo=geo,
                mal_brytlinjer=bryt, tider=[0.0, 600.0], mm_h=[50.0, 50.0], slut_tid_s=None,
                spec={"metod": "tid_area_manning", "min_tillrinning_m2": 1.0,
                      "dt_hydrograf_s": 60.0, "grov_subgrid_faktor": 1},
                avtappning_mm_h=0.0, infiltration_spec=None, takvatten_aktiv=False,
                takvatten_andel_ledning=0.0,
            )  # fmt: skip
    finally:
        ui.extrahera_uppstroms_inflode = orig  # type: ignore[assignment]
    assert np.isfinite(fangat["z"]).all()
    assert fangat["z"].shape == (RUTA * N, RUTA * N)


def test_k52_cache_nyckel_invalideras_vid_regenerering(tmp_path: Path) -> None:
    """K21-cachehash: om K52-förberäkningen görs om på samma sökväg ändras jobbets nyckel."""
    from karna.korplan import planera
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.uppstroms import forbered, k1_kontrollsummor_for_mapp

    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    mapp = _forbered(tmp_path)
    fokus = [PROJEKT[0] - 1, PROJEKT[1] - 1, PROJEKT[2] + 1, PROJEKT[3] + 1]
    fraga = fraga_fran_dict(
        {
            "kontrakt": "K20/v1",
            "fraga_id": "k52-cache",
            "scenarier": {"bas": {"bas": str(bas)}},
            "analyser": [
                {
                    "id": "a",
                    "losare": "vatten.statisk_fyllning",
                    "fokus": fokus,
                    "parametrar": {
                        "regn_mm": REGN_MM,
                        "takvatten": False,
                        "uppstroms_forberakning": str(mapp),
                        "uppstroms_projektruta": PROJEKT,
                    },
                }
            ],
        },
        tmp_path,
    )
    cache = ResultatCache(tmp_path / "cache-k52")
    nyckel1 = planera(fraga, cache).jobb[0].nyckel

    # Regenerera K52 på exakt samma sökväg (med uppdaterat meta.json).
    z = _varld() + 0.01
    geo = GeoTransformInfo(
        bredd=z.shape[1], hojd=z.shape[0], x_min=X0, y_max=Y0 + RUTA * N,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )
    graf = bygg_sankgraf(
        z, np.full_like(z, 0.02), np.ones(z.shape, dtype=np.uint8), geo, anvand_rust=False
    )
    res = statisk_fyllning(graf, REGN_MM / 1000.0)
    forbered(
        graf, res.nod_niva_rh2000, REGN_MM / 1000.0, mapp, lagrat_m3=res.lagrat_m3,
        k1_kontrollsummor=k1_kontrollsummor_for_mapp(bas),
    )
    nyckel2 = planera(fraga, cache).jobb[0].nyckel
    assert nyckel1 != nyckel2


def test_k52_andrad_markslag_i_fjarran_ruta_ger_fel(tmp_path: Path) -> None:
    """K52-ogiltigförklaring: ändrad `markslag.tif` på annan K1-ruta ska också fälla körningen."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.uppstroms import forbered, k1_kontrollsummor_for_mapp

    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    z = _varld()
    geo = GeoTransformInfo(
        bredd=z.shape[1], hojd=z.shape[0], x_min=X0, y_max=Y0 + RUTA * N,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )
    graf = bygg_sankgraf(
        z, np.full_like(z, 0.02), np.ones(z.shape, dtype=np.uint8), geo, anvand_rust=False
    )
    res = statisk_fyllning(graf, REGN_MM / 1000.0)
    mapp = tmp_path / "forb-k52"
    forbered(
        graf, res.nod_niva_rh2000, REGN_MM / 1000.0, mapp, lagrat_m3=res.lagrat_m3,
        k1_kontrollsummor=k1_kontrollsummor_for_mapp(bas),
    )
    fjarran_slag = bas / f"mm_{int(X0)}_{int(Y0 + 2 * RUTA)}" / "markslag.tif"
    ms, g_ms = las_geotiff(fjarran_slag)
    ny_ms = np.asarray(ms, dtype=np.uint8).copy()
    ny_ms[0, 0] = 4
    skriv_geotiff(
        fjarran_slag, ny_ms, x_min=g_ms.x_min, y_max=g_ms.y_max, pixelstorlek=1.0
    )
    fokus = [PROJEKT[0] - 1, PROJEKT[1] - 1, PROJEKT[2] + 1, PROJEKT[3] + 1]
    extra = {"uppstroms_forberakning": str(mapp), "uppstroms_projektruta": PROJEKT}
    with pytest.raises(Exception, match="annan markmodell"):
        _kor(tmp_path, bas, "vatten.statisk_fyllning", fokus, extra)


def test_k20_med_oppen_recipient_i_uppstroms_fungerar(tmp_path: Path) -> None:
    """Öppna recipienter (`recipient.tif`) ska inte längre nekas i kärnans uppströmsväg."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.uppstroms import forbered, k1_kontrollsummor_for_mapp

    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    z = _varld()
    rec = np.zeros(z.shape, dtype=bool)
    rec[-8:, :] = True
    sida = RUTA * N
    for ix in range(N):
        for iy in range(N):
            x0, y0 = X0 + ix * RUTA, Y0 + iy * RUTA
            r0 = sida - (iy + 1) * RUTA
            rr = rec[r0 : r0 + RUTA, ix * RUTA : (ix + 1) * RUTA]
            rm = bas / f"mm_{int(x0)}_{int(y0)}"
            skriv_geotiff(
                rm / "recipient.tif", rr.astype(np.uint8),
                x_min=x0, y_max=y0 + RUTA, pixelstorlek=1.0,
            )
    geo = GeoTransformInfo(
        bredd=z.shape[1], hojd=z.shape[0], x_min=X0, y_max=Y0 + sida,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )
    graf = bygg_sankgraf(
        z, np.full_like(z, 0.02), np.ones(z.shape, dtype=np.uint8), geo,
        recipient_mask=rec, anvand_rust=False,
    )
    res = statisk_fyllning(graf, REGN_MM / 1000.0)
    mapp = tmp_path / "forb-rec"
    forbered(
        graf, res.nod_niva_rh2000, REGN_MM / 1000.0, mapp, lagrat_m3=res.lagrat_m3,
        recipient_mask=rec, k1_kontrollsummor=k1_kontrollsummor_for_mapp(bas),
    )
    fokus = [PROJEKT[0] - 1, PROJEKT[1] - 1, PROJEKT[2] + 1, PROJEKT[3] + 1]
    extra = {"uppstroms_forberakning": str(mapp), "uppstroms_projektruta": PROJEKT}
    d, _, mv = _kor(tmp_path, bas, "vatten.statisk_fyllning", fokus, extra)
    assert float(d.max()) > 0.0
    assert "uppstroms" in mv


def test_goteborg_haga_skarpt_prov_uppfyller_2026_12_04(tmp_path: Path) -> None:
    """Skarpt Göteborgsprov mot 2D-facit (`vatten.2d`) före/efter förslag enligt 2026-12-04."""
    import sys

    bench_dir = str(Path(__file__).resolve().parents[2] / "bench" / "tillrinning")
    if bench_dir not in sys.path:
        sys.path.insert(0, bench_dir)
    import goteborg_prov

    res = goteborg_prov.utvardera_goteborg_haga(arbetsmapp=tmp_path)
    assert res["andel_inom_10cm"] >= 0.80
    assert res["andel_ratt_djupklass"] >= 0.80
    assert res["punkter_mer_an_en_klass_for_lag"] == 0
    assert res["medianfel_m"] >= 0.0
    assert res["mottagare_andring_over_5cm"] >= 1
    assert res["andel_ratt_tecken"] == 1.0
    assert res["godkand_2026_12_04"] is True
