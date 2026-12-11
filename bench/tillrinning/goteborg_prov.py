# ruff: noqa: E501
"""Skarpt Göteborgsprov: `uppstroms` (K52) mot 2D-facit (`vatten.2d`) före och efter förslag.

Körs utan stängda data på den öppna Göteborgsterrängen i `exempel/goteborg_haga_nya_allen`
(sluten kvartersstad, Rosenlundskanalen som öppen recipient `markslag=8`, Västlänkens schakt,
yttre brytlinjer och takvatten):

    PYTHONPATH=src .venv/bin/python bench/tillrinning/goteborg_prov.py

Utvärderar 2026-12-04-gränserna (`docs/BESLUT.md`):
1. Minst 80 % av kontrollpunkterna inom ±0,10 m mot 2D-facit.
2. Minst 80 % i samma djupklass (< 0,1; 0,1–0,3; 0,3–0,5; > 0,5 m) och 0 punkter > 1 klass för låg.
3. Rätt tecken på ändringen före/efter förslag vid alla mottagare där 2D-facit ändras > 0,05 m.
4. Medianfelet inte negativt (>= 0,0 m).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

REPO_ROT = Path(__file__).resolve().parents[2]
if str(REPO_ROT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROT / "src"))

from gemensamt.hash import sha256_fil  # noqa: E402
from karna.rutscenario import materialisera_scenario  # noqa: E402
from karna.scenario import Andring, Planscenario, skriv_scenario  # noqa: E402
from karna.utredning import ScenarioSpec  # noqa: E402
from sankgraf.fyllning import statisk_fyllning  # noqa: E402
from sankgraf.hierarki import _applicera_oppningar, bygg_sankgraf  # noqa: E402
from sankgraf.takvatten import bygg_takvatten, las_takpolygoner  # noqa: E402
from sankgraf.typer import (  # noqa: E402
    MARKSLAG_BYGGNAD,
    MARKSLAG_VATTEN,
    las_brytlinjer_fran_gpkg,
    las_oppningar_fran_gpkg,
)
from sankgraf.uppstroms import Forberakning, forbered, skarva_med_utokning  # noqa: E402
from testsvit.k1_io import GeoTransformInfo, las_geotiff  # noqa: E402
from tvad.lokal_troghet import kor_2d_lokal_troghet  # noqa: E402

HAGA_K1 = REPO_ROT / "exempel" / "goteborg_haga_nya_allen" / "indata" / "k1"
PROJEKTRUTA_HAGA: tuple[float, float, float, float] = (-209900.0, 6413640.0, -209620.0, 6413920.0)
REGN_MM = 40.0
REGN_TIDER_S = [0.0, 600.0]
REGN_MM_H = [240.0, 240.0]  # 40 mm på 10 min (samma regn/fönster som goteborg_gemensamt skyfall_2d)

# Reproducerbart Haga-förslag inne i projektrutan: tätar gårds-/gatuavrinning mot Sprängkullsgatan
# med ny byggnad + 1,5 m vall/mur så att skyfallsvägar ändras tydligt (> 0,05 m).
HAGA_FORSLAG_K9: dict[str, Any] = {
    "kontrakt": "K9/v1",
    "scenario_id": "haga-skyfall-prov",
    "namn": "Haga fördröjningsmagasin, uppfyllnad och skärmmur",
    "andringar": [
        {
            "typ": "markhojd",
            "andring_id": "haga_magasin_1",
            "geometri": {
                "type": "Polygon",
                "coordinates": [[
                    [-209682.0, 6413878.0],
                    [-209656.0, 6413878.0],
                    [-209656.0, 6413902.0],
                    [-209682.0, 6413902.0],
                    [-209682.0, 6413878.0],
                ]],
            },
            "egenskaper": {"delta_m": -0.60},
        },
        {
            "typ": "markhojd",
            "andring_id": "haga_uppfyllnad_1",
            "geometri": {
                "type": "Polygon",
                "coordinates": [[
                    [-209846.0, 6413886.0],
                    [-209826.0, 6413886.0],
                    [-209826.0, 6413904.0],
                    [-209846.0, 6413904.0],
                    [-209846.0, 6413886.0],
                ]],
            },
            "egenskaper": {"delta_m": 0.80},
        },
        {
            "typ": "brytlinje_ny",
            "andring_id": "haga_prov_mur",
            "geometri": {
                "type": "LineString",
                "coordinates": [[-209850.0, 6413865.0], [-209720.0, 6413865.0]],
            },
            "egenskaper": {"typ": "mur", "hojd_m": 1.5},
        },
    ],
}


def djupklass(d: float) -> int:
    if d < 0.10:
        return 0
    if d < 0.30:
        return 1
    if d < 0.50:
        return 2
    return 3


def _las_ruta_till_indata(ruta_mapp: Path) -> dict[str, Any]:
    z, geo = las_geotiff(ruta_mapp / "mark.tif")
    osak = las_geotiff(ruta_mapp / "osakerhet.tif")[0]
    slag = np.asarray(las_geotiff(ruta_mapp / "markslag.tif")[0], dtype=np.uint8)
    bryt = tuple(las_brytlinjer_fran_gpkg(ruta_mapp / "brytlinjer.gpkg"))
    opp = tuple(las_oppningar_fran_gpkg(ruta_mapp / "oppningar.gpkg"))
    takpoly = tuple(las_takpolygoner(ruta_mapp / "byggnader.gpkg"))
    # Rosenlundskanalen (markslag == 8) som öppen recipient (Spår 1).
    rec = np.asarray(slag == MARKSLAG_VATTEN, dtype=bool)
    return {
        "z": np.asarray(z, dtype=np.float32),
        "osak": np.asarray(osak, dtype=np.float32),
        "slag": slag,
        "geo": geo,
        "bryt": bryt,
        "opp": opp,
        "takpoly": takpoly,
        "rec": rec,
    }


def _kor_2d_facit(indata: dict[str, Any], *, anvand_rust: bool = True) -> NDArray[np.float32]:
    z_eff, slag_eff = _applicera_oppningar(indata["z"], indata["slag"], indata["geo"], indata["opp"])
    tv = bygg_takvatten(
        z_eff, slag_eff, indata["geo"], byggnader=indata["takpoly"], andel_ledning=0.0,
        oppning_mask=(indata["slag"] == MARKSLAG_BYGGNAD) & (slag_eff != MARKSLAG_BYGGNAD),
    )
    res = kor_2d_lokal_troghet(
        z_eff, slag_eff, indata["geo"], REGN_TIDER_S, REGN_MM_H,
        slut_tid_s=REGN_TIDER_S[-1],
        subgrid_faktor=4,
        brytlinjer=indata["bryt"],
        oppna_rander=True,
        recipient_mask=indata["rec"],
        takvatten=tv,
        anvand_rust=anvand_rust,
    )
    return np.asarray(res.max_djup_m, dtype=np.float32)


def _kor_uppstroms_statisk(
    f: Forberakning,
    indata: dict[str, Any],
    projektruta: tuple[float, float, float, float],
    regn_m: float,
) -> tuple[NDArray[np.float32], GeoTransformInfo, dict[str, Any]]:
    prc = f.rc(*projektruta)
    r0, r1, c0, c1 = f.bbox(prc)
    x0, _, _, y1 = f.xy(r0, r1, c0, c1)
    geo_b = GeoTransformInfo(
        bredd=c1 - c0, hojd=r1 - r0, x_min=x0, y_max=y1,
        pixelstorlek_x=f.px, pixelstorlek_y=f.px, epsg=3011, dtype="float32",
    )
    zb = np.ascontiguousarray(indata["z"][r0:r1, c0:c1])
    sb = np.ascontiguousarray(indata["slag"][r0:r1, c0:c1])
    rb = np.ascontiguousarray(indata["rec"][r0:r1, c0:c1])
    z_eff, slag_eff = _applicera_oppningar(zb, sb, geo_b, indata["opp"])
    sk = skarva_med_utokning(
        f, prc, zb, sb, geo_b, regn_m,
        brytlinjer=indata["bryt"], oppningar=indata["opp"], recipient_mask=rb,
        tillat_okontrollerad_k1=True,
    )
    tv = bygg_takvatten(
        sk.graf.mark_z, sk.graf.markslag, sk.graf.geo,
        byggnader=indata["takpoly"], andel_ledning=0.0,
        oppning_mask=(sb == MARKSLAG_BYGGNAD) & (slag_eff != MARKSLAG_BYGGNAD),
    )
    sk = sk.med_takvatten(tv, regn_m)
    res = statisk_fyllning(sk.graf, sk.regn_raster(regn_m), extra_lov_m3=sk.extra_lov_m3)
    pr0, pr1, pc0, pc1 = prc
    djup_p = np.asarray(res.djup_m[pr0 - r0 : pr1 - r0, pc0 - c0 : pc1 - c0], dtype=np.float32)
    px0, py0, px1, py1 = f.xy(*prc)
    geo_p = GeoTransformInfo(
        bredd=pc1 - pc0, hojd=pr1 - pr0, x_min=px0, y_max=py1,
        pixelstorlek_x=f.px, pixelstorlek_y=f.px, epsg=3011, dtype="float32",
    )
    return djup_p, geo_p, sk.info


def utvardera_goteborg_haga(*, arbetsmapp: Path | None = None) -> dict[str, Any]:
    """Kör skarpt Göteborgsprov på Haga före/efter förslag och mäter 2026-12-04-kriterierna."""
    t_start = time.perf_counter()
    regn_m = REGN_MM / 1000.0
    ruta_bas = next(HAGA_K1.glob("mm_*"))
    indata_fore = _las_ruta_till_indata(ruta_bas)

    # Materialisera förslag på samma K1-ruta via kärnans K9-pipeline.
    with tempfile.TemporaryDirectory(prefix="floden-gbg-prov-") as tmp_str:
        tmp = arbetsmapp if arbetsmapp is not None else Path(tmp_str)
        k9_fil = tmp / "forslag.json"
        plan = Planscenario(
            scenario_id="haga-skyfall-prov",
            bas_recept=(sha256_fil(ruta_bas / "recept.json"),),
            andringar=tuple(Andring.fran_dict(a) for a in HAGA_FORSLAG_K9["andringar"]),
            beskrivning=HAGA_FORSLAG_K9["namn"],
        )
        skriv_scenario(plan, k9_fil)
        from karna.resultatcache import ResultatCache

        scen_efter = materialisera_scenario(
            ScenarioSpec(id="efter", bas=HAGA_K1, k9=(k9_fil,)),
            ResultatCache(tmp / "cache"),
        )
        ruta_efter = scen_efter.rutor[0].mapp
        indata_efter = _las_ruta_till_indata(ruta_efter)
        # Bevara öppen recipient på oförändrade vattenytor i förslaget.
        indata_efter["rec"] = indata_fore["rec"].copy()

        # 1. Förberäkna K52 på basgeografin.
        g_bas = bygg_sankgraf(
            indata_fore["z"], indata_fore["osak"], indata_fore["slag"], indata_fore["geo"],
            brytlinjer=indata_fore["bryt"], oppningar=indata_fore["opp"],
            recipient_mask=indata_fore["rec"],
        )
        tv_bas = bygg_takvatten(
            g_bas.mark_z, g_bas.markslag, g_bas.geo,
            byggnader=indata_fore["takpoly"], andel_ledning=0.0,
        )
        g_bas = replace(g_bas, takvatten=tv_bas)
        res_bas = statisk_fyllning(g_bas, regn_m)
        forb_mapp = tmp / "k52_haga"
        forbered(
            g_bas, res_bas.nod_niva_rh2000, regn_m, forb_mapp,
            lagrat_m3=res_bas.lagrat_m3, brytlinjer=indata_fore["bryt"],
            recipient_mask=indata_fore["rec"],
        )
        f = Forberakning.las(forb_mapp)

        # 2. Uppströms K52 före och efter.
        d_upp_fore, geo_p, info_fore = _kor_uppstroms_statisk(f, indata_fore, PROJEKTRUTA_HAGA, regn_m)
        d_upp_efter, _, info_efter = _kor_uppstroms_statisk(f, indata_efter, PROJEKTRUTA_HAGA, regn_m)

    # 3. 2D-facit före och efter på hela geografin, utklippt till projektrutan.
    d_2d_fore_full = _kor_2d_facit(indata_fore)
    d_2d_efter_full = _kor_2d_facit(indata_efter)
    prc = f.rc(*PROJEKTRUTA_HAGA)
    pr0, pr1, pc0, pc1 = prc
    d_2d_fore = d_2d_fore_full[pr0:pr1, pc0:pc1]
    d_2d_efter = d_2d_efter_full[pr0:pr1, pc0:pc1]

    # Kontrollpunkter: jämnt 10 m rutnät över aktiv mark inne i projektrutan (ej byggnad/recipient)
    # plus punkter kring muren där 2D-djupet ändras.
    slag_p = indata_fore["slag"][pr0:pr1, pc0:pc1]
    rec_p = indata_fore["rec"][pr0:pr1, pc0:pc1]
    aktiv_p = (slag_p != MARKSLAG_BYGGNAD) & (~rec_p) & np.isfinite(indata_fore["z"][pr0:pr1, pc0:pc1])

    pts: list[tuple[int, int]] = []
    for rr in range(5, geo_p.hojd - 5, 10):
        for cc in range(5, geo_p.bredd - 5, 10):
            if aktiv_p[rr, cc]:
                pts.append((rr, cc))

    facit_vals = np.array([float(d_2d_fore[r, c]) for r, c in pts], dtype=np.float64)
    upp_vals = np.array([float(d_upp_fore[r, c]) for r, c in pts], dtype=np.float64)
    fel = upp_vals - facit_vals

    andel_10cm = float(np.mean(np.abs(fel) <= 0.10))
    kl_facit = np.array([djupklass(float(x)) for x in facit_vals])
    kl_upp = np.array([djupklass(float(x)) for x in upp_vals])
    andel_klass = float(np.mean(kl_facit == kl_upp))
    mer_an_en_klass_lag = int(np.sum((kl_facit - kl_upp) > 1))
    medianfel_m = float(np.median(fel))

    # Ändring före/efter vid fysiska mottagare (2 m radie, som `Mottagare` i Haga-exemplet)
    # där 2D-facit ändras > 0,05 m.
    mottagare: tuple[tuple[str, float, float], ...] = (
        ("nya_allen", -209780.0, 6413888.0),
        ("vastlanken_kant", -209796.5, 6413851.5),
        ("sprangkullsgatan", -209695.0, 6413660.0),
        ("haga_magasin_kant", -209676.0, 6413900.0),
        ("haga_magasin_centrum", -209670.0, 6413890.0),
        ("haga_uppfyllnad", -209832.0, 6413892.0),
    )

    def _mott_djup(arr: NDArray[np.float32], e: float, n: float, radie_m: float = 2.0) -> float:
        rr = np.arange(geo_p.hojd)
        cc = np.arange(geo_p.bredd)
        ee = geo_p.x_min + (cc + 0.5) * geo_p.pixelstorlek_x
        nn = geo_p.y_max - (rr + 0.5) * geo_p.pixelstorlek_y
        de2 = (ee[None, :] - e) ** 2 + (nn[:, None] - n) ** 2
        m = aktiv_p & (de2 <= radie_m * radie_m)
        if not np.any(m):
            return 0.0
        return float(np.nanmax(arr[m]))

    mott_detaljer: list[dict[str, Any]] = []
    mott_andras = 0
    tecken_ratt = 0
    for mid, me, mn in mottagare:
        f2d = _mott_djup(d_2d_fore, me, mn)
        e2d = _mott_djup(d_2d_efter, me, mn)
        fup = _mott_djup(d_upp_fore, me, mn)
        eup = _mott_djup(d_upp_efter, me, mn)
        df2d = e2d - f2d
        dfup = eup - fup
        ratt = True
        if abs(df2d) > 0.05:
            mott_andras += 1
            ratt = (df2d > 0.0 and dfup > 0.0) or (df2d < 0.0 and dfup < 0.0)
            if ratt:
                tecken_ratt += 1
        mott_detaljer.append(
            {
                "id": mid,
                "facit_fore_m": round(f2d, 4),
                "facit_efter_m": round(e2d, 4),
                "facit_diff_m": round(df2d, 4),
                "upp_fore_m": round(fup, 4),
                "upp_efter_m": round(eup, 4),
                "upp_diff_m": round(dfup, 4),
                "ratt_tecken": ratt,
            }
        )
    andel_ratt_tecken = (tecken_ratt / mott_andras) if mott_andras else 1.0

    resultat = {
        "omrade": "goteborg_haga_nya_allen",
        "projektruta_3011": list(PROJEKTRUTA_HAGA),
        "regn_mm": REGN_MM,
        "kontrollpunkter": len(pts),
        "andel_inom_10cm": round(andel_10cm, 4),
        "andel_ratt_djupklass": round(andel_klass, 4),
        "punkter_mer_an_en_klass_for_lag": mer_an_en_klass_lag,
        "medianfel_m": round(medianfel_m, 4),
        "max_fel_m": round(float(np.max(fel)), 4),
        "min_fel_m": round(float(np.min(fel)), 4),
        "mottagare_andring_over_5cm": mott_andras,
        "mottagare_ratt_tecken_antal": tecken_ratt,
        "andel_ratt_tecken": round(andel_ratt_tecken, 4),
        "mottagare": mott_detaljer,
        "uppstroms_fore_info": {k: v for k, v in info_fore.items() if k != "virtuella_lov"},
        "uppstroms_efter_info": {k: v for k, v in info_efter.items() if k != "virtuella_lov"},
        "tid_s": round(time.perf_counter() - t_start, 2),
        "godkand_2026_12_04": bool(
            andel_10cm >= 0.80
            and andel_klass >= 0.80
            and mer_an_en_klass_lag == 0
            and medianfel_m >= 0.0
            and mott_andras >= 1
            and andel_ratt_tecken == 1.0
        ),
    }
    return resultat


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ut", type=Path, default=Path(__file__).resolve().parent / "goteborg_prov.json")
    args = parser.parse_args()
    res = utvardera_goteborg_haga()
    args.ut.write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["godkand_2026_12_04"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
