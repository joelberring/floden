# SPDX-License-Identifier: GPL-3.0-or-later
"""Engångsverktyg som klipper självförsörjande öppna Göteborgs-indata till `exempel/goteborg_*`.

Läser enbart öppna CC0/CC-BY-4.0-källor för Göteborg (`goteborg-test/v1`, `goteborg-guldheden/v2`,
`goteborg-centrum/v8` NMD/vader_luft, `data/referens/goteborg_trafikmangder_amvd.csv`).
Använder aldrig stängda data.
"""

from __future__ import annotations

import csv
import gzip
import json
import math
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from shapely.geometry import Polygon, box

from data_inlasning.nmd import las_nmd, skriv_nmd
from geografi.mappa_horisont import brann_in_nmd_i_k1_markslag
from geografi.markunderlag import klipp_lager
from markmodell.byggnadsregister import ByggnadsKandidat, las_byggnader_gpkg
from markmodell.hinder_oppningar import VATTEN
from markmodell.pipeline import bygg_markmodell_ruta
from markmodell.rutnat import Ruta
from testsvit.k1_io import las_geotiff

REPO_ROT = Path(__file__).resolve().parents[1]
LAGER_ROT = REPO_ROT / "data" / "lokal" / "geo" / "_lager"
HAGA_K1_KALLA = (
    LAGER_ROT
    / "f8da79a8223c34e232665d68d0ff69d6932b1e7cdd5dc951d565d732f9628a93"
    / "mm_-210000_6413500"
)
GULDHEDEN_K1_KALLA = (
    LAGER_ROT
    / "f2d6f9c5365db8400fd1953ec17a746b6e06c80fd6b2aedf979f78af0f4c246e"
    / "mm_-209500_6412000"
)
NMD_KALLA_FIL = (
    LAGER_ROT
    / "dac95aaae40b2000cdd99bb705371d70bac3c8dfa44bd7e03df60283d5ca9113"
    / "nmd.tif"
)
VADER_LUFT_KALLA_MAPP = (
    LAGER_ROT / "7d041a474625033c84bf135b9e62c8811b25af0f7c3f95fd98c544889c48ab9"
)
# Rätt hash för vader_luft:
if not VADER_LUFT_KALLA_MAPP.is_dir():
    VADER_LUFT_KALLA_MAPP = (
        LAGER_ROT
        / "7d041a474625033c84bf135b9e62c8811b25af00f7c3f95fd98c544889c48ab9"
    )
TRAFIK_CSV = REPO_ROT / "data" / "referens" / "goteborg_trafikmangder_amvd.csv"


@dataclass(frozen=True)
class ExempelSpec:
    mapp_namn: str
    projekt_id: str
    projekt_namn: str
    geografi_id: str
    kalla_k1: Path
    bbox_3011: tuple[float, float, float, float]
    karna_3011: tuple[float, float, float, float]
    beskrivning: str
    vagsegment: list[dict[str, Any]]


