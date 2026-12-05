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
    forbered(graf, res.nod_niva_rh2000, REGN_MM / 1000.0, mapp, lagrat_m3=res.lagrat_m3)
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
        inb.StatiskFyllning().validera_parametrar({"regn_mm": 10.0, "uppstroms_tak_m": 50.0})


@pytest.mark.parametrize("losare", ["vatten.statisk_fyllning", "vatten.dynamik"])
def test_nya_vagen_ger_facit_i_projektrutan(tmp_path: Path, losare: str) -> None:
    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    mapp = _forbered(tmp_path)
    hela = [X0, Y0, X0 + RUTA * N, Y0 + RUTA * N]
    facit = _projektdel(*_kor(tmp_path, bas, losare, hela, {})[:2])
    idag = _projektdel(*_kor(tmp_path, bas, losare, PROJEKT, {})[:2])
    tak = 20.0
    fokus = [PROJEKT[0] - tak - 1, PROJEKT[1] - tak - 1, PROJEKT[2] + tak + 1, PROJEKT[3] + tak + 1]
    extra = {"uppstroms_forberakning": str(mapp), "uppstroms_projektruta": PROJEKT,
             "uppstroms_tak_m": tak}  # fmt: skip
    d, geo, mv = _kor(tmp_path, bas, losare, fokus, extra)
    ny = _projektdel(d, geo)
    # Fallet är meningsfullt: i dag saknas vatten vid norra kanten.
    assert float((facit - idag).max()) > 0.1
    assert float(np.abs(ny - facit).max()) < 1e-4
    info = mv["uppstroms"]
    assert info["tagna_dammar"] >= 1
    assert info["a_regn_utanfor_lovens_omrade_m3"] + info["b_overfall_utifran_m3"] > 0.0


def test_karnans_vag_ger_modulens_resultat(tmp_path: Path) -> None:
    """Kärnans väg = modulens funktioner direkt (som prototypen i bench/tillrinning anropar dem)."""
    from sankgraf.fyllning import statisk_fyllning
    from sankgraf.hierarki import bygg_sankgraf
    from sankgraf.uppstroms import Forberakning, forbered_mosaik, hydrologisk_ruta, inflode

    inb.rensa_sankgraf_cache()
    bas = _skapa_rutor(tmp_path)
    mapp = _forbered(tmp_path)
    tak = 20.0
    fokus = [PROJEKT[0] - tak - 1, PROJEKT[1] - tak - 1, PROJEKT[2] + tak + 1, PROJEKT[3] + tak + 1]
    extra = {"uppstroms_forberakning": str(mapp), "uppstroms_projektruta": PROJEKT,
             "uppstroms_tak_m": tak}  # fmt: skip
    d_karna, geo_k, _ = _kor(tmp_path, bas, "vatten.statisk_fyllning", fokus, extra)

    f = Forberakning.las(mapp)
    hr = hydrologisk_ruta(f, f.rc(*PROJEKT), tak_m=tak)
    r0, r1, c0, c1 = hr.bbox
    z = _varld()[r0:r1, c0:c1]
    x0, _, _, y1 = f.xy(*hr.bbox)
    geo = GeoTransformInfo(
        bredd=z.shape[1], hojd=z.shape[0], x_min=x0, y_max=y1,
        pixelstorlek_x=1.0, pixelstorlek_y=1.0, epsg=3011, dtype="float32",
    )  # fmt: skip
    z2, rec, Wb, kap, _ = forbered_mosaik(f, hr, hr.bbox, z, None)
    graf = bygg_sankgraf(
        z2, np.full_like(z2, 0.02), np.ones(z.shape, dtype=np.uint8), geo,
        recipient_mask=rec, anvand_rust=False,
    )  # fmt: skip
    inf = inflode(f, hr, hr.bbox, Wb, graf.cell_till_nod, graf.markslag, graf.mark_z,
                  REGN_MM / 1000.0, kap)  # fmt: skip
    res = statisk_fyllning(graf, inf.regn_m)
    assert (geo_k.x_min, geo_k.y_max) == (geo.x_min, geo.y_max)
    assert np.array_equal(np.asarray(d_karna, dtype=np.float32), res.djup_m)


@pytest.mark.xfail(
    strict=True,
    reason="Känt fel (P1b/P1c, E): projektets egna K1-rutor utanför fokus blir NaN i den yttre "
    "mosaiken för randinflödet. Rättas inte här: det ändrar resultat i 2D-vägen (beslut behövs).",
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
