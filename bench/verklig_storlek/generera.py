"""Bygger mätfallet i verklig storlek (paket 0.2): ett påhittat område på 1 874 x 1 874 m.

Kör från repots rot:

    PYTHONPATH=src python bench/verklig_storlek/generera.py [--ut bench/verklig_storlek/data]

Området är en enda K1 v2-ruta med 1 m-celler, alltså 1 874 x 1 874 = 3 511 876 celler, samma
cellantal som serverns nekade sol- och VSC-jobb (körloggen 2026-11-30). Allt är PÅHITTAT och
deterministiskt (fast frö): samma kod ger samma rutor, samma recept och samma frågor.

Innehåll:
- Terräng med relief: grundlutning, några kullar, mjukt brus (ca 15 m höjdskillnad) och ett
  sextiotal sänkor (0,3-2 m djupa) som ger blåytor vid skyfall.
- Gatunät: 12 gator i vardera riktningen (12 m breda, hårdgjorda), 121 kvarter.
- Varje kvarter är delat i en västra och en östra halva. En halva är antingen bebyggd (3-5 hus
  med höjd 6-42 m, några hundra hus totalt), barrskog (habitat för barrskog-nacka) eller
  ädellövskog (inte habitat). Skogshalvorna har träd (vegetation.tif) och markslaget skog i K1.
- Ett NMD-likt klassraster (10 m, klasskoder som NMD-basskiktet): vägar 53, hus 51, barrskog 111,
  ädellöv 116 och övrig öppen mark 42. Fläckarna är separerade så att barrskog-nacka får fler än
  120 habitatfläckar, som i serverns verkliga projekt (125 och 403). Antalet räknas med
  ekologipaketets egen funktion och skrivs i `varld.json`.

Frågorna (K20) skrivs i `<ut>/fragor/` med de förval som ett projekt i Stockholm får idag
(`data/kommuner/stockholm.toml`, `kommuner.projekt.skriv_fragor`): bara läget idag (scenariot
`bas`), en fråga per ämne, så att varje ämne körs som en egen körning som i webbens "läget idag".
Ekologin läser NMD som indata `nmd` (projekten läser samma klassraster via `geografi`).

Genererad data checkas inte in (`bench/verklig_storlek/data/` står i .gitignore).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

FRO = 20261204
SIDA_M = 1874.0
"""1 874 m med 1 m-celler: 3 511 876 celler, serverns tal."""
UPPLOSNING_M = 1.0
E0_M = 150_000.0
N0_M = 6_575_000.0
"""Sydvästra hörnet i SWEREF 99 18 00 (EPSG:3011). Platsen styr bara solläget."""
KALLA = "bench-verklig-storlek"
KODVERSION = "bench-verklig-storlek/1"
START_TID = "2026-12-04T00:00:00+01:00"  # fast: samma värld ger samma recept

ANTAL_GATOR = 12
GATA_BREDD_M = 12.0
HOJDER_M = (6.0, 9.0, 12.0, 15.0, 18.0, 21.0, 24.0, 30.0, 36.0, 42.0)
HOJD_VIKTER = (0.10, 0.10, 0.12, 0.14, 0.14, 0.12, 0.10, 0.08, 0.06, 0.04)
ANDEL_BARRSKOG = 0.60
ANDEL_ADELLOV = 0.10
ANTAL_SANKOR = 60
ANTAL_KULLAR = 7

NMD_CELL_M = 10.0
NMD_OPPEN = 42
NMD_HUS = 51
NMD_VAG = 53
NMD_TALL = 111
NMD_ADELLOV = 116

KOMMUN = "stockholm"
AMNEN = ("skyfall", "sol", "vsc", "ekologi")
EXTRA_AMNEN = ("ekologi_max500", "svf")
"""Inte förval: ekologi med höjt fläcktak (kalibrering) och SVF (i projektets dagsljusfråga)."""


@dataclass(frozen=True)
class Halva:
    """En kvartershalva: (x0, x1, y0, y1) i meter från sydvästra hörnet, och typen."""

    x0: float
    x1: float
    y0: float
    y1: float
    typ: str  # "bebyggd" | "barrskog" | "adellov"


# --- Geometri ------------------------------------------------------------------------------------


def gatucentra() -> NDArray[np.float64]:
    """Gatornas mittlinjer (samma i x och y), jämnt fördelade med halv gata innanför kanten."""
    steg = SIDA_M / ANTAL_GATOR
    return np.asarray([steg * (k + 0.5) for k in range(ANTAL_GATOR)], dtype=np.float64)


def kvarter() -> list[tuple[float, float, float, float]]:
    """(x0, x1, y0, y1) för kvarteren mellan gatorna (ytterkanten mot rutans kant ingår inte)."""
    c = gatucentra()
    h = GATA_BREDD_M / 2.0
    return [
        (c[i] + h, c[i + 1] - h, c[j] + h, c[j + 1] - h)
        for i in range(len(c) - 1)
        for j in range(len(c) - 1)
    ]


def halvor(rng: np.random.Generator) -> list[Halva]:
    ut: list[Halva] = []
    for x0, x1, y0, y1 in kvarter():
        xm = (x0 + x1) / 2.0
        for a, b in ((x0, xm), (xm, x1)):
            r = rng.random()
            typ = (
                "barrskog"
                if r < ANDEL_BARRSKOG
                else ("adellov" if r < ANDEL_BARRSKOG + ANDEL_ADELLOV else "bebyggd")
            )
            ut.append(Halva(a, b, y0, y1, typ))
    return ut


def skogsellips(h: Halva, rng: np.random.Generator) -> tuple[float, float, float, float]:
    """(cx, cy, a, b): axelparallell ellips som ryms i halvan med minst 5 m marginal."""
    bredd, hojd = h.x1 - h.x0, h.y1 - h.y0
    a = min(float(rng.uniform(28.0, 31.0)), bredd / 2.0 - 5.0)
    b = min(float(rng.uniform(58.0, 66.0)), hojd / 2.0 - 5.0)
    cx = (h.x0 + h.x1) / 2.0 + float(rng.uniform(-1.0, 1.0)) * max(0.0, bredd / 2.0 - 5.0 - a)
    cy = (h.y0 + h.y1) / 2.0 + float(rng.uniform(-1.0, 1.0)) * max(0.0, hojd / 2.0 - 5.0 - b)
    return cx, cy, a, b


Hus = tuple[float, float, float, float, float]


def hus_i_halva(h: Halva, rng: np.random.Generator) -> list[Hus]:
    """(x0, x1, y0, y1, hojd_m) för 3-5 hus i rader; ibland två hus i samma rad (punkthus)."""
    ut: list[tuple[float, float, float, float, float]] = []
    rader = int(rng.integers(3, 6))
    radhojd = (h.y1 - h.y0) / rader
    for k in range(rader):
        ry0 = h.y0 + k * radhojd
        langd = float(rng.uniform(0.55, 0.8)) * radhojd
        y0 = ry0 + (radhojd - langd) / 2.0
        bredd_halva = h.x1 - h.x0
        if rng.random() < 0.3:
            # två punkthus bredvid varandra
            for s in (0, 1):
                b = float(rng.uniform(12.0, 18.0))
                xc = h.x0 + bredd_halva * (0.27 + 0.46 * s)
                hojd = float(rng.choice(HOJDER_M, p=HOJD_VIKTER))
                ut.append((xc - b / 2.0, xc + b / 2.0, y0, y0 + min(langd, 20.0), hojd))
        else:
            b = float(rng.uniform(12.0, 22.0))
            marg = 6.0
            xc = float(rng.uniform(h.x0 + marg + b / 2.0, h.x1 - marg - b / 2.0))
            hojd = float(rng.choice(HOJDER_M, p=HOJD_VIKTER))
            ut.append((xc - b / 2.0, xc + b / 2.0, y0, y0 + langd, hojd))
    return ut


@dataclass(frozen=True)
class Varld:
    halvor: tuple[Halva, ...]
    ellipser: tuple[tuple[str, float, float, float, float], ...]  # (typ, cx, cy, a, b)
    hus: tuple[tuple[float, float, float, float, float], ...]
    kullar: tuple[tuple[float, float, float, float], ...]  # (x, y, amplitud, radie)
    sankor: tuple[tuple[float, float, float, float], ...]  # (x, y, djup, radie)
    brus: NDArray[np.float64]  # grovt rutnät för mjukt brus


def skapa_varld(fro: int = FRO) -> Varld:
    rng = np.random.default_rng(fro)
    hv = halvor(rng)
    ellipser: list[tuple[str, float, float, float, float]] = []
    hus: list[tuple[float, float, float, float, float]] = []
    for h in hv:
        if h.typ == "bebyggd":
            hus.extend(hus_i_halva(h, rng))
        else:
            ellipser.append((h.typ, *skogsellips(h, rng)))
    kullar = tuple(
        (
            float(rng.uniform(0, SIDA_M)),
            float(rng.uniform(0, SIDA_M)),
            float(rng.uniform(3.0, 8.0)),
            float(rng.uniform(120.0, 320.0)),
        )
        for _ in range(ANTAL_KULLAR)
    )
    sankor = tuple(
        (
            float(rng.uniform(20, SIDA_M - 20)),
            float(rng.uniform(20, SIDA_M - 20)),
            float(rng.uniform(0.3, 2.0)),
            float(rng.uniform(6.0, 40.0)),
        )
        for _ in range(ANTAL_SANKOR)
    )
    brus = rng.normal(0.0, 1.0, size=(14, 14))
    return Varld(tuple(hv), tuple(ellipser), tuple(hus), kullar, sankor, brus)


def terrang_z(v: Varld, x: NDArray[np.float64], y: NDArray[np.float64]) -> NDArray[np.float32]:
    """Markhöjd (RH 2000) i punkterna (x, y) relativt sydvästra hörnet."""
    from scipy.ndimage import map_coordinates

    z = 22.0 + 0.004 * (y - SIDA_M / 2.0) - 0.002 * (x - SIDA_M / 2.0)
    n = v.brus.shape[0]
    rad = (SIDA_M - y) / SIDA_M * (n - 1)
    kol = x / SIDA_M * (n - 1)
    brus = map_coordinates(v.brus, [rad.ravel(), kol.ravel()], order=3, mode="nearest")
    z = z + 2.5 * brus.reshape(x.shape)
    for kx, ky, amp, r in v.kullar:
        z = z + amp * np.exp(-((x - kx) ** 2 + (y - ky) ** 2) / r**2)
    for sx, sy, djup, r in v.sankor:
        z = z - djup * np.exp(-(((x - sx) ** 2 + (y - sy) ** 2) / r**2) ** 2)
    return np.asarray(z, dtype=np.float32)


def _gatumask(x: NDArray[np.float64], y: NDArray[np.float64]) -> NDArray[np.bool_]:
    c = gatucentra()
    dx = np.min(np.abs(x[..., None] - c), axis=-1)
    dy = np.min(np.abs(y[..., None] - c), axis=-1)
    return (dx < GATA_BREDD_M / 2.0) | (dy < GATA_BREDD_M / 2.0)


def _ellipsmask(
    v: Varld, x: NDArray[np.float64], y: NDArray[np.float64], typer: tuple[str, ...]
) -> NDArray[np.bool_]:
    ut = np.zeros(x.shape, dtype=bool)
    for typ, cx, cy, a, b in v.ellipser:
        if typ in typer:
            ut |= ((x - cx) / a) ** 2 + ((y - cy) / b) ** 2 <= 1.0
    return ut


# --- K1 ------------------------------------------------------------------------------------------


def bygg_k1(v: Varld, ut: Path) -> Path:
    from markmodell.byggnadsregister import ByggnadsKandidat
    from markmodell.hinder_oppningar import GRAS, HARDGJORT, SKOG
    from markmodell.pipeline import bygg_markmodell_ruta
    from markmodell.rutnat import Ruta

    ruta = Ruta(E0_M, N0_M, SIDA_M, 0.0, UPPLOSNING_M)
    e, n = ruta.cell_centra_en()
    ee, nn = np.meshgrid(e, n)
    x, y = ee - E0_M, nn - N0_M
    z = terrang_z(v, x, y)
    gata = _gatumask(x, y)
    skog = _ellipsmask(v, x, y, ("barrskog", "adellov"))
    markslag = np.where(gata, HARDGJORT, np.where(skog, SKOG, GRAS)).astype(np.uint8)
    # Träd i skogsfläckarna: 14-22 m, mjukt varierande (deterministiskt ur läget).
    veg = np.where(skog, 18.0 + 4.0 * np.sin(x / 23.0) * np.cos(y / 17.0), 0.0).astype(np.float32)
    del ee, nn, x, y, gata, skog
    kandidater = [
        ByggnadsKandidat(
            polygon=(
                (E0_M + x0, N0_M + y0),
                (E0_M + x1, N0_M + y0),
                (E0_M + x1, N0_M + y1),
                (E0_M + x0, N0_M + y1),
            ),
            kalla=KALLA,
            kalla_id=f"hus_{i:04d}",
            hojd_m=h,
        )
        for i, (x0, x1, y0, y1, h) in enumerate(v.hus)
    ]
    ut.mkdir(parents=True, exist_ok=True)
    res = bygg_markmodell_ruta(
        ruta,
        ut,
        grund_z=z,
        markslag_grund=markslag,
        byggnadskandidater=kandidater,
        byggnadshojd_fran_laser=False,
        vegetation_hojd_m=veg,
        vegetation_upplosning_m=UPPLOSNING_M,
        kodversion=KODVERSION,
        start_tid=START_TID,
    )
    return Path(res.katalog)


# --- NMD-likt klassraster ------------------------------------------------------------------------


def bygg_nmd(v: Varld) -> tuple[NDArray[np.uint8], float, float, float]:
    """Klassraster på 10 m över hela området (188 x 188 celler, 6 m utanför rutan i norr/öst)."""
    from rasterio.features import rasterize
    from rasterio.transform import from_origin

    n = int(np.ceil(SIDA_M / NMD_CELL_M))
    xc = (np.arange(n) + 0.5) * NMD_CELL_M
    yc = n * NMD_CELL_M - (np.arange(n) + 0.5) * NMD_CELL_M
    x, y = np.meshgrid(xc, yc)
    klasser = np.full((n, n), NMD_OPPEN, dtype=np.uint8)
    klasser = np.where(_ellipsmask(v, x, y, ("barrskog",)), np.uint8(NMD_TALL), klasser)
    klasser = np.where(_ellipsmask(v, x, y, ("adellov",)), np.uint8(NMD_ADELLOV), klasser)
    klasser = np.where(_gatumask(x, y), np.uint8(NMD_VAG), klasser)
    y_max = N0_M + n * NMD_CELL_M
    transform = from_origin(E0_M, y_max, NMD_CELL_M, NMD_CELL_M)
    ringar = [
        {
            "type": "Polygon",
            "coordinates": [
                [
                    [E0_M + x0, N0_M + y0],
                    [E0_M + x1, N0_M + y0],
                    [E0_M + x1, N0_M + y1],
                    [E0_M + x0, N0_M + y1],
                    [E0_M + x0, N0_M + y0],
                ]
            ],
        }
        for x0, x1, y0, y1, _h in v.hus
    ]
    hus = rasterize(
        ((r, 1) for r in ringar), out_shape=(n, n), transform=transform, fill=0, dtype="uint8"
    )
    klasser = np.where(hus > 0, np.uint8(NMD_HUS), klasser).astype(np.uint8)
    return klasser, E0_M, y_max, NMD_CELL_M


def rakna_flackar(klasser: NDArray[np.uint8], x_min: float, y_max: float, cell: float) -> int:
    """Habitatfläckar för barrskog-nacka (huvudscenariot), räknade med ekologipaketets funktion."""
    from ekologi import extrahera_habitatflackar, hamta_natverk, till_artprofil

    nv = hamta_natverk("barrskog-nacka")
    profil = till_artprofil(nv, nv.scenario().scenario_id)
    hk = extrahera_habitatflackar(klasser, profil, cell_m=cell, x_min_m=x_min, y_max_m=y_max)
    return len(hk.flackar)


# --- Frågor (K20) --------------------------------------------------------------------------------


def _rel(fran: Path, till: Path) -> str:
    import os

    return Path(os.path.relpath(till, fran)).as_posix()


def skriv_fragor(ut: Path, k1: Path, nmd: Path) -> dict[str, Path]:
    from kommuner.konfig import las_kommun
    from kommuner.projekt import _ekologi_natverk, _skyfall_parametrar

    kommun = las_kommun(KOMMUN)
    d = kommun.dagsljus
    par_v, regn_text = _skyfall_parametrar(kommun)
    natverk = _ekologi_natverk(kommun)
    fdir = ut / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    bas = _rel(fdir, k1)
    nmd_rel = _rel(fdir, nmd)
    fok = f"[{E0_M:.1f}, {N0_M:.1f}, {E0_M + SIDA_M:.1f}, {N0_M + SIDA_M:.1f}]"
    dagpar = (
        f'datum = {json.dumps(list(d["datum"]))}, steg_min = {int(d["steg_min"])}, '
        f'azimutriktningar = {int(d["azimutriktningar"])}, cellstorlek_m = {d["cellstorlek_m"]}, '
        f'hojd_max_m = {d["hojd_max_m"]}, h_min_grader = {d["h_min_grader"]}'
    )
    svfpar = (
        f'azimutriktningar = {int(d["azimutriktningar"])}, cellstorlek_m = {d["cellstorlek_m"]}, '
        f'hojd_max_m = {d["hojd_max_m"]}, h_min_grader = {d["h_min_grader"]}'
    )
    vscpar = (
        f'cellstorlek_m = {d["cellstorlek_m"]}, hojd_max_m = {d["hojd_max_m"]}, '
        f'h_min_grader = {d["h_min_grader"]}, fasad_steg_m = {d["fasad_steg_m"]}, '
        f'vaningshojd_m = {d["vaningshojd_m"]}'
    )
    analyser: dict[str, list[str]] = {
        "skyfall": [
            'id = "skyfall"',
            'losare = "vatten.statisk_fyllning"',
            f"fokus = {fok}",
            f"parametrar = {{ {par_v} }}",
        ],
        "sol": ['id = "sol"', 'losare = "dagsljus.soltimmar_mark"', f"fokus = {fok}",
                f"parametrar = {{ {dagpar} }}"],
        "svf": ['id = "svf"', 'losare = "dagsljus.svf_mark"', f"fokus = {fok}",
                f"parametrar = {{ {svfpar} }}"],
        "vsc": ['id = "vsc"', 'losare = "dagsljus.vsc_fasad"', f"fokus = {fok}",
                f"parametrar = {{ {vscpar} }}"],
        "ekologi": ['id = "konnektivitet"', 'losare = "ekologi.konnektivitet"', f"fokus = {fok}",
                    f'parametrar = {{ natverk = "{natverk}" }}',
                    f'indata = {{ nmd = "{nmd_rel}" }}'],
        "ekologi_max500": ['id = "konnektivitet"', 'losare = "ekologi.konnektivitet"',
                           f"fokus = {fok}",
                           f'parametrar = {{ natverk = "{natverk}", max_flackar = 500 }}',
                           f'indata = {{ nmd = "{nmd_rel}" }}'],
    }  # fmt: skip
    ut_filer: dict[str, Path] = {}
    for amne, rader in analyser.items():
        text = "\n".join(
            [
                f"# Mätfall i verklig storlek (bench/verklig_storlek), ämne {amne}: läget idag.",
                f"# PÅHITTAT område, förval från data/kommuner/{KOMMUN}.toml. Regn: {regn_text}.",
                'kontrakt = "K20/v1"',
                f'fraga_id = "bench-verklig-storlek-{amne.replace("_", "-")}"',
                f'beskrivning = "Mätfall i verklig storlek: {amne}, läget idag (påhittat område)."',
                "",
                "[scenarier.bas]",
                f'bas = "{bas}"',
                "",
                "[[analyser]]",
                *rader,
                "",
            ]
        )
        fil = fdir / f"{amne}.toml"
        fil.write_text(text, encoding="utf-8")
        ut_filer[amne] = fil
    return ut_filer


# --- Huvudprogram --------------------------------------------------------------------------------


def generera(ut: Path, fro: int = FRO) -> dict[str, Any]:
    from data_inlasning.nmd import NmdLager, skriv_nmd

    t0 = time.perf_counter()
    if ut.exists():
        shutil.rmtree(ut)
    ut.mkdir(parents=True)
    v = skapa_varld(fro)
    k1_bas = ut / "k1"
    ruta_dir = bygg_k1(v, k1_bas)
    t_k1 = time.perf_counter() - t0
    klasser, x_min, y_max, cell = bygg_nmd(v)
    nmd_fil = ut / "ekologi" / "nmd.tif"
    skriv_nmd(NmdLager(klasser, x_min, y_max, cell), nmd_fil)
    flackar = rakna_flackar(klasser, x_min, y_max, cell)
    fragor = skriv_fragor(ut, k1_bas, nmd_fil)
    typer = [h.typ for h in v.halvor]
    meta: dict[str, Any] = {
        "kodversion": KODVERSION,
        "fro": fro,
        "sida_m": SIDA_M,
        "upplosning_m": UPPLOSNING_M,
        "celler": int(round(SIDA_M / UPPLOSNING_M)) ** 2,
        "e0_m": E0_M,
        "n0_m": N0_M,
        "k1_ruta": ruta_dir.name,
        "antal_hus": len(v.hus),
        "hushojd_m": {"min": min(h[4] for h in v.hus), "max": max(h[4] for h in v.hus)},
        "kvartershalvor": {t: typer.count(t) for t in ("bebyggd", "barrskog", "adellov")},
        "antal_sankor": len(v.sankor),
        "nmd_cell_m": cell,
        "habitatflackar_barrskog_nacka": flackar,
        "fragor": {k: str(p.relative_to(ut)) for k, p in fragor.items()},
        "tid_k1_s": round(t_k1, 1),
        "tid_totalt_s": round(time.perf_counter() - t0, 1),
    }
    (ut / "varld.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return meta


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--ut", type=Path, default=Path(__file__).resolve().parent / "data")
    p.add_argument("--fro", type=int, default=FRO)
    a = p.parse_args(argv)
    meta = generera(a.ut, a.fro)
    json.dump(meta, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