def _las_trafik_csv() -> list[dict[str, str]]:
    with TRAFIK_CSV.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _bygg_haga_spec() -> ExempelSpec:
    # Verifierade gator i Haga (markslag=1), kopplade till goteborg_trafikmangder_amvd.csv
    return ExempelSpec(
        mapp_namn="goteborg_haga_nya_allen",
        projekt_id="goteborg-haga-nya-allen",
        projekt_namn="Göteborg – Haga och Nya Allén",
        geografi_id="goteborg-haga-exempel",
        kalla_k1=HAGA_K1_KALLA,
        bbox_3011=(-209980.0, 6413560.0, -209540.0, 6414000.0),
        karna_3011=(-209960.0, 6413580.0, -209560.0, 6413980.0),
        beskrivning=(
            "Öppet exempelprojekt i centrala Göteborg (Haga / Nya Allén / Rosenlundskanalen). "
            "Innehåller sluten kvartersstad, kanalvattenyta (markslag=8), Västlänkens schakt "
            "(-7,06 m RH 2000), park/träd (NMD) och tung stadstrafik på Nya Allén, "
            "Sprängkullsgatan och Vasagatan."
        ),
        vagsegment=[
            {
                "id": "nya_allen_v",
                "gatunamn": "Nya Allén (Sprängkullsgatan – Pusterviksgatan)",
                "koordinater": [[-209950.0, 6413912.0], [-209780.0, 6413908.0]],
                "adt_fordon_dygn": 7700.0,
                "andel_tung_pct": 9.0,
                "hastighet_km_h": 44.0,
                "antal_korfalt": 2,
                "vagbredd_m": 8.0,
                "avstand_m": 12.0,
                "gaturum_kvot": 0.45,
                "kalla": (
                    "goteborg_trafikmangder_amvd.csv rad 20 (Nya Allén, ÅMVD 7 700, 2018); "
                    "tung andel 9 % och medianhastighet 44 km/h från Parkgatan rad 27."
                ),
            },
            {
                "id": "nya_allen_o",
                "gatunamn": "Nya Allén (Viktoriagatan – Sprängkullsgatan)",
                "koordinater": [[-209780.0, 6413908.0], [-209580.0, 6413905.0]],
                "adt_fordon_dygn": 10000.0,
                "andel_tung_pct": 9.0,
                "hastighet_km_h": 44.0,
                "antal_korfalt": 2,
                "vagbredd_m": 8.0,
                "avstand_m": 12.0,
                "gaturum_kvot": 0.45,
                "kalla": (
                    "goteborg_trafikmangder_amvd.csv rad 24 (Nya Allén, ÅMVD 10 000, 2019); "
                    "tung andel 9 % och medianhastighet 44 km/h från Parkgatan rad 27."
                ),
            },
            {
                "id": "sprangkullsgatan",
                "gatunamn": "Sprängkullsgatan (Parkgatan – Vasagatan)",
                "koordinater": [
                    [-209708.0, 6413850.0],
                    [-209695.0, 6413810.0],
                    [-209695.0, 6413775.0],
                    [-209715.0, 6413730.0],
                    [-209722.0, 6413690.0],
                    [-209727.0, 6413655.0],
                    [-209743.0, 6413610.0],
                    [-209745.0, 6413580.0],
                ],
                "adt_fordon_dygn": 11700.0,
                "andel_tung_pct": 9.0,
                "hastighet_km_h": 44.0,
                "antal_korfalt": 2,
                "vagbredd_m": 8.0,
                "avstand_m": 10.0,
                "gaturum_kvot": 0.85,
                "kalla": (
                    "goteborg_trafikmangder_amvd.csv rad 34 (Sprängkullsgatan, ÅMVD 11 700, 2018); "
                    "tung andel 9 % och medianhastighet 44 km/h från anslutande Parkgatan rad 27."
                ),
            },
            {
                "id": "vasagatan",
                "gatunamn": "Vasagatan (Haga Kyrkogata – Sprängkullsgatan)",
                "koordinater": [[-209727.0, 6413655.0], [-209575.0, 6413655.0]],
                "adt_fordon_dygn": 6900.0,
                "andel_tung_pct": 12.0,
                "hastighet_km_h": 20.0,
                "antal_korfalt": 2,
                "vagbredd_m": 7.0,
                "avstand_m": 10.0,
                "gaturum_kvot": 0.75,
                "kalla": (
                    "goteborg_trafikmangder_amvd.csv rad 37 (Vasagatan, ÅMVD 6 900, 2020); "
                    "tung andel 12 % och medianhastighet 20 km/h från Vasagatan rad 38."
                ),
            },
        ],
    )


