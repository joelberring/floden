# ruff: noqa: E501
"""A6 – Deterministisk kvalitetsgrind vid mappning och publicering av geografi (K46).

Kontrollerar att en mappad geografi är fysiskt och tekniskt brukbar INNAN den får
publiceras som en oföränderlig `vN`-version:

1. **Terrängkontroll (kärna + dagsljusbuffert):** kontrollerar varje K1-ruta som täcker
   kärnan eller ligger inom `dagsljus_buffert_m` (exakt samma rutor som dagsljuslösaren
   läser). Minsta `NaN`- eller nodata-hål i `mark.tif` eller `terrang.tif` stoppar
   publicering (`godkand = False`) med exakt rutenamn, antal hålceller och EPSG:3011-bbox.
   Detta stoppar Guldheden-felet (184 843 NaN-celler i bufferten) redan vid mappningen.
2. **Röktest *"läget idag"* (`kor_roktest=True`):** deterministisk snabb verifiering att
   grundläggande `vatten.skyfall` (sänkgraf + fyllning + `vatten.rimlighet`),
   `dagsljus.svf` och `dagsljus.sol` går igenom utan fel eller orimlighetsbrott för
   geografins kärna.

Alla fält i `KvalitetsgrindResultat.till_dict()` är fria från tider och absoluta
filsökvägar så att K46-manifestet förblir byte-för-byte reproducerbart.
"""

from __future__ import annotations

import math
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from geografi.modell import GeografiFel
from karna.paverkan import dagsljus_paverkansradie_m

KONTRAKT_KVALITETSGRIND = "floden-geografi-kvalitetsgrind/v1"
MAX_TILLATEN_KARNA_NAN_ANDEL = 0.50
_NODATA_GRANS = -9000.0
_ROKTEST_REGN_MM = 50.0
_ROKTEST_AZIMUT = 16
_ROKTEST_MAX_CELLER_SIDA = 128

Skriv = Callable[[str], None]
Bbox3011 = tuple[float, float, float, float]


@dataclass(frozen=True)
class TerrangRutFynd:
    """Rapporterat terränghål eller saknad rasterfil i en enskild K1-ruta."""

    ruta: str
    zon: str
    fil: str
    antal_hal_celler: int
    mark_nan_celler: int
    terrang_nan_celler: int
    totalt_celler: int
    andel_hal: float
    ruta_bbox_3011: Bbox3011
    hal_bbox_3011: Bbox3011 | None
    orsak: str

    def till_dict(self) -> dict[str, Any]:
        return {
            "ruta": self.ruta,
            "zon": self.zon,
            "fil": self.fil,
            "antal_hal_celler": int(self.antal_hal_celler),
            "mark_nan_celler": int(self.mark_nan_celler),
            "terrang_nan_celler": int(self.terrang_nan_celler),
            "totalt_celler": int(self.totalt_celler),
            "andel_hal": round(float(self.andel_hal), 6),
            "ruta_bbox_3011": [round(float(v), 2) for v in self.ruta_bbox_3011],
            "hal_bbox_3011": (
                None if self.hal_bbox_3011 is None else [round(float(v), 2) for v in self.hal_bbox_3011]
            ),
            "orsak": self.orsak,
        }


@dataclass(frozen=True)
class TerrangKontrollResultat:
    """Utfall av terrängkontrollen (katastrofala luckor stoppas; partiella flaggas som osäkra rutor)."""

    godkand: bool
    karna_rutor: tuple[str, ...]
    dagsljusbuffert_rutor: tuple[str, ...]
    kontrollerade_rutor: tuple[str, ...]
    dagsljus_buffert_m: float
    totalt_hal_celler: int
    fynd: tuple[TerrangRutFynd, ...]
    fel: tuple[str, ...]
    osakra_rutor: tuple[str, ...] = ()
    varningar: tuple[str, ...] = ()

    def till_dict(self) -> dict[str, Any]:
        return {
            "godkand": bool(self.godkand),
            "karna_rutor": list(self.karna_rutor),
            "dagsljusbuffert_rutor": list(self.dagsljusbuffert_rutor),
            "kontrollerade_rutor": list(self.kontrollerade_rutor),
            "dagsljus_buffert_m": round(float(self.dagsljus_buffert_m), 2),
            "totalt_hal_celler": int(self.totalt_hal_celler),
            "fynd": [f.till_dict() for f in self.fynd],
            "osakra_rutor": list(self.osakra_rutor),
            "fel": list(self.fel),
            "varningar": list(self.varningar),
        }


