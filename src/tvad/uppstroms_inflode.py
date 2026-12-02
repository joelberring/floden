"""Uppströms randinflöde Q(t) för stora skyfallsstråk i 2D-lösaren (Etapp 1B).

Extraherar deterministiska inflödespunkter och tidsvarierande hydrografer `Q_k(t)` (m³/s)
längs 2D-rutans rand ur en yttre K1-avrinningsmosaik för stråk vars externa tillrinning
uppfyller `tillrinning >= STANDARD_MIN_YTA_M2` (500 m²).

Två deterministiska metoder stöds:
1. `"tid_area_manning"` (förval): Priority-Flood + D8-avrinning (`sankgraf.avrinningsnat`)
   kombinerat med ackumulerad Manning-gångtid (`sankgraf.flodesvagar`) och samma regn,
   initialförlust och avtappning som 2D-körningen.
2. `"grov_2d"`: grov yttre 2D-körning (`subgrid_faktor=4`) som direkt mäter inflödet över
   2D-fönstrets randsektioner med verklig uppströms magasinering/dämning.

Om det yttre tillrinningsområdet når kanten av den tillgängliga höjdmodellen sätts
`nar_yttre_kant = True` och varningen `UPPSTROMS_RAND_OPPEN_VARNING` läggs till – inga
påhittade eller extrapolerade flöden utanför mappad geografi.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

from sankgraf.avrinningsnat import STANDARD_MIN_YTA_M2, berakna_avrinningsfalt
from sankgraf.flodesvagar import (
    MIN_LUTNING,
    STANDARD_REFERENSDJUP_M,
    manning_hastighet_m_s,
)
from sankgraf.typer import MARKSLAG_BYGGNAD
from testsvit.k1_io import BrytlinjePost, GeoTransformInfo

RandSida = Literal["vast", "ost", "norr", "soder"]
InflodesMetod = Literal["tid_area_manning", "grov_2d", "manuell"]

UPPSTROMS_RAND_OPPEN_VARNING = (
    "Uppströms rand öppen utanför mappad geografi: det yttre tillrinningsområdet når "
    "kanten av tillgänglig höjdmodell; inga flöden utanför kartlagd geografi antas."
)


def integrera_styckvis_linjar(
    t0: float,
    t1: float,
    tider: Sequence[float] | NDArray[np.float64],
    varden: Sequence[float] | NDArray[np.float64],
) -> float:
    """Exakt trapetsintegration av styckvis linjär tidsserie på `[t0, t1]`."""
    if t1 <= t0:
        return 0.0
    n = len(tider)
    if n < 2:
        return 0.0
    totalt = 0.0
    for idx in range(n - 1):
        a = float(tider[idx])
        b = float(tider[idx + 1])
        if b <= a or b <= t0 or a >= t1:
            continue
        lo = t0 if t0 > a else a
        hi = t1 if t1 < b else b
        dt = hi - lo
        if dt <= 0.0:
            continue
        va = float(varden[idx])
        vb = float(varden[idx + 1])
        span = b - a
        v_lo = va + ((lo - a) / span) * (vb - va)
        v_hi = va + ((hi - a) / span) * (vb - va)
        totalt += 0.5 * (v_lo + v_hi) * dt
    return totalt


def _interpolera_styckvis_linjar(
    t_val: float,
    tider: Sequence[float],
    varden: Sequence[float],
) -> float:
    """Utvärderar en styckvis linjär serie vid `t_val`; returnerar 0,0 utanför serien."""
    if not tider or t_val < tider[0] or t_val > tider[-1]:
        return 0.0
    for idx in range(len(tider) - 1):
        a = tider[idx]
        b = tider[idx + 1]
        if t_val < a:
            return 0.0
        if t_val <= b:
            if b <= a:
                return varden[idx + 1]
            andel = (t_val - a) / (b - a)
            return varden[idx] + andel * (varden[idx + 1] - varden[idx])
    return varden[-1] if t_val == tider[-1] else 0.0


@dataclass(frozen=True)
class RandInflodesPunkt:
    """En inflödescell `(rad, kol)` i 2D-domänen med tidsvarierande hydrograf `Q(t)` (m³/s)."""

    rad: int
    kol: int
    tid_s: tuple[float, ...]
    q_m3_s: tuple[float, ...]
    yttre_tillrinning_m2: float = 0.0
    e_m: float | None = None
    n_m: float | None = None
    sida: RandSida | None = None

    def __post_init__(self) -> None:
        if isinstance(self.rad, bool) or isinstance(self.kol, bool):
            raise ValueError("rad och kol måste vara heltal.")
        if int(self.rad) < 0 or int(self.kol) < 0:
            raise ValueError(f"rad och kol måste vara >= 0, fick ({self.rad}, {self.kol}).")
        if len(self.tid_s) != len(self.q_m3_s) or len(self.tid_s) < 2:
            raise ValueError(
                "RandInflodesPunkt kräver minst två tidpunkter och lika långa tid_s/q_m3_s."
            )
        fore_t: float | None = None
        for idx, (t_raw, q_raw) in enumerate(zip(self.tid_s, self.q_m3_s, strict=True)):
            tv = float(t_raw)
            qv = float(q_raw)
            if not math.isfinite(tv) or not math.isfinite(qv):
                raise ValueError(f"Icke-ändligt värde i randinflöde vid index {idx}.")
            if qv < 0.0:
                raise ValueError(f"Negativt randinflöde ({qv} m³/s) vid index {idx}.")
            if fore_t is not None and tv < fore_t:
                raise ValueError(f"tid_s i randinflöde är inte sorterad: {tv} < {fore_t}.")
            fore_t = tv
        if not math.isfinite(self.yttre_tillrinning_m2) or self.yttre_tillrinning_m2 < 0.0:
            raise ValueError(
                "yttre_tillrinning_m2 måste vara ändligt och >= 0, "
                f"fick {self.yttre_tillrinning_m2}."
            )
        if self.sida is not None and self.sida not in ("vast", "ost", "norr", "soder"):
            raise ValueError(f"Ogiltig randsida: {self.sida!r}.")

    def volym_m3(self, t_start: float | None = None, t_slut: float | None = None) -> float:
        """Exakt integrerad inflödesvolym (m³) över `[t_start, t_slut]`."""
        t0 = self.tid_s[0] if t_start is None else float(t_start)
        t1 = self.tid_s[-1] if t_slut is None else float(t_slut)
        return integrera_styckvis_linjar(t0, t1, self.tid_s, self.q_m3_s)

    def till_dict(self) -> dict[str, Any]:
        ut: dict[str, Any] = {
            "rad": int(self.rad),
            "kol": int(self.kol),
            "tid_s": [float(t) for t in self.tid_s],
            "q_m3_s": [float(q) for q in self.q_m3_s],
            "yttre_tillrinning_m2": float(self.yttre_tillrinning_m2),
        }
        if self.e_m is not None:
            ut["e_m"] = float(self.e_m)
        if self.n_m is not None:
            ut["n_m"] = float(self.n_m)
        if self.sida is not None:
            ut["sida"] = self.sida
        return ut

    @classmethod
    def fran_dict(cls, data: Mapping[str, Any]) -> RandInflodesPunkt:
        sida_raw = data.get("sida")
        sida: RandSida | None = None
        if sida_raw is not None:
            if sida_raw not in ("vast", "ost", "norr", "soder"):
                raise ValueError(f"Ogiltig randsida i randinflöde: {sida_raw!r}.")
            sida = sida_raw
        return cls(
            rad=int(data["rad"]),
            kol=int(data["kol"]),
            tid_s=tuple(float(t) for t in data["tid_s"]),
            q_m3_s=tuple(float(q) for q in data["q_m3_s"]),
            yttre_tillrinning_m2=float(data.get("yttre_tillrinning_m2", 0.0)),
            e_m=float(data["e_m"]) if data.get("e_m") is not None else None,
            n_m=float(data["n_m"]) if data.get("n_m") is not None else None,
            sida=sida,
        )


@dataclass(frozen=True)
class RandInflode:
    """Komplett uppströms randinflödesspecifikation `Q_k(t)` för 2D-lösaren."""

    punkter: tuple[RandInflodesPunkt, ...]
    nar_yttre_kant: bool = False
    metod: InflodesMetod = "tid_area_manning"
    min_tillrinning_m2: float = STANDARD_MIN_YTA_M2
    varningar: tuple[str, ...] = ()

    @property
    def tom(self) -> bool:
        return len(self.punkter) == 0

    @property
    def total_yttre_tillrinning_m2(self) -> float:
        return float(sum(p.yttre_tillrinning_m2 for p in self.punkter))

    def total_volym_m3(
        self,
        t_start: float | None = None,
        t_slut: float | None = None,
    ) -> float:
        """Summan av alla inflödespunkters integrerade volym (m³)."""
        return float(sum(p.volym_m3(t_start, t_slut) for p in self.punkter))

    def sammanfattning(
        self,
        t_start: float | None = None,
        t_slut: float | None = None,
    ) -> dict[str, Any]:
        """Kompakt JSON-diagnostik för `run.json` och resultatordbok."""
        max_q = max((max(p.q_m3_s) for p in self.punkter), default=0.0)
        return {
            "metod": self.metod,
            "antal_punkter": len(self.punkter),
            "min_tillrinning_m2": float(self.min_tillrinning_m2),
            "total_yttre_tillrinning_m2": self.total_yttre_tillrinning_m2,
            "max_q_m3_s": float(max_q),
            "planerad_volym_m3": self.total_volym_m3(t_start, t_slut),
            "nar_yttre_kant": bool(self.nar_yttre_kant),
            "varningar": list(self.varningar),
        }

    def till_dict(self) -> dict[str, Any]:
        return {
            "metod": self.metod,
            "min_tillrinning_m2": float(self.min_tillrinning_m2),
            "nar_yttre_kant": bool(self.nar_yttre_kant),
            "varningar": list(self.varningar),
            "punkter": [p.till_dict() for p in self.punkter],
        }

    @classmethod
    def fran_dict(cls, data: Mapping[str, Any]) -> RandInflode:
        metod_raw = str(data.get("metod", "manuell"))
        if metod_raw not in ("tid_area_manning", "grov_2d", "manuell"):
            raise ValueError(f"Ogiltig inflödesmetod: {metod_raw!r}.")
        metod: InflodesMetod = metod_raw  # type: ignore[assignment]
        punkter_raw = data.get("punkter", ())
        if not isinstance(punkter_raw, Sequence):
            raise ValueError("uppstroms_inflode.punkter måste vara en lista.")
        return cls(
            punkter=tuple(RandInflodesPunkt.fran_dict(p) for p in punkter_raw),
            nar_yttre_kant=bool(data.get("nar_yttre_kant", False)),
            metod=metod,
            min_tillrinning_m2=float(data.get("min_tillrinning_m2", STANDARD_MIN_YTA_M2)),
            varningar=tuple(str(v) for v in data.get("varningar", ())),
        )


@dataclass(frozen=True)
class ForberettRandInflode:
    """Kompilerade vektorer för snabb, bitidentisk utvärdering i Python och Rust."""

    celler: NDArray[np.int64]
    """Platta cellindex `rg * bredd + cg` i lösarens rutnät, längd K."""
    rader: NDArray[np.int64]
    """Radindex `rg` i lösarens rutnät, längd K."""
    kolumner: NDArray[np.int64]
    """Kolumnindex `cg` i lösarens rutnät, längd K."""
    offset: NDArray[np.int64]
    """CSR-offset in i `tider` och `q_m3_s`, längd K + 1."""
    tider: NDArray[np.float64]
    """Sammanfogade tidpunkter (s) för alla K punkter, längd M."""
    q_m3_s: NDArray[np.float64]
    """Sammanfogade inflöden (m³/s) för alla K punkter, längd M."""
    brytpunkter: NDArray[np.float64]
    """Sorterade unika brytpunkter (s) över alla inflödespunkter."""
    stang_vast: NDArray[np.bool_]
    stang_ost: NDArray[np.bool_]
    stang_norr: NDArray[np.bool_]
    stang_soder: NDArray[np.bool_]

    @property
    def tom(self) -> bool:
        return self.celler.size == 0

    def integrera_steg(self, t0: float, t1: float) -> NDArray[np.float64]:
        """Integrerar inmatad volym (m³) per inflödespunkt över `[t0, t1]`."""
        k = int(self.celler.size)
        dv = np.zeros(k, dtype=np.float64)
        if k == 0 or t1 <= t0:
            return dv
        for idx in range(k):
            s = int(self.offset[idx])
            e = int(self.offset[idx + 1])
            dv[idx] = integrera_styckvis_linjar(t0, t1, self.tider[s:e], self.q_m3_s[s:e])
        return dv


def forbered_rand_inflode(
    rand_inflode: RandInflode | None,
    *,
    hojd_fin: int,
    bredd_fin: int,
    aktiv_losare: NDArray[np.bool_],
    subgrid_faktor: int = 1,
) -> ForberettRandInflode | None:
    """Validerar och kompilerar `RandInflode` till lösarens rutnät (fint eller subgrid)."""
    if rand_inflode is None or rand_inflode.tom:
        return None
    hojd, bredd = aktiv_losare.shape
    f = int(subgrid_faktor)
    celler: list[int] = []
    rader: list[int] = []
    kolumner: list[int] = []
    offsets: list[int] = [0]
    tider_all: list[float] = []
    q_all: list[float] = []
    bryt_set: set[float] = set()
    stang_vast = np.zeros(hojd, dtype=np.bool_)
    stang_ost = np.zeros(hojd, dtype=np.bool_)
    stang_norr = np.zeros(bredd, dtype=np.bool_)
    stang_soder = np.zeros(bredd, dtype=np.bool_)

    for p in rand_inflode.punkter:
        if not (0 <= p.rad < hojd_fin and 0 <= p.kol < bredd_fin):
            raise ValueError(
                f"Randinflödespunkt ({p.rad}, {p.kol}) ligger utanför rutnätet "
                f"({hojd_fin}x{bredd_fin})."
            )
        rg = p.rad // f
        cg = p.kol // f
        if not bool(aktiv_losare[rg, cg]):
            raise ValueError(
                f"Randinflödespunkt ({p.rad}, {p.kol}) träffar en inaktiv cell "
                f"(byggnad eller NaN) vid ({rg}, {cg})."
            )
        celler.append(rg * bredd + cg)
        rader.append(rg)
        kolumner.append(cg)
        tider_all.extend(float(t) for t in p.tid_s)
        q_all.extend(float(q) for q in p.q_m3_s)
        offsets.append(len(tider_all))
        bryt_set.update(float(t) for t in p.tid_s)

        # Stäng utflödesranden på inflödessidan så att inmatat vatten inte läcker direkt bakåt.
        if p.sida == "vast" or (p.sida is None and cg == 0 and bredd > 1):
            stang_vast[rg] = True
        if p.sida == "ost" or (p.sida is None and cg == bredd - 1 and bredd > 1):
            stang_ost[rg] = True
        if p.sida == "norr" or (p.sida is None and rg == 0 and hojd > 1):
            stang_norr[cg] = True
        if p.sida == "soder" or (p.sida is None and rg == hojd - 1 and hojd > 1):
            stang_soder[cg] = True

    return ForberettRandInflode(
        celler=np.asarray(celler, dtype=np.int64),
        rader=np.asarray(rader, dtype=np.int64),
        kolumner=np.asarray(kolumner, dtype=np.int64),
        offset=np.asarray(offsets, dtype=np.int64),
        tider=np.asarray(tider_all, dtype=np.float64),
        q_m3_s=np.asarray(q_all, dtype=np.float64),
        brytpunkter=np.asarray(sorted(bryt_set), dtype=np.float64),
        stang_vast=stang_vast,
        stang_ost=stang_ost,
        stang_norr=stang_norr,
        stang_soder=stang_soder,
    )


def _hitta_malfonster(
    yttre_geo: GeoTransformInfo,
    mal_geo: GeoTransformInfo,
) -> tuple[int, int, int, int]:
    """Hittar `(r0, r1, c0, c1)` för 2D-målfönstret i den yttre K1-mosaiken."""
    if yttre_geo.epsg != mal_geo.epsg:
        raise ValueError(
            f"CRS-konflikt mellan yttre mosaik (EPSG:{yttre_geo.epsg}) och "
            f"2D-fönster (EPSG:{mal_geo.epsg})."
        )
    dx = float(yttre_geo.pixelstorlek_x)
    dy = float(yttre_geo.pixelstorlek_y)
    if (
        abs(dx - float(mal_geo.pixelstorlek_x)) > 1e-6
        or abs(dy - float(mal_geo.pixelstorlek_y)) > 1e-6
    ):
        raise ValueError(
            f"Pixelstorleken skiljer sig mellan yttre mosaik ({dx}x{dy} m) och "
            f"2D-fönster ({mal_geo.pixelstorlek_x}x{mal_geo.pixelstorlek_y} m)."
        )
    c0_f = (float(mal_geo.x_min) - float(yttre_geo.x_min)) / dx
    r0_f = (float(yttre_geo.y_max) - float(mal_geo.y_max)) / dy
    c0 = round(c0_f)
    r0 = round(r0_f)
    if abs(c0_f - c0) > 1e-3 or abs(r0_f - r0) > 1e-3:
        raise ValueError(
            f"2D-fönstret är inte rutnätsjusterat med yttre mosaik (offset rad={r0_f:.4f}, "
            f"kol={c0_f:.4f})."
        )
    r1 = r0 + int(mal_geo.hojd)
    c1 = c0 + int(mal_geo.bredd)
    if r0 < 0 or c0 < 0 or r1 > int(yttre_geo.hojd) or c1 > int(yttre_geo.bredd):
        raise ValueError(
            f"2D-fönstret [{r0}:{r1}, {c0}:{c1}] ryms inte i yttre mosaik "
            f"({yttre_geo.hojd}x{yttre_geo.bredd})."
        )
    return int(r0), int(r1), int(c0), int(c1)


def _bestam_ingangssida(
    r_u: int,
    c_u: int,
    r0: int,
    r1: int,
    c0: int,
    c1: int,
) -> RandSida:
    """Vilken ytterkant av 2D-fönstret cellen `(r_u, c_u)` korsar in över."""
    if c_u < c0:
        return "vast"
    if c_u >= c1:
        return "ost"
    if r_u < r0:
        return "norr"
    return "soder"


def _effektiv_avrinning_serie(
    t_grid: NDArray[np.float64],
    regn_tider: Sequence[float],
    regn_intens_m_s: Sequence[float],
    *,
    avtappning_m_s: float,
    initial_m: float,
) -> NDArray[np.float64]:
    """Beräknar effektiv avrinningsintensitet `r_eff(t)` (m/s) på `t_grid` efter förluster."""
    # Hitta tidpunkten när ackumulerat regn når initialförlusten (exakt per delintervall).
    kum = 0.0
    t_init: float | None = None if initial_m > 0.0 else float(regn_tider[0])
    if initial_m > 0.0:
        for idx in range(len(regn_tider) - 1):
            a = float(regn_tider[idx])
            b = float(regn_tider[idx + 1])
            if b <= a:
                continue
            ia = float(regn_intens_m_s[idx])
            ib = float(regn_intens_m_s[idx + 1])
            dp = 0.5 * (ia + ib) * (b - a)
            if kum + dp >= initial_m - 1e-15:
                kvar = max(0.0, initial_m - kum)
                if dp <= 0.0:
                    t_init = a
                else:
                    # Lös 0.5 * (ia + i(a+s)) * s = kvar där i(a+s) = ia + (ib - ia) * s / (b - a)
                    span = b - a
                    slope = (ib - ia) / span
                    if abs(slope) < 1e-18:
                        s = kvar / ia if ia > 0.0 else 0.0
                    else:
                        disc = max(0.0, ia * ia + 2.0 * slope * kvar)
                        s = (-ia + math.sqrt(disc)) / slope
                    t_init = a + min(max(s, 0.0), span)
                break
            kum += dp

    ut = np.zeros(t_grid.size, dtype=np.float64)
    if t_init is None:
        return ut
    for idx, t_val in enumerate(t_grid.tolist()):
        if t_val < t_init - 1e-12:
            continue
        i_val = _interpolera_styckvis_linjar(t_val, regn_tider, regn_intens_m_s)
        netto = i_val - avtappning_m_s
        if netto > 0.0:
            ut[idx] = netto
    return ut


def extrahera_uppstroms_inflode(
    yttre_mark_z: NDArray[np.float32],
    yttre_markslag: NDArray[np.uint8],
    yttre_geo: GeoTransformInfo,
    mal_geo: GeoTransformInfo,
    regn_tid_s: Sequence[float],
    regn_intensitet_mm_h: Sequence[float],
    *,
    slut_tid_s: float | None = None,
    min_tillrinning_m2: float = STANDARD_MIN_YTA_M2,
    metod: Literal["tid_area_manning", "grov_2d"] = "tid_area_manning",
    avtappning_mm_h: float = 0.0,
    initialforlust_mm: float | Mapping[int, float] | None = None,
    manning_tabell: Mapping[int, float] | None = None,
    takvatten_extra_area_m2: NDArray[np.float64] | None = None,
    brytlinjer: Sequence[BrytlinjePost] = (),
    dt_hydrograf_s: float = 10.0,
    grov_subgrid_faktor: int = 4,
    referensdjup_m: float = STANDARD_REFERENSDJUP_M,
    forberakningar_tillrinning_nar_kanten: bool | None = None,
    recipient_mask: NDArray[np.bool_] | None = None,
) -> RandInflode:
    """Extraherar uppströms randinflöden `Q_k(t)` längs 2D-fönstrets rand ur en yttre K1-mosaik.

    Endast inflödessektioner där extern tillrinning uppfyller `>= min_tillrinning_m2`
    (standard `500 m²`) tas med. Om den yttre tillrinningen når kanten av den tillgängliga
    mosaiken flaggas `nar_yttre_kant = True` med uttrycklig varning (inga gissade flöden).
    """
    from tvad.lokal_troghet import bygg_manning_raster, kor_2d_lokal_troghet, validera_regnserie

    if yttre_mark_z.ndim != 2 or yttre_markslag.ndim != 2:
        raise ValueError("yttre_mark_z och yttre_markslag måste vara 2D-matriser.")
    if yttre_mark_z.shape != yttre_markslag.shape:
        raise ValueError("yttre_mark_z och yttre_markslag måste ha samma form.")
    if yttre_mark_z.shape != (yttre_geo.hojd, yttre_geo.bredd):
        raise ValueError(
            f"yttre_geo ({yttre_geo.hojd}x{yttre_geo.bredd}) matchar inte "
            f"yttre_mark_z {yttre_mark_z.shape}."
        )
    if not math.isfinite(min_tillrinning_m2) or min_tillrinning_m2 < 0.0:
        raise ValueError(f"min_tillrinning_m2 måste vara >= 0, fick {min_tillrinning_m2}.")
    if not math.isfinite(dt_hydrograf_s) or dt_hydrograf_s <= 0.0:
        raise ValueError(f"dt_hydrograf_s måste vara > 0, fick {dt_hydrograf_s}.")
    if not math.isfinite(avtappning_mm_h) or avtappning_mm_h < 0.0:
        raise ValueError(f"avtappning_mm_h måste vara >= 0, fick {avtappning_mm_h}.")
    if metod not in ("tid_area_manning", "grov_2d"):
        raise ValueError(f"metod måste vara 'tid_area_manning' eller 'grov_2d', fick {metod!r}.")

    r0, r1, c0, c1 = _hitta_malfonster(yttre_geo, mal_geo)
    tider_regn, intens_m_s, t_start, t_slut = validera_regnserie(
        regn_tid_s, regn_intensitet_mm_h, slut_tid_s
    )

    h_y, b_y = yttre_mark_z.shape
    dx = float(yttre_geo.pixelstorlek_x)
    dy = float(yttre_geo.pixelstorlek_y)
    cell_area_m2 = dx * dy
    z64 = np.asarray(yttre_mark_z, dtype=np.float64)
    aktiv = np.asarray((yttre_markslag != MARKSLAG_BYGGNAD) & np.isfinite(z64), dtype=np.bool_)

    if takvatten_extra_area_m2 is not None and takvatten_extra_area_m2.shape != (h_y, b_y):
        raise ValueError(
            f"takvatten_extra_area_m2 har form {takvatten_extra_area_m2.shape}, "
            f"förväntade {(h_y, b_y)}."
        )

    if recipient_mask is not None:
        flow_to, ordning, _ = berakna_avrinningsfalt(
            z64,
            aktiv,
            takvatten_extra_area_m2,
            pixel_m=dx,
            x_min=yttre_geo.x_min,
            y_max=yttre_geo.y_max,
            brytlinjer=brytlinjer,
            recipient_mask=recipient_mask,
        )
    else:
        flow_to, ordning, _ = berakna_avrinningsfalt(
            z64,
            aktiv,
            takvatten_extra_area_m2,
            pixel_m=dx,
            x_min=yttre_geo.x_min,
            y_max=yttre_geo.y_max,
            brytlinjer=brytlinjer,
        )

    i_mal_2d = np.zeros((h_y, b_y), dtype=np.bool_)
    i_mal_2d[r0:r1, c0:c1] = True
    i_mal = i_mal_2d.ravel()

    manning_2d = bygg_manning_raster(yttre_markslag, manning_tabell)
    manning_flat = manning_2d.ravel()
    z_flat = z64.ravel()
    egen_yta = np.where(aktiv, cell_area_m2, 0.0)
    if takvatten_extra_area_m2 is not None:
        egen_yta = egen_yta + np.where(aktiv, takvatten_extra_area_m2, 0.0)
    egen_flat = egen_yta.ravel()

    n_tot = h_y * b_y
    mal_ingang = np.full(n_tot, -1, dtype=np.int64)
    ingang_sida: dict[int, RandSida] = {}
    gangtid = np.zeros(n_tot, dtype=np.float64)

    # `ordning` är nedströms först: v = flow_to[u] besöks alltid före u.
    flow_list = flow_to.tolist()
    for u in ordning.tolist():
        if i_mal[u]:
            continue
        v = flow_list[u]
        if v < 0:
            continue
        r_u, c_u = divmod(u, b_y)
        r_v, c_v = divmod(v, b_y)
        ds = math.hypot((r_v - r_u) * dy, (c_v - c_u) * dx)
        lut = (
            max((float(z_flat[u]) - float(z_flat[v])) / ds, MIN_LUTNING)
            if ds > 0.0
            else MIN_LUTNING
        )
        v_hast = manning_hastighet_m_s(lut, float(manning_flat[u]), referensdjup_m)
        dt_steg = ds / v_hast if v_hast > 0.0 else 0.0

        if i_mal[v]:
            mal_ingang[u] = v
            gangtid[u] = dt_steg
            ingang_sida[u] = _bestam_ingangssida(r_u, c_u, r0, r1, c0, c1)
        elif mal_ingang[v] >= 0:
            mal_ingang[u] = mal_ingang[v]
            gangtid[u] = dt_steg + float(gangtid[v])
            ingang_sida[u] = ingang_sida[v]

    # Gruppera externa celler per ingångscell i 2D-fönstret
    yttre_celler = np.flatnonzero(mal_ingang >= 0)
    celler_per_ingang: dict[int, list[int]] = {}
    sida_per_ingang: dict[int, RandSida] = {}
    nar_kant_lokalt = False

    for u_np in yttre_celler.tolist():
        r_u, c_u = divmod(u_np, b_y)
        if r_u <= 1 or r_u >= h_y - 2 or c_u <= 1 or c_u >= b_y - 2:
            nar_kant_lokalt = True
        v_ing = int(mal_ingang[u_np])
        celler_per_ingang.setdefault(v_ing, []).append(u_np)
        sida_per_ingang.setdefault(v_ing, ingang_sida[u_np])

    # Kontrollera också om 2D-fönstret själv tangerar yttre mosaikens kant i en inåtlutande rand
    nar_yttre_kant = bool(nar_kant_lokalt or forberakningar_tillrinning_nar_kanten)
    varningar: list[str] = []
    if nar_yttre_kant:
        varningar.append(UPPSTROMS_RAND_OPPEN_VARNING)

    # Filtrera ingångsceller med extern tillrinning >= min_tillrinning_m2
    godkanda: list[tuple[int, float, list[int], RandSida]] = []
    for v_ing, u_lista in sorted(celler_per_ingang.items()):
        area_m2 = float(np.sum(egen_flat[u_lista]))
        if area_m2 >= min_tillrinning_m2:
            godkanda.append((v_ing, area_m2, u_lista, sida_per_ingang[v_ing]))

    if not godkanda:
        return RandInflode(
            punkter=(),
            nar_yttre_kant=nar_yttre_kant,
            metod=metod,
            min_tillrinning_m2=min_tillrinning_m2,
            varningar=tuple(varningar),
        )

    # Gemensam tidsaxel för hydrograferna
    span_t = t_slut - t_start
    if span_t <= 0.0:
        t_grid = np.array([t_start, t_start + dt_hydrograf_s], dtype=np.float64)
    else:
        n_steg = max(1, int(math.ceil(span_t / dt_hydrograf_s)))
        t_grid = np.linspace(t_start, t_slut, n_steg + 1, dtype=np.float64)
    dt_steg_grid = float(t_grid[1] - t_grid[0]) if t_grid.size >= 2 else dt_hydrograf_s

    punkter: list[RandInflodesPunkt] = []

    if metod == "tid_area_manning":
        slag_flat = yttre_markslag.ravel()
        avt_m_s = float(avtappning_mm_h) / 1000.0 / 3600.0

        # Bygg effektiv avrinningsserie per förekommande markslag
        def _init_mm_for(kod: int) -> float:
            if initialforlust_mm is None:
                return 0.0
            if isinstance(initialforlust_mm, Mapping):
                return float(initialforlust_mm.get(kod, initialforlust_mm.get(0, 0.0)))
            return float(initialforlust_mm)

        eff_cache: dict[int, NDArray[np.float64]] = {}
        for v_ing, area_m2, u_lista, sida in godkanda:
            # Tid–area-histogram grupperat per (markslag, gångtids-bin)
            hist: dict[tuple[int, int], float] = {}
            for u_idx in u_lista:
                kod = int(slag_flat[u_idx])
                if kod not in eff_cache:
                    eff_cache[kod] = _effektiv_avrinning_serie(
                        t_grid,
                        tider_regn,
                        intens_m_s,
                        avtappning_m_s=avt_m_s,
                        initial_m=max(0.0, _init_mm_for(kod)) / 1000.0,
                    )
                bin_idx = (
                    int(round(float(gangtid[u_idx]) / dt_steg_grid))
                    if dt_steg_grid > 0.0
                    else 0
                )
                nyckel = (kod, max(0, bin_idx))
                hist[nyckel] = hist.get(nyckel, 0.0) + float(egen_flat[u_idx])

            q_serie = np.zeros(t_grid.size, dtype=np.float64)
            for (kod, bin_idx), bin_area in hist.items():
                if bin_idx >= t_grid.size:
                    continue
                r_eff = eff_cache[kod]
                if bin_idx == 0:
                    q_serie += bin_area * r_eff
                else:
                    q_serie[bin_idx:] += bin_area * r_eff[:-bin_idx]

            r_glob, c_glob = divmod(v_ing, b_y)
            rad_mal = r_glob - r0
            kol_mal = c_glob - c0
            e_m = float(mal_geo.x_min) + (kol_mal + 0.5) * dx
            n_m = float(mal_geo.y_max) - (rad_mal + 0.5) * dy
            punkter.append(
                RandInflodesPunkt(
                    rad=rad_mal,
                    kol=kol_mal,
                    tid_s=tuple(float(t) for t in t_grid.tolist()),
                    q_m3_s=tuple(max(0.0, float(q)) for q in q_serie.tolist()),
                    yttre_tillrinning_m2=area_m2,
                    e_m=e_m,
                    n_m=n_m,
                    sida=sida,
                )
            )
    else:
        # Metod "grov_2d": kör yttre 2D med subgrid_faktor och mät exakt inåtriktat randflöde
        # över 2D-fönstrets randkanter per tidsfack.
        from tvad.kalltermer import Avtappning, Infiltration2D, Kalltermer

        f_grov = max(1, int(grov_subgrid_faktor))
        # Begränsa subgrid_faktor om fönstret ligger mitt i en grov cell
        if (r0 % f_grov) != 0 or (c0 % f_grov) != 0 or (r1 % f_grov) != 0 or (c1 % f_grov) != 0:
            f_grov = 1

        avt_obj = (
            Avtappning(np.full((h_y, b_y), float(avtappning_mm_h), dtype=np.float64))
            if avtappning_mm_h > 0.0
            else None
        )
        inf_obj = None
        if initialforlust_mm is not None:
            init_raster = np.zeros((h_y, b_y), dtype=np.float64)
            if isinstance(initialforlust_mm, Mapping):
                standard_init = float(initialforlust_mm.get(0, 0.0))
                init_raster[aktiv] = max(0.0, standard_init)
                for kod, mm_val in initialforlust_mm.items():
                    init_raster[aktiv & (yttre_markslag == int(kod))] = max(0.0, float(mm_val))
            else:
                init_raster[aktiv] = max(0.0, float(initialforlust_mm))
            if bool(np.any(init_raster > 0.0)):
                noll_r = np.zeros((h_y, b_y), dtype=np.float64)
                inf_obj = Infiltration2D(
                    ksat_mm_h=noll_r,
                    psi_m=noll_r,
                    delta_theta=noll_r,
                    initial_mm=init_raster,
                )
        kt = Kalltermer(avtappning=avt_obj, infiltration=inf_obj) if (avt_obj or inf_obj) else None

        n_bins = max(1, t_grid.size - 1)
        # Förbered mätning över de grova kanter som motsvarar varje godkänd ingångscell
        rg0, rg1 = r0 // f_grov, r1 // f_grov
        cg0, cg1 = c0 // f_grov, c1 // f_grov
        dx_g = dx * float(f_grov)
        dy_g = dy * float(f_grov)

        # Gruppera godkända fina ingångsceller per (sida, grov_kant_index)
        kant_grupper: dict[tuple[RandSida, int], list[tuple[int, float]]] = {}
        for v_ing, area_m2, _, sida in godkanda:
            r_glob, c_glob = divmod(v_ing, b_y)
            g_idx = r_glob // f_grov if sida in ("vast", "ost") else c_glob // f_grov
            kant_grupper.setdefault((sida, g_idx), []).append((v_ing, area_m2))

        vol_per_kant: dict[tuple[RandSida, int], NDArray[np.float64]] = {
            nyckel: np.zeros(n_bins, dtype=np.float64) for nyckel in kant_grupper
        }

        def _observera(
            t_steg_start: float,
            dt_s: float,
            qx_g: NDArray[np.float64],
            qy_g: NDArray[np.float64],
        ) -> None:
            t_mid = t_steg_start + 0.5 * dt_s
            b_idx = int(min(max(0, math.floor((t_mid - t_start) / dt_steg_grid)), n_bins - 1))
            for (sida, g_idx), buf in vol_per_kant.items():
                q_in = 0.0
                if sida == "vast" and cg0 > 0 and 0 <= g_idx < qx_g.shape[0]:
                    q_in = max(0.0, float(qx_g[g_idx, cg0 - 1])) * dy_g
                elif (
                    sida == "ost"
                    and cg1 - 1 < qx_g.shape[1]
                    and 0 <= g_idx < qx_g.shape[0]
                ):
                    q_in = max(0.0, -float(qx_g[g_idx, cg1 - 1])) * dy_g
                elif sida == "norr" and rg0 > 0 and 0 <= g_idx < qy_g.shape[1]:
                    q_in = max(0.0, float(qy_g[rg0 - 1, g_idx])) * dx_g
                elif sida == "soder" and rg1 - 1 < qy_g.shape[0] and 0 <= g_idx < qy_g.shape[1]:
                    q_in = max(0.0, -float(qy_g[rg1 - 1, g_idx])) * dx_g
                if q_in > 0.0:
                    buf[b_idx] += q_in * dt_s

        if recipient_mask is not None:
            kor_2d_lokal_troghet(
                yttre_mark_z,
                yttre_markslag,
                yttre_geo,
                regn_tid_s,
                regn_intensitet_mm_h,
                slut_tid_s=t_slut,
                subgrid_faktor=f_grov,
                oppna_rander=True,
                manning_tabell=manning_tabell,
                kalltermer=kt,
                brytlinjer=brytlinjer,
                recipient_mask=recipient_mask,
                anvand_rust=False,
                steg_observator=_observera,
            )
        else:
            kor_2d_lokal_troghet(
                yttre_mark_z,
                yttre_markslag,
                yttre_geo,
                regn_tid_s,
                regn_intensitet_mm_h,
                slut_tid_s=t_slut,
                subgrid_faktor=f_grov,
                oppna_rander=True,
                manning_tabell=manning_tabell,
                kalltermer=kt,
                brytlinjer=brytlinjer,
                anvand_rust=False,
                steg_observator=_observera,
            )

        # Fördela varje grov kants uppmätta inflöde proportionellt efter tillrinningsyta
        for (sida, g_idx), medlemmar in sorted(kant_grupper.items()):
            tot_a = sum(a for _, a in medlemmar)
            q_bin = vol_per_kant[(sida, g_idx)] / dt_steg_grid
            # Nodvärden på t_grid som bevarar trapetsintegralen över [t_start, t_slut]
            q_nod = np.zeros(t_grid.size, dtype=np.float64)
            q_nod[0] = q_bin[0]
            q_nod[-1] = q_bin[-1]
            if t_grid.size > 2:
                q_nod[1:-1] = 0.5 * (q_bin[:-1] + q_bin[1:])
            for v_ing, area_m2 in medlemmar:
                vikt = area_m2 / tot_a if tot_a > 0.0 else 1.0 / len(medlemmar)
                r_glob, c_glob = divmod(v_ing, b_y)
                rad_mal = r_glob - r0
                kol_mal = c_glob - c0
                e_m = float(mal_geo.x_min) + (kol_mal + 0.5) * dx
                n_m = float(mal_geo.y_max) - (rad_mal + 0.5) * dy
                punkter.append(
                    RandInflodesPunkt(
                        rad=rad_mal,
                        kol=kol_mal,
                        tid_s=tuple(float(t) for t in t_grid.tolist()),
                        q_m3_s=tuple(max(0.0, float(vikt * q)) for q in q_nod.tolist()),
                        yttre_tillrinning_m2=area_m2,
                        e_m=e_m,
                        n_m=n_m,
                        sida=sida,
                    )
                )

    punkter.sort(key=lambda p: (p.rad, p.kol))
    return RandInflode(
        punkter=tuple(punkter),
        nar_yttre_kant=nar_yttre_kant,
        metod=metod,
        min_tillrinning_m2=min_tillrinning_m2,
        varningar=tuple(varningar),
    )