def _bygg_guldheden_spec() -> ExempelSpec:
    return ExempelSpec(
        mapp_namn="goteborg_guldheden_dr_allard",
        projekt_id="goteborg-guldheden-dr-allard",
        projekt_namn="Göteborg – Guldheden och Doktor Allards Gata",
        geografi_id="goteborg-guldheden-exempel",
        kalla_k1=GULDHEDEN_K1_KALLA,
        bbox_3011=(-209500.0, 6412050.0, -209100.0, 6412450.0),
        karna_3011=(-209490.0, 6412060.0, -209110.0, 6412440.0),
        beskrivning=(
            "Öppet exempelprojekt i Guldheden (Doktor Allards Gata / Doktor Fries Torg). "
            "Kuperad urbergsterräng (~37 m höjdskillnad), grönstråk med NMD-skog och "
            "referenskällan mindre-hackspett-goteborg-2023, uppmätt tung trafikandel och "
            "hastighet samt komplett surrogat-LHS-designrum."
        ),
        vagsegment=[
            {
                "id": "dr_allards_gata_s",
                "gatunamn": "Doktor Allards Gata (Dr Forselius Gata – Dr Westrings Gata)",
                "koordinater": [
                    [-209452.0, 6412080.0],
                    [-209450.0, 6412120.0],
                    [-209450.0, 6412160.0],
                ],
                "adt_fordon_dygn": 4900.0,
                "andel_tung_pct": 10.0,
                "hastighet_km_h": 37.0,
                "antal_korfalt": 2,
                "vagbredd_m": 7.5,
                "avstand_m": 10.0,
                "gaturum_kvot": 0.40,
                "kalla": (
                    "goteborg_trafikmangder_amvd.csv rad 2 (Doktor Allards Gata, ÅMVD 4 900, "
                    "10 % tung, median 37 km/h, P85 39 km/h, 2018)."
                ),
            },
            {
                "id": "dr_allards_gata_n",
                "gatunamn": "Doktor Allards Gata (Wavrinskys Plats – Dr Fries Torg)",
                "koordinater": [
                    [-209450.0, 6412160.0],
                    [-209452.0, 6412240.0],
                    [-209462.0, 6412280.0],
                    [-209478.0, 6412320.0],
                ],
                "adt_fordon_dygn": 2500.0,
                "andel_tung_pct": 8.0,
                "hastighet_km_h": 48.0,
                "antal_korfalt": 2,
                "vagbredd_m": 7.5,
                "avstand_m": 10.0,
                "gaturum_kvot": 0.35,
                "kalla": (
                    "goteborg_trafikmangder_amvd.csv rad 6 (Doktor Allards Gata, ÅMVD 2 500, "
                    "8 % tung, median 48 km/h, P85 50 km/h, 2018)."
                ),
            },
            {
                "id": "dr_fries_torg_strak",
                "gatunamn": "Doktor Fries Torg / Guldhedens spårvagnsstråk",
                "koordinater": [
                    [-209222.0, 6412108.0],
                    [-209290.0, 6412240.0],
                    [-209335.0, 6412354.0],
                ],
                "adt_fordon_dygn": 2100.0,
                "andel_tung_pct": 8.0,
                "hastighet_km_h": 48.0,
                "antal_korfalt": 2,
                "vagbredd_m": 7.0,
                "avstand_m": 12.0,
                "gaturum_kvot": 0.30,
                "kalla": (
                    "goteborg_trafikmangder_amvd.csv rad 3 (Doktor Fries Torg – Dr Forselius Gata, "
                    "ÅMVD 2 100, 2020); tung andel 8 % och medianhastighet 48 km/h från rad 6."
                ),
            },
        ],
    )