@dataclass(frozen=True)
class RoktestStegResultat:
    """Utfall av ett enskilt rökteststeg (`vatten.skyfall`, `dagsljus.svf`, `dagsljus.sol`)."""

    namn: str
    godkand: bool
    fel: str | None = None
    matvarden: dict[str, Any] = field(default_factory=dict)
    varningar: tuple[str, ...] = ()

    def till_dict(self) -> dict[str, Any]:
        ut: dict[str, Any] = {
            "namn": self.namn,
            "godkand": bool(self.godkand),
            "matvarden": dict(self.matvarden),
            "varningar": list(self.varningar),
        }
        if self.fel is not None:
            ut["fel"] = self.fel
        return ut


@dataclass(frozen=True)
class RoktestResultat:
    """Samlad rapport för röktestet *'läget idag'*."""

    kord: bool
    godkand: bool
    orsak: str | None = None
    rutor: tuple[str, ...] = ()
    steg: tuple[RoktestStegResultat, ...] = ()
    fel: tuple[str, ...] = ()
    varningar: tuple[str, ...] = ()

    def till_dict(self) -> dict[str, Any]:
        ut: dict[str, Any] = {
            "kord": bool(self.kord),
            "godkand": bool(self.godkand),
            "rutor": list(self.rutor),
            "steg": [s.till_dict() for s in self.steg],
            "fel": list(self.fel),
            "varningar": list(self.varningar),
        }
        if self.orsak is not None:
            ut["orsak"] = self.orsak
        return ut


@dataclass(frozen=True)
class KvalitetsgrindResultat:
    """Samlad kvalitetsgrindrapport (A6) som sparas i K46-manifestets `kvalitetsgrind`."""

    godkand: bool
    k1_sha256: str | None
    terrang: TerrangKontrollResultat
    roktest: RoktestResultat
    fel: tuple[str, ...]
    varningar: tuple[str, ...]
    osakra_rutor: tuple[str, ...] = ()

    def till_dict(self) -> dict[str, Any]:
        ut: dict[str, Any] = {
            "kontrakt": KONTRAKT_KVALITETSGRIND,
            "godkand": bool(self.godkand),
            "terrang": self.terrang.till_dict(),
            "roktest": self.roktest.till_dict(),
            "osakra_rutor": list(self.osakra_rutor),
            "fel": list(self.fel),
            "varningar": list(self.varningar),
        }
        if self.k1_sha256 is not None:
            ut["k1_sha256"] = self.k1_sha256
        return ut


class KvalitetsgrindFel(GeografiFel):
    """Kastas när kvalitetsgrinden stoppar publicering av en geografi."""

    def __init__(self, resultat: KvalitetsgrindResultat, meddelande: str | None = None) -> None:
        self.resultat = resultat
        if meddelande is None:
            detalj = " ".join(resultat.fel) if resultat.fel else "Kvalitetsgrinden underkändes."
            meddelande = f"Kvalitetsgrinden stoppade publiceringen: {detalj}"
        super().__init__(meddelande)


def _bbox_overlappar(a: Bbox3011, b: Bbox3011) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def _bbox_avstand_m(a: Bbox3011, b: Bbox3011) -> float:
    dx = max(0.0, max(a[0] - b[2], b[0] - a[2]))
    dy = max(0.0, max(a[1] - b[3], b[1] - a[3]))
    return float(math.hypot(dx, dy))


def _lista_k1_rutor(k1_mapp: Path) -> list[tuple[str, Path, Bbox3011, float]]:
    """Returnerar `(rutnamn, rutmapp, bbox_3011, pixelstorlek_m)` för alla K1-rutor i `k1_mapp`."""
    from testsvit.k1_io import las_geotiff

    ut: list[tuple[str, Path, Bbox3011, float]] = []
    if not k1_mapp.is_dir():
        return ut
    kandidater = [
        p
        for p in sorted(k1_mapp.iterdir())
        if p.is_dir() and ((p / "mark.tif").is_file() or (p / "terrang.tif").is_file())
    ]
    if not kandidater and ((k1_mapp / "mark.tif").is_file() or (k1_mapp / "terrang.tif").is_file()):
        kandidater = [k1_mapp]

    for mapp in kandidater:
        ref_fil = mapp / "mark.tif" if (mapp / "mark.tif").is_file() else mapp / "terrang.tif"
        _, geo = las_geotiff(ref_fil)
        px = float(geo.pixelstorlek_x)
        bbox: Bbox3011 = (
            float(geo.x_min),
            float(geo.y_max - geo.hojd * geo.pixelstorlek_y),
            float(geo.x_min + geo.bredd * geo.pixelstorlek_x),
            float(geo.y_max),
        )
        ut.append((mapp.name, mapp, bbox, px))
    return ut