def _klipp_k1_subruta(spec: ExempelSpec, mal_k1_rot: Path, nmd_fil: Path) -> Path:
    e0, n0, e1, n1 = spec.bbox_3011
    sida_m = e1 - e0
    if abs((n1 - n0) - sida_m) > 1e-6:
        raise ValueError(f"Delruta måste vara kvadratisk: {spec.bbox_3011}")

    terr_full, g = las_geotiff(spec.kalla_k1 / "terrang.tif")
    slag_full, _ = las_geotiff(spec.kalla_k1 / "markslag.tif")
    osak_full, _ = las_geotiff(spec.kalla_k1 / "osakerhet.tif")

    px = float(g.pixelstorlek_x)
    c0 = int(round((e0 - g.x_min) / px))
    c1 = int(round((e1 - g.x_min) / px))
    r0 = int(round((g.y_max - n1) / px))
    r1 = int(round((g.y_max - n0) / px))

    terr_sub = np.asarray(terr_full[r0:r1, c0:c1], dtype=np.float32)
    slag_sub = np.asarray(slag_full[r0:r1, c0:c1], dtype=np.uint8).copy()
    osak_sub = np.asarray(osak_full[r0:r1, c0:c1], dtype=np.float32)

    # Behåll vatten (8) men rensa byggnad (9) så bygg_markmodell_ruta bränner in exakt
    # från klippta byggnadspolygoner utan restceller längs klippkanten.
    slag_sub = np.where(slag_sub == VATTEN, np.uint8(VATTEN), np.uint8(1))

    bygg_poster = las_byggnader_gpkg(spec.kalla_k1 / "byggnader.gpkg")
    klipp_box = box(e0, n0, e1, n1)
    kandidater: list[ByggnadsKandidat] = []
    for bp in bygg_poster:
        poly = Polygon(bp.polygon, bp.hal)
        if not poly.is_valid:
            poly = poly.buffer(0.0)
        if not poly.intersects(klipp_box):
            continue
        inter = poly.intersection(klipp_box)
        if inter.is_empty or inter.area < 4.0:
            continue
        geoms = [inter] if inter.geom_type == "Polygon" else list(getattr(inter, "geoms", []))
        for idx_g, gpoly in enumerate(geoms):
            if gpoly.geom_type != "Polygon" or gpoly.area < 4.0:
                continue
            ext = tuple((float(x), float(y)) for x, y in gpoly.exterior.coords[:-1])
            if len(ext) < 3:
                continue
            hal = tuple(
                tuple((float(x), float(y)) for x, y in ring.coords[:-1])
                for ring in gpoly.interiors
                if len(ring.coords) >= 4
            )
            bid = bp.byggnad_id if idx_g == 0 else f"{bp.byggnad_id}_{idx_g}"
            kandidater.append(
                ByggnadsKandidat(
                    polygon=ext,
                    hal=hal,
                    kalla=bp.kalla,
                    byggnad_id=bid,
                    tak_rh2000=float(bp.takhojd_rh2000),
                    hojd_m=float(bp.hojd_m),
                    vaningar=bp.vaningar,
                    andamal=bp.andamal,
                    takform=bp.takform,
                )
            )

    ruta = Ruta(e_min_m=e0, n_min_m=n0, storlek_m=sida_m, overlapp_m=0.0, upplosning_m=px)
    if mal_k1_rot.exists():
        shutil.rmtree(mal_k1_rot)
    mal_k1_rot.mkdir(parents=True, exist_ok=True)
    res = bygg_markmodell_ruta(
        ruta,
        mal_k1_rot,
        grund_z=terr_sub,
        markslag_grund=slag_sub,
        byggnadskandidater=kandidater,
        byggnadshojd_fran_laser=False,
        avstand_till_punkt_m=osak_sub,
        kodversion="goteborg-cc0-klipp",
        start_tid="2026-12-03T12:00:00+00:00",
    )
    andrade = brann_in_nmd_i_k1_markslag(res.katalog, nmd_fil)
    print(
        f"  [{spec.mapp_namn}] K1 {res.ruta.namn}: {len(kandidater)} byggnader, "
        f"NMD-brända celler={andrade}"
    )
    return res.katalog


def _bygg_vader_vind_csv(vader_mapp: Path, ut_csv: Path) -> None:
    """Bygger 8 760 timmars vindserie (CSV) direkt ur SMHI 71420 Göteborg A (2025) + vindros."""
    vindros = json.loads((vader_mapp / "vindros.json").read_text(encoding="utf-8"))
    sektorer = vindros["sektorer"]
    vikter = np.array([float(s["andel_av_vind_pct"]) for s in sektorer], dtype=np.float64)
    vikter /= vikter.sum()
    vinklar = np.array([float(s["centrum_grad"]) for s in sektorer], dtype=np.float64)

    # Deterministisk kvotfördelning över 16 SMHI-riktningar (exakt samma frekvens som vindros.json)
    rader_ut: list[tuple[str, float, float]] = []
    kum = np.cumsum(vikter)
    with gzip.open(vader_mapp / "vader_timserie.csv.gz", "rt", encoding="utf-8") as fh:
        lasare = csv.DictReader(fh)
        for idx, rad in enumerate(lasare):
            if idx >= 8760:
                break
            tid = str(rad["tid_iso"])
            u_str = (rad.get("vindhastighet_m_s") or "").strip()
            u = float(u_str) if u_str else float(vindros["medelvind_m_s"])
            if not math.isfinite(u) or u < 0.0:
                u = float(vindros["medelvind_m_s"])
            # Golden-ratio-sekvens för jämn men deterministisk koppling mot vindrosens sektorandelar
            fas = ((idx * 0.6180339887498949) % 1.0)
            sek_idx = int(np.searchsorted(kum, fas, side="right"))
            sek_idx = min(sek_idx, len(vinklar) - 1)
            rader_ut.append((tid, float(vinklar[sek_idx]), round(u, 3)))

    with ut_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["tid", "vindriktning_grad", "vindhastighet_m_s"])
        w.writerows(rader_ut)


def forbered_exempel(spec: ExempelSpec) -> None:
    proj_rot = REPO_ROT / "exempel" / spec.mapp_namn
    indata = proj_rot / "indata"
    indata.mkdir(parents=True, exist_ok=True)

    # 1. Klipp NMD med 500 m kontextbuffert runt rutan
    nmd_full = las_nmd(NMD_KALLA_FIL)
    e0, n0, e1, n1 = spec.bbox_3011
    nmd_sub, _ = klipp_lager(nmd_full, (e0 - 500.0, n0 - 500.0, e1 + 500.0, n1 + 500.0))
    nmd_dir = indata / "nmd"
    nmd_dir.mkdir(parents=True, exist_ok=True)
    nmd_fil = nmd_dir / "nmd.tif"
    skriv_nmd(nmd_sub, nmd_fil)
    (nmd_dir / "nmd.json").write_text(
        json.dumps(
            {
                "kalla": (
                    "Naturvårdsverket NMD 2018 basskikt 10 m, klippt ur öppna goteborg-centrum/v8"
                ),
                "licens": "CC0-1.0",
                "epsg": 3011,
                "utbredning_3011": list(nmd_sub.utbredning),
                "cell_m": float(nmd_sub.cell_m),
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    (nmd_dir / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0"\n'
        'kalla = "Naturvårdsverket NMD 2018 basskikt 10 m (CC0)."\n',
        encoding="utf-8",
    )

    # 2. Klipp K1 v2-subruta och bränn in NMD i markslag.tif
    _klipp_k1_subruta(spec, indata / "k1", nmd_fil)

    # 3. Kopiera öppna SMHI vader_luft-filer + bygg vind-CSV för K21 luft
    vl_dir = indata / "vader_luft"
    vl_dir.mkdir(parents=True, exist_ok=True)
    for filnamn in (
        "bakgrund_luft.json",
        "utci_sommar.json",
        "vindros.json",
        "vader_timserie.csv.gz",
    ):
        shutil.copy2(VADER_LUFT_KALLA_MAPP / filnamn, vl_dir / filnamn)
    _bygg_vader_vind_csv(vl_dir, vl_dir / "vader_vind.csv")
    (vl_dir / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC-BY-4.0"\n'
        'kalla = "SMHI Öppna data station 71420 Göteborg A (2025). © SMHI."\n',
        encoding="utf-8",
    )

    # 4. Spara trafiksegment (uppmätt ÅMVD från goteborg_trafikmangder_amvd.csv)
    trafik_dok = {
        "kalla": (
            "Göteborgs Stad – Trafikmängdskatalogen "
            "(data/referens/goteborg_trafikmangder_amvd.csv)"
        ),
        "licens": "CC0-1.0",
        "koordinatsystem": "EPSG:3011",
        "segment": spec.vagsegment,
    }
    (indata / "trafiksegment.json").write_text(
        json.dumps(trafik_dok, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # 5. Rot-oppenhet.toml & projekt.json
    (proj_rot / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\n'
        "oppen = true\n"
        'licens = "CC0-1.0"\n'
        'kalla = "Göteborgs Stad (öppen höjdmodell 2022 & baskarta, CC0), '
        'Naturvårdsverket NMD (CC0) samt SMHI (CC-BY-4.0)."\n'
        'anledning = "Självförsörjande öppet Göteborgsexempel utan stängda data."\n',
        encoding="utf-8",
    )
    (proj_rot / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": "floden-exempel/v1",
                "projekt_id": spec.projekt_id,
                "namn": spec.projekt_namn,
                "kommun": "goteborg",
                "geografi": f"{spec.geografi_id}@v1",
                "koordinatsystem": "EPSG:3011",
                "hojdsystem": "RH 2000",
                "karna_3011": list(spec.karna_3011),
                "avgransning_3011": list(spec.karna_3011),
                "k1_utbredning_3011": list(spec.bbox_3011),
                "beskrivning": spec.beskrivning,
                "oppen": True,
                "licens": "CC0-1.0 / CC-BY-4.0 (SMHI)",
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    for spec in (_bygg_haga_spec(), _bygg_guldheden_spec()):
        forbered_exempel(spec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