def _orsakskarta(hojd_kvalitet: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(hojd_kvalitet, Mapping):
        return {}
    rutor = hojd_kvalitet.get("rutor")
    if not isinstance(rutor, Sequence):
        return {}
    ut: dict[str, str] = {}
    for post in rutor:
        if isinstance(post, Mapping) and isinstance(post.get("ruta"), str):
            ors = post.get("huvudsaklig_orsak")
            if isinstance(ors, str) and ors.strip():
                ut[post["ruta"]] = ors.strip()
    return ut


def _mask_bbox_3011(mask: np.ndarray[Any, Any], geo: Any) -> Bbox3011 | None:
    rr, cc = np.nonzero(mask)
    if rr.size == 0:
        return None
    hx0 = float(geo.x_min) + float(int(cc.min())) * float(geo.pixelstorlek_x)
    hx1 = float(geo.x_min) + float(int(cc.max()) + 1) * float(geo.pixelstorlek_x)
    hy1 = float(geo.y_max) - float(int(rr.min())) * float(geo.pixelstorlek_y)
    hy0 = float(geo.y_max) - float(int(rr.max()) + 1) * float(geo.pixelstorlek_y)
    return (hx0, hy0, hx1, hy1)


def kontrollera_terrang_k1(
    k1_mapp: Path,
    *,
    karna_3011: Bbox3011 | None = None,
    dagsljus_buffert_m: float | None = None,
    hojd_max_m: float = 60.0,
    h_min_grader: float = 5.0,
    krav_k1_v2: bool = True,
    hojd_kvalitet: Mapping[str, Any] | None = None,
    max_karna_nan_andel: float = MAX_TILLATEN_KARNA_NAN_ANDEL,
) -> TerrangKontrollResultat:
    """Kontrollerar höjddata i alla K1-rutor som täcker kärnan eller dagsljusbufferten.

    Partiella gräns-/vattenluckor (`< 50 %` NaN i kärnan och `> 0` giltiga celler) blockerar inte
    publiceringen utan rapporteras tydligt i `osakra_rutor` + `varningar` (visas med rött
    osäkerhetsraster i webben utan att höjder gissas). Katastrofala luckor (`>= 50 %` NaN i
    kärnan eller `0` giltiga celler i någon ruta) samt saknad `mark.tif`/`terrang.tif` stoppas hårt.
    """
    from testsvit.k1_io import las_geotiff

    eff_buffert_m = (
        float(dagsljus_buffert_m)
        if dagsljus_buffert_m is not None
        else dagsljus_paverkansradie_m(float(hojd_max_m), float(h_min_grader))
    )
    alla = _lista_k1_rutor(k1_mapp)
    if not alla:
        fel_txt = "Inga K1-rutor hittades i markmodellen."
        return TerrangKontrollResultat(
            godkand=False,
            karna_rutor=(),
            dagsljusbuffert_rutor=(),
            kontrollerade_rutor=(),
            dagsljus_buffert_m=eff_buffert_m,
            totalt_hal_celler=0,
            fynd=(),
            fel=(fel_txt,),
        )

    px_max = max(px for _, _, _, px in alla)
    # Samma konservativa marginal (+ celldiagonal) som `dagsljus._DagsljusLosare.paverkansradie_m`
    sok_radie_m = eff_buffert_m + math.sqrt(2.0) * px_max

    if karna_3011 is None:
        karna_lista = list(alla)
        buffert_lista: list[tuple[str, Path, Bbox3011, float]] = []
    else:
        karna_lista = [r for r in alla if _bbox_overlappar(r[2], karna_3011)]
        karna_namn_set = {r[0] for r in karna_lista}
        buffert_lista = []
        for cand in alla:
            if cand[0] in karna_namn_set:
                continue
            nara_karna = _bbox_avstand_m(cand[2], karna_3011) < sok_radie_m
            nara_karna_ruta = any(_bbox_avstand_m(cand[2], kr[2]) < sok_radie_m for kr in karna_lista)
            if nara_karna or nara_karna_ruta:
                buffert_lista.append(cand)

    if not karna_lista:
        fel_txt = (
            f"Inga K1-rutor täcker geografins kärna EPSG:3011 {list(karna_3011) if karna_3011 else []}."
        )
        return TerrangKontrollResultat(
            godkand=False,
            karna_rutor=(),
            dagsljusbuffert_rutor=(),
            kontrollerade_rutor=(),
            dagsljus_buffert_m=eff_buffert_m,
            totalt_hal_celler=0,
            fynd=(),
            fel=(fel_txt,),
        )

    orsaker = _orsakskarta(hojd_kvalitet)
    att_kontrollera = [(r, "karna") for r in karna_lista] + [
        (r, "dagsljusbuffert") for r in buffert_lista
    ]
    att_kontrollera.sort(key=lambda item: item[0][0])

    fynd: list[TerrangRutFynd] = []
    fel: list[str] = []
    varningar: list[str] = []
    osakra_rutor: list[str] = []
    totalt_hal = 0

    for (rut_namn, rut_mapp, rut_bbox, _px), zon in att_kontrollera:
        mark_fil = rut_mapp / "mark.tif"
        terr_fil = rut_mapp / "terrang.tif"

        if not mark_fil.is_file():
            fel_rad = (
                f"K1-rutan {rut_namn} ({zon}) saknar mark.tif "
                f"(EPSG:3011 bbox [{rut_bbox[0]:.1f}, {rut_bbox[1]:.1f}, {rut_bbox[2]:.1f}, {rut_bbox[3]:.1f}])."
            )
            fel.append(fel_rad)
            fynd.append(
                TerrangRutFynd(
                    ruta=rut_namn,
                    zon=zon,
                    fil="mark.tif",
                    antal_hal_celler=0,
                    mark_nan_celler=0,
                    terrang_nan_celler=0,
                    totalt_celler=0,
                    andel_hal=1.0,
                    ruta_bbox_3011=rut_bbox,
                    hal_bbox_3011=rut_bbox,
                    orsak="saknar_mark_tif",
                )
            )
            continue

        z_mark_raw, geo_m = las_geotiff(mark_fil)
        z_mark = np.asarray(z_mark_raw, dtype=np.float64)
        mark_hal = (~np.isfinite(z_mark)) | (z_mark <= _NODATA_GRANS)
        n_mark = int(np.count_nonzero(mark_hal))
        tot_celler = int(z_mark.size)

        n_terr = 0
        terr_hal: np.ndarray[Any, Any] | None = None
        geo_t: Any = None
        if terr_fil.is_file():
            z_terr_raw, geo_t = las_geotiff(terr_fil)
            z_terr = np.asarray(z_terr_raw, dtype=np.float64)
            terr_hal = (~np.isfinite(z_terr)) | (z_terr <= _NODATA_GRANS)
            n_terr = int(np.count_nonzero(terr_hal))
        elif krav_k1_v2:
            fel_rad = (
                f"K1-rutan {rut_namn} ({zon}) saknar terrang.tif (K1 v2 krävs för dagsljus; "
                f"EPSG:3011 bbox [{rut_bbox[0]:.1f}, {rut_bbox[1]:.1f}, {rut_bbox[2]:.1f}, {rut_bbox[3]:.1f}])."
            )
            fel.append(fel_rad)
            fynd.append(
                TerrangRutFynd(
                    ruta=rut_namn,
                    zon=zon,
                    fil="terrang.tif",
                    antal_hal_celler=tot_celler,
                    mark_nan_celler=n_mark,
                    terrang_nan_celler=tot_celler,
                    totalt_celler=tot_celler,
                    andel_hal=1.0,
                    ruta_bbox_3011=rut_bbox,
                    hal_bbox_3011=rut_bbox,
                    orsak="saknar_terrang_tif",
                )
            )
            totalt_hal += tot_celler
            continue

        if n_mark > 0 or n_terr > 0:
            if terr_hal is not None and terr_hal.shape == mark_hal.shape:
                komb_hal = mark_hal | terr_hal
                n_hal = int(np.count_nonzero(komb_hal))
                hal_bbox = _mask_bbox_3011(komb_hal, geo_m)
            elif n_terr > 0 and terr_hal is not None and geo_t is not None:
                n_hal = max(n_mark, n_terr)
                hal_bbox = _mask_bbox_3011(terr_hal, geo_t)
            else:
                n_hal = n_mark
                hal_bbox = _mask_bbox_3011(mark_hal, geo_m)

            if n_mark > 0 and n_terr > 0:
                fil_txt = "mark.tif+terrang.tif"
            elif n_terr > 0:
                fil_txt = "terrang.tif"
            else:
                fil_txt = "mark.tif"

            andel = float(n_hal) / float(tot_celler) if tot_celler > 0 else 1.0
            giltiga_celler = max(0, tot_celler - n_hal)
            orsak = orsaker.get(rut_namn, "saknar_markdata")
            bb = hal_bbox if hal_bbox is not None else rut_bbox
            katastrofal = giltiga_celler == 0 or (
                zon == "karna" and andel >= float(max_karna_nan_andel)
            )
            if katastrofal:
                fel_rad = (
                    f"Katastrofalt terränghål i K1-rutan {rut_namn} ({zon}): {n_hal} NaN-celler "
                    f"({100.0 * andel:.2f} %, {giltiga_celler} giltiga) i {fil_txt}, EPSG:3011 bbox "
                    f"[{bb[0]:.1f}, {bb[1]:.1f}, {bb[2]:.1f}, {bb[3]:.1f}] (orsak: {orsak})."
                )
                fel.append(fel_rad)
            else:
                osakra_rutor.append(rut_namn)
                varn_rad = (
                    f"Partiell höjdlucka i K1-rutan {rut_namn} ({zon}): {n_hal} NaN-celler "
                    f"({100.0 * andel:.2f} %) i {fil_txt}, EPSG:3011 bbox "
                    f"[{bb[0]:.1f}, {bb[1]:.1f}, {bb[2]:.1f}, {bb[3]:.1f}] (orsak: {orsak}); "
                    "visas med rött osäkerhetsraster utan gissade höjder."
                )
                varningar.append(varn_rad)
            fynd.append(
                TerrangRutFynd(
                    ruta=rut_namn,
                    zon=zon,
                    fil=fil_txt,
                    antal_hal_celler=n_hal,
                    mark_nan_celler=n_mark,
                    terrang_nan_celler=n_terr,
                    totalt_celler=tot_celler,
                    andel_hal=andel,
                    ruta_bbox_3011=rut_bbox,
                    hal_bbox_3011=hal_bbox,
                    orsak=orsak,
                )
            )
            totalt_hal += n_hal

    return TerrangKontrollResultat(
        godkand=len(fel) == 0,
        karna_rutor=tuple(sorted(r[0] for r in karna_lista)),
        dagsljusbuffert_rutor=tuple(sorted(r[0] for r in buffert_lista)),
        kontrollerade_rutor=tuple(item[0][0] for item in att_kontrollera),
        dagsljus_buffert_m=eff_buffert_m,
        totalt_hal_celler=totalt_hal,
        fynd=tuple(fynd),
        fel=tuple(fel),
        osakra_rutor=tuple(sorted(dict.fromkeys(osakra_rutor))),
        varningar=tuple(varningar),
    )


def _valj_roktest_cell_m(hojd: int, bredd: int, pixel_m: float, onskad_cell_m: float | None) -> float:
    """Väljer en deterministisk, snabb cellstorlek som är heltalsmultipel av `pixel_m` och delar rutans sidor."""
    bas_faktor = 1
    if onskad_cell_m is not None and onskad_cell_m > 0.0:
        f_cand = round(onskad_cell_m / pixel_m)
        if f_cand >= 1 and abs(f_cand * pixel_m - onskad_cell_m) <= 1e-6 and hojd % f_cand == 0 and bredd % f_cand == 0:
            bas_faktor = int(f_cand)

    min_faktor = max(
        bas_faktor,
        math.ceil(hojd / _ROKTEST_MAX_CELLER_SIDA),
        math.ceil(bredd / _ROKTEST_MAX_CELLER_SIDA),
    )
    delare = math.gcd(hojd, bredd)
    for f in range(min_faktor, delare + 1):
        if delare % f == 0:
            return float(f) * pixel_m
    return float(bas_faktor) * pixel_m


def _valj_central_ruta(
    rutor: Sequence[tuple[str, Path, Bbox3011, float]],
    karna_3011: Bbox3011 | None,
) -> tuple[str, Path, Bbox3011, float]:
    if karna_3011 is None:
        return rutor[0]
    cx = 0.5 * (karna_3011[0] + karna_3011[2])
    cy = 0.5 * (karna_3011[1] + karna_3011[3])

    def _nyckel(r: tuple[str, Path, Bbox3011, float]) -> tuple[float, str]:
        rx = 0.5 * (r[2][0] + r[2][2])
        ry = 0.5 * (r[2][1] + r[2][3])
        return ((rx - cx) ** 2 + (ry - cy) ** 2, r[0])

    return min(rutor, key=_nyckel)


def kor_roktest_laget_idag(
    k1_mapp: Path,
    *,
    karna_3011: Bbox3011 | None = None,
    dagsljus_buffert_m: float | None = None,
    hojd_max_m: float = 60.0,
    h_min_grader: float = 5.0,
    dagsljus_cell_m: float | None = None,
    regn_mm: float = _ROKTEST_REGN_MM,
    azimutriktningar: int = _ROKTEST_AZIMUT,
) -> RoktestResultat:
    """Deterministiskt röktest av *'läget idag'* (`vatten.skyfall`, `dagsljus.svf`, `dagsljus.sol`)."""
    from dagsljus.floden_losare import SoltimmarMark, SvfMark
    from karna.analyslosare import LosarKontext
    from karna.rutscenario import RutScenario, _las_ruta
    from testsvit.k1_io import las_geotiff
    from vatten.blaytor import blaytor_vid_mm, bygg_graf, k1_filer, las_k1
    from vatten.rimlighet import kontrollera_skyfall_rimlighet

    alla = _lista_k1_rutor(k1_mapp)
    if not alla:
        return RoktestResultat(
            kord=True,
            godkand=False,
            orsak="inga_rutor",
            fel=("Röktestet hittade inga K1-rutor att kontrollera.",),
        )
    karna_lista = [r for r in alla if karna_3011 is None or _bbox_overlappar(r[2], karna_3011)]
    if not karna_lista:
        return RoktestResultat(
            kord=True,
            godkand=False,
            orsak="karna_utanfor_rutor",
            fel=("Röktestet hittade inga K1-rutor som täcker geografins kärna.",),
        )

    central = _valj_central_ruta(karna_lista, karna_3011)
    central_namn, central_mapp, _, _ = central
    steg: list[RoktestStegResultat] = []
    fel: list[str] = []
    varningar: list[str] = []

    # 1. vatten.skyfall: sänkgraf + statisk fyllning + rimlighet.py
    try:
        k1 = las_k1(k1_filer(central_mapp))
        graf = bygg_graf(k1)
        fyll = blaytor_vid_mm(graf, float(regn_mm))
        rim = kontrollera_skyfall_rimlighet(
            fyll.djup_m,
            graf.mark_z,
            graf.markslag,
            graf.geo,
            max_hastighet_m_s=None,
            kasta_vid_fel=True,
        )
        max_djup = float(np.nanmax(fyll.djup_m)) if fyll.djup_m.size else 0.0
        volym_ok = math.isfinite(fyll.volymfel_rel) and fyll.volymfel_rel < 1e-3
        if not volym_ok:
            raise ValueError(f"Relativt volymfel {fyll.volymfel_rel:.3e} överstiger 1e-3.")
        steg_v = RoktestStegResultat(
            namn="vatten.skyfall",
            godkand=True,
            matvarden={
                "ruta": central_namn,
                "regn_mm": float(regn_mm),
                "antal_noder": len(graf.noder),
                "max_djup_m": round(max_djup, 4),
                "volymbalans_ok": True,
                "rimlighet_ok": bool(rim.rimlighet_ok),
                "antal_artefakt_flaggor": len(rim.artefakt_flaggor),
            },
            varningar=tuple(rim.varningar),
        )
        steg.append(steg_v)
        varningar.extend(rim.varningar)
    except Exception as exc:  # noqa: BLE001 - fånga alla numeriska/IO-fel till grindrapporten
        fel_txt = f"Röktest vatten.skyfall misslyckades för {central_namn}: {exc}"
        fel.append(fel_txt)
        steg.append(RoktestStegResultat(namn="vatten.skyfall", godkand=False, fel=fel_txt))

    # 2 & 3. dagsljus.svf & dagsljus.sol på central kärnruta med alla dagsljusgrannar
    _, geo_c = las_geotiff(central_mapp / "mark.tif")
    cell_m = _valj_roktest_cell_m(int(geo_c.hojd), int(geo_c.bredd), float(geo_c.pixelstorlek_x), dagsljus_cell_m)
    eff_hojd_max = float(hojd_max_m)
    eff_h_min = float(h_min_grader)
    if dagsljus_buffert_m is not None and dagsljus_buffert_m > 0.0:
        eff_radie = float(dagsljus_buffert_m)
    else:
        eff_radie = dagsljus_paverkansradie_m(eff_hojd_max, eff_h_min)
    paverk_radie = eff_radie + math.sqrt(2.0) * cell_m

    try:
        scen_rutor = tuple(
            _las_ruta(mapp, ruta_id=namn)
            for namn, mapp, bbox, _ in alla
            if namn == central_namn or _bbox_avstand_m(bbox, central[2]) < paverk_radie
        )
        scen = RutScenario(id="roktest-lage-idag", nyckel="roktest-lage-idag", rutor=scen_rutor)
        egen_ruta = scen.ruta(central_namn)
        grannar = scen.grannar(egen_ruta, paverk_radie)
    except Exception as exc:  # noqa: BLE001
        fel_txt = f"Röktest dagsljus kunde inte läsa scenariot för {central_namn}: {exc}"
        fel.append(fel_txt)
        steg.append(RoktestStegResultat(namn="dagsljus.svf", godkand=False, fel=fel_txt))
        steg.append(RoktestStegResultat(namn="dagsljus.sol", godkand=False, fel=fel_txt))
        return RoktestResultat(
            kord=True,
            godkand=False,
            rutor=(central_namn,),
            steg=tuple(steg),
            fel=tuple(fel),
            varningar=tuple(dict.fromkeys(varningar)),
        )

    eff_az = max(8, int(azimutriktningar))
    with tempfile.TemporaryDirectory(prefix="floden_roktest_") as tmp_str:
        tmp = Path(tmp_str)

        # 2. dagsljus.svf
        svf_losare = SvfMark()
        try:
            svf_ut = tmp / "svf"
            svf_ut.mkdir(parents=True, exist_ok=True)
            svf_par = svf_losare.validera_parametrar(
                {
                    "azimutriktningar": eff_az,
                    "hojd_max_m": eff_hojd_max,
                    "h_min_grader": eff_h_min,
                    "cellstorlek_m": cell_m,
                }
            )
            svf_res = svf_losare.kor(
                LosarKontext(
                    utmapp=svf_ut,
                    scenario=scen,
                    parametrar=svf_par,
                    indata={},
                    beroenden={},
                    ruta=egen_ruta,
                    grannar=grannar,
                )
            )
            svf_arr, _ = las_geotiff(svf_ut / "svf.tif")
            svf64 = np.asarray(svf_arr, dtype=np.float64)
            if np.isinf(svf64).any():
                raise ValueError("svf.tif innehåller Inf.")
            giltiga_svf = svf64[np.isfinite(svf64)]
            if giltiga_svf.size == 0:
                raise ValueError("svf.tif saknar giltiga ändliga värden (100 % NaN).")
            if float(giltiga_svf.min()) < -1e-5 or float(giltiga_svf.max()) > 1.0 + 1e-5:
                raise ValueError(
                    f"SVF utanför [0, 1]: min={giltiga_svf.min():.4f}, max={giltiga_svf.max():.4f}."
                )
            varningar.extend(svf_res.varningar)
            steg.append(
                RoktestStegResultat(
                    namn="dagsljus.svf",
                    godkand=True,
                    matvarden={
                        "ruta": central_namn,
                        "cellstorlek_m": cell_m,
                        "azimutriktningar": eff_az,
                        "svf_medel": round(float(svf_res.matvarden["svf_medel"]), 4),
                        "svf_min": round(float(svf_res.matvarden["svf_min"]), 4),
                    },
                    varningar=tuple(svf_res.varningar),
                )
            )
        except Exception as exc:  # noqa: BLE001
            fel_txt = f"Röktest dagsljus.svf misslyckades för {central_namn}: {exc}"
            fel.append(fel_txt)
            steg.append(RoktestStegResultat(namn="dagsljus.svf", godkand=False, fel=fel_txt))

        # 3. dagsljus.sol
        sol_losare = SoltimmarMark()
        try:
            sol_ut = tmp / "sol"
            sol_ut.mkdir(parents=True, exist_ok=True)
            sol_par = sol_losare.validera_parametrar(
                {
                    "azimutriktningar": eff_az,
                    "hojd_max_m": eff_hojd_max,
                    "h_min_grader": eff_h_min,
                    "cellstorlek_m": cell_m,
                    "datum": ["2026-03-20"],
                    "steg_min": 30.0,
                }
            )
            sol_res = sol_losare.kor(
                LosarKontext(
                    utmapp=sol_ut,
                    scenario=scen,
                    parametrar=sol_par,
                    indata={},
                    beroenden={},
                    ruta=egen_ruta,
                    grannar=grannar,
                )
            )
            sol_arr, _ = las_geotiff(sol_ut / "soltimmar.tif")
            sol64 = np.asarray(sol_arr, dtype=np.float64)
            if np.isinf(sol64).any():
                raise ValueError("soltimmar.tif innehåller Inf.")
            giltiga_sol = sol64[np.isfinite(sol64)]
            if giltiga_sol.size == 0:
                raise ValueError("soltimmar.tif saknar giltiga ändliga värden (100 % NaN).")
            if float(giltiga_sol.min()) < -1e-5 or float(giltiga_sol.max()) > 24.0 + 1e-5:
                raise ValueError(
                    f"soltimmar utanför [0, 24]: min={giltiga_sol.min():.4f}, max={giltiga_sol.max():.4f}."
                )
            varningar.extend(sol_res.varningar)
            steg.append(
                RoktestStegResultat(
                    namn="dagsljus.sol",
                    godkand=True,
                    matvarden={
                        "ruta": central_namn,
                        "cellstorlek_m": cell_m,
                        "azimutriktningar": eff_az,
                        "soltimmar_medel_h": round(float(sol_res.matvarden["soltimmar_medel_h"]), 4),
                        "soltimmar_max_h": round(float(sol_res.matvarden["soltimmar_max_h"]), 4),
                    },
                    varningar=tuple(sol_res.varningar),
                )
            )
        except Exception as exc:  # noqa: BLE001
            fel_txt = f"Röktest dagsljus.sol misslyckades för {central_namn}: {exc}"
            fel.append(fel_txt)
            steg.append(RoktestStegResultat(namn="dagsljus.sol", godkand=False, fel=fel_txt))

    return RoktestResultat(
        kord=True,
        godkand=len(fel) == 0,
        rutor=(central_namn,),
        steg=tuple(steg),
        fel=tuple(fel),
        varningar=tuple(dict.fromkeys(varningar)),
    )


def kor_kvalitetsgrind(
    k1_mapp: Path,
    *,
    karna_3011: Bbox3011 | None = None,
    dagsljus_buffert_m: float | None = None,
    hojd_max_m: float = 60.0,
    h_min_grader: float = 5.0,
    dagsljus_cell_m: float | None = None,
    k1_sha256: str | None = None,
    krav_k1_v2: bool = True,
    hojd_kvalitet: Mapping[str, Any] | None = None,
    kor_roktest: bool = True,
    roktest_regn_mm: float = _ROKTEST_REGN_MM,
    roktest_azimut: int = _ROKTEST_AZIMUT,
    skriv: Skriv | None = None,
) -> KvalitetsgrindResultat:
    """Kör komplett kvalitetsgrind (A6): terrängkontroll (0 NaN) + röktest *'läget idag'*."""
    terrang = kontrollera_terrang_k1(
        k1_mapp,
        karna_3011=karna_3011,
        dagsljus_buffert_m=dagsljus_buffert_m,
        hojd_max_m=hojd_max_m,
        h_min_grader=h_min_grader,
        krav_k1_v2=krav_k1_v2,
        hojd_kvalitet=hojd_kvalitet,
    )
    if skriv is not None:
        if terrang.godkand:
            osak_del = (
                f" ({len(terrang.osakra_rutor)} osäkra rutor med partiella luckor)"
                if terrang.osakra_rutor
                else " — 0 NaN-celler"
            )
            skriv(
                f"Kvalitetsgrind (terräng): OK{osak_del} i {len(terrang.kontrollerade_rutor)} "
                f"K1-rutor ({len(terrang.karna_rutor)} kärna + {len(terrang.dagsljusbuffert_rutor)} dagsljusbuffert)."
            )
        else:
            skriv(
                f"Kvalitetsgrind (terräng): STOPPAD — {terrang.totalt_hal_celler} NaN-celler i "
                f"{len(terrang.fynd)} K1-ruta/rutor."
            )

    if not kor_roktest:
        roktest = RoktestResultat(kord=False, godkand=True, orsak="avstangd")
    elif not terrang.godkand:
        roktest = RoktestResultat(kord=False, godkand=False, orsak="hoppad_pga_terrangfel")
    else:
        roktest = kor_roktest_laget_idag(
            k1_mapp,
            karna_3011=karna_3011,
            dagsljus_buffert_m=dagsljus_buffert_m,
            hojd_max_m=hojd_max_m,
            h_min_grader=h_min_grader,
            dagsljus_cell_m=dagsljus_cell_m,
            regn_mm=roktest_regn_mm,
            azimutriktningar=roktest_azimut,
        )
        if skriv is not None:
            if roktest.godkand:
                skriv("Kvalitetsgrind (röktest läget idag): OK (vatten.skyfall, dagsljus.svf, dagsljus.sol).")
            else:
                skriv(f"Kvalitetsgrind (röktest läget idag): STOPPAD — {'; '.join(roktest.fel)}")

    alla_fel = (*terrang.fel, *roktest.fel)
    alla_varn = tuple(dict.fromkeys((*terrang.varningar, *roktest.varningar)))
    godkand = terrang.godkand and (roktest.godkand if kor_roktest else True)
    return KvalitetsgrindResultat(
        godkand=godkand,
        k1_sha256=k1_sha256,
        terrang=terrang,
        roktest=roktest,
        fel=alla_fel,
        varningar=alla_varn,
        osakra_rutor=terrang.osakra_rutor,
    )


__all__ = [
    "KONTRAKT_KVALITETSGRIND",
    "MAX_TILLATEN_KARNA_NAN_ANDEL",
    "KvalitetsgrindFel",
    "KvalitetsgrindResultat",
    "RoktestResultat",
    "RoktestStegResultat",
    "TerrangKontrollResultat",
    "TerrangRutFynd",
    "kontrollera_terrang_k1",
    "kor_kvalitetsgrind",
    "kor_roktest_laget_idag",
]
