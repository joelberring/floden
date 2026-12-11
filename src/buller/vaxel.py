# Copyright (C) Floden-projektet. Licens: GPL-3.0-or-later.
"""Automatisk risk- och felindikator (växel) mellan snabb 2.5D-skiss och Nord2000.

Växeln avgör vilka utvärderingspunkter som är kritiska eller osäkra i snabb skiss
(`buller.skiss`) och därför ska skickas vidare till punktvis Nord2000-beräkning
(`buller.nord2000.snabblage`).

Fyra bitmaskflaggor (`uint8`, samordnade med `buller.optimering`):
- `NARA_RIKTVARDE` (bit 0): ``L_max >= L_grans - 4 dB`` och ``L_min <= L_grans + 4 dB``
  för något riktvärde (standard ``(55.0, 60.0)`` dBA).
- `SKUGGZONSKANT` (bit 1): siktlinjen ligger inom ``±1,0 m`` från en skärm- eller takkant.
  **Skillnad mot `buller.optimering.detektera_akustiska_bifurkationer`:** denna flagga
  kontrollerar *geometrisk* skuggzonskant kring byggnader och skärmar vid rak strålgång,
  medan `optimering.py` kontrollerar *refraktiv* skuggzonsgräns ``d_skugga = sqrt(2 R h_s)
  + sqrt(2 R h_r)`` för krökta strålar i motvind/negativ gradient. Båda kompletterar
  varandra (se `jamfor_skuggzon_med_refraktiv_bifurkation`).
- `SLUTEN_GARD` (bit 2): skärmdämpning ``> 18 dB`` eller ``>= 3`` omslutande fasadriktningar.
- `LANG_MJUK_MARK` (bit 3): dominerande källa på avstånd ``R > 150 m`` över mjuk mark
  ``G > 0,5``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

import numpy as np
import shapely

from buller.optimering import AkustiskBifurkation, detektera_akustiska_bifurkationer
from buller.typer import BullerFel, Mottagare

if TYPE_CHECKING:
    from buller.scen.bullerscen import Bullerscen

NARA_RIKTVARDE: Final[int] = 1 << 0
SKUGGZONSKANT: Final[int] = 1 << 1
SLUTEN_GARD: Final[int] = 1 << 2
LANG_MJUK_MARK: Final[int] = 1 << 3
# Bit 4 reserverad för osäkra K1-data (markslagskod 0 utan gissad impedans).
OSAKER_MARKSLAG: Final[int] = 1 << 4

STANDARD_RIKTVARDEN_DB: Final[tuple[float, float]] = (55.0, 60.0)
STANDARD_MAX_PUNKTER: Final[int] = 500
STANDARD_NARA_MARGINAL_DB: Final[float] = 4.0
STANDARD_SKUGGZON_TOLERANS_M: Final[float] = 1.0
STANDARD_SLUTEN_GARD_DAMPNING_DB: Final[float] = 18.0
STANDARD_SLUTEN_GARD_RIKTNINGAR: Final[int] = 3
STANDARD_LANG_AVSTAND_M: Final[float] = 150.0
STANDARD_MJUK_MARK_G: Final[float] = 0.5

FALLBACK_FASAD_STEG_M: Final[float] = 5.0
FALLBACK_FASAD_AVSTAND_M: Final[float] = 2.0
FALLBACK_FASAD_HOJD_M: Final[float] = 4.0
FALLBACK_GARD_HOJD_M: Final[float] = 1.5
_GRANNTEST_AVSTAND_M: Final[float] = 0.05


@dataclass(frozen=True)
class KallBidrag:
    """Källfördelning för ett vägsegment i en mottagare."""

    vag_id: str
    andel_pct: float
    niva_dba: float


@dataclass(frozen=True)
class SkissFasadResultat:
    """Resultat och riskdiagnostik för en fasad- eller gårdspunkt i `buller.skiss`."""

    fasadpunkt_id: str
    byggnad_id: str
    vaning: int
    e_m: float
    n_m: float
    hojd_over_mark_m: float
    fasadnormal_deg: float | None
    ar_k11: bool
    laeq_dba: float
    ljudniva_min_dba: float
    ljudniva_max_dba: float
    flaggor: int
    topp_kallor: tuple[KallBidrag, ...]
    alla_kallor_andel_summa_pct: float = 100.0
    min_skuggzonsmarginal_m: float | None = None
    skarmdampning_db: float = 0.0
    antal_omslutande_riktningar: int = 0
    dominant_kalla_avstand_m: float | None = None
    dominant_kalla_g: float | None = None
    okant_markslag: bool = False


@dataclass(frozen=True)
class VaxelUrval:
    """Deterministiskt urval av kritiska punkter för Nord2000-omräkning."""

    valda: tuple[SkissFasadResultat, ...]
    valda_ids: tuple[str, ...]
    flaggor_per_punkt: dict[str, int]
    prioritet_tier: dict[str, int]
    antal_totalt: int
    antal_flaggade: int
    avklippt: bool
    antal_overblivna: int
    riktvarden_db: tuple[float, ...]
    max_punkter: int


@dataclass(frozen=True)
class Utvarderingspunkter:
    """Utvärderingspunkter med ursprungsinformation (`k11` eller `fallback`)."""

    mottagare: tuple[Mottagare, ...]
    punkt_id: dict[int, str]
    ar_k11: dict[int, bool]
    kalla_typ: Literal["k11", "fallback"]
    varningar: tuple[str, ...] = ()


def _validera_riktvarden(riktvarden_db: Sequence[float]) -> tuple[float, ...]:
    ut: list[float] = []
    for v in riktvarden_db:
        fv = float(v)
        if not math.isfinite(fv):
            raise BullerFel(f"Riktvärde måste vara ändligt, fick {v!r}.")
        ut.append(fv)
    return tuple(ut)


def berakna_riskflaggor(
    punkt: SkissFasadResultat,
    *,
    riktvarden_db: Sequence[float] = STANDARD_RIKTVARDEN_DB,
    nara_marginal_db: float = STANDARD_NARA_MARGINAL_DB,
    skuggzon_tolerans_m: float = STANDARD_SKUGGZON_TOLERANS_M,
    sluten_gard_dampning_db: float = STANDARD_SLUTEN_GARD_DAMPNING_DB,
    sluten_gard_riktningar: int = STANDARD_SLUTEN_GARD_RIKTNINGAR,
    lang_avstand_m: float = STANDARD_LANG_AVSTAND_M,
    mjuk_mark_g: float = STANDARD_MJUK_MARK_G,
) -> int:
    """Beräknar 4-bitars riskbitmask (`uint8`-intervall 0..15) för en skiss-punkt."""
    rikt = _validera_riktvarden(riktvarden_db)
    flaggor = 0

    lmin = float(punkt.ljudniva_min_dba)
    lmax = float(punkt.ljudniva_max_dba)
    if math.isfinite(lmin) and math.isfinite(lmax):
        for grans in rikt:
            if lmax >= grans - nara_marginal_db and lmin <= grans + nara_marginal_db:
                flaggor |= NARA_RIKTVARDE
                break

    if (
        punkt.min_skuggzonsmarginal_m is not None
        and math.isfinite(punkt.min_skuggzonsmarginal_m)
        and abs(float(punkt.min_skuggzonsmarginal_m)) <= skuggzon_tolerans_m
    ):
        flaggor |= SKUGGZONSKANT

    if (
        math.isfinite(punkt.skarmdampning_db)
        and float(punkt.skarmdampning_db) > sluten_gard_dampning_db
    ) or int(punkt.antal_omslutande_riktningar) >= sluten_gard_riktningar:
        flaggor |= SLUTEN_GARD

    if (
        punkt.dominant_kalla_avstand_m is not None
        and punkt.dominant_kalla_g is not None
        and math.isfinite(punkt.dominant_kalla_avstand_m)
        and math.isfinite(punkt.dominant_kalla_g)
        and float(punkt.dominant_kalla_avstand_m) > lang_avstand_m
        and float(punkt.dominant_kalla_g) > mjuk_mark_g
    ):
        flaggor |= LANG_MJUK_MARK

    return int(np.uint8(flaggor))


def _prioritet_nyckel(
    punkt: SkissFasadResultat,
    flaggor: int,
    riktvarden_db: tuple[float, ...],
) -> tuple[int, int, float, str]:
    """Deterministisk sorteringsnyckel: lägre tier först."""
    nara = bool(flaggor & NARA_RIKTVARDE)
    skarp = bool(flaggor & (SKUGGZONSKANT | SLUTEN_GARD))
    if nara and skarp:
        tier = 0
    elif nara:
        tier = 1
    else:
        tier = 2

    antal_riskbitar = int((flaggor & 0x0F).bit_count())
    if riktvarden_db and math.isfinite(punkt.laeq_dba):
        min_avst_db = min(abs(float(punkt.laeq_dba) - g) for g in riktvarden_db)
    elif riktvarden_db and math.isfinite(punkt.ljudniva_max_dba):
        min_avst_db = min(abs(float(punkt.ljudniva_max_dba) - g) for g in riktvarden_db)
    else:
        min_avst_db = float("inf")
    return (tier, -antal_riskbitar, min_avst_db, str(punkt.fasadpunkt_id))


def valj_kritiska_punkter(
    fasadresultat: Sequence[SkissFasadResultat],
    *,
    riktvarden_db: Sequence[float] = STANDARD_RIKTVARDEN_DB,
    max_punkter: int = STANDARD_MAX_PUNKTER,
) -> VaxelUrval:
    """Väljer upp till `max_punkter` kritiska punkter deterministiskt.

    Prioritetsordning:
    1. `NARA_RIKTVARDE & (SKUGGZONSKANT | SLUTEN_GARD)`
    2. `NARA_RIKTVARDE`
    3. Övriga flaggade punkter (`SKUGGZONSKANT | SLUTEN_GARD | LANG_MJUK_MARK`)

    Punkter utan någon riskflagga (`flaggor == 0`) väljs inte om.
    """
    if max_punkter < 0:
        raise BullerFel(f"max_punkter får inte vara negativt, fick {max_punkter}.")
    rikt = _validera_riktvarden(riktvarden_db)

    flaggor_map: dict[str, int] = {}
    tier_map: dict[str, int] = {}
    kandidater: list[tuple[tuple[int, int, float, str], SkissFasadResultat]] = []

    for pt in fasadresultat:
        risk_bits = berakna_riskflaggor(pt, riktvarden_db=rikt)
        komplett_flaggor = risk_bits | (OSAKER_MARKSLAG if pt.okant_markslag else 0)
        flaggor_map[pt.fasadpunkt_id] = int(np.uint8(komplett_flaggor))
        if risk_bits == 0:
            continue
        nyckel = _prioritet_nyckel(pt, risk_bits, rikt)
        tier_map[pt.fasadpunkt_id] = nyckel[0]
        kandidater.append((nyckel, pt))

    kandidater.sort(key=lambda item: item[0])
    antal_flaggade = len(kandidater)
    antal_valda = min(antal_flaggade, int(max_punkter))
    valda = tuple(item[1] for item in kandidater[:antal_valda])
    overblivna = max(0, antal_flaggade - antal_valda)

    return VaxelUrval(
        valda=valda,
        valda_ids=tuple(p.fasadpunkt_id for p in valda),
        flaggor_per_punkt=flaggor_map,
        prioritet_tier=tier_map,
        antal_totalt=len(fasadresultat),
        antal_flaggade=antal_flaggade,
        avklippt=overblivna > 0,
        antal_overblivna=overblivna,
        riktvarden_db=rikt,
        max_punkter=int(max_punkter),
    )


def generera_utvarderingspunkter(
    scen: Bullerscen,
    *,
    rutor: Sequence[Any] | None = None,
    k11_fasadpunkter: Any | None = None,
    fasad_steg_m: float = FALLBACK_FASAD_STEG_M,
    vaningshojd_m: float = 3.0,
    hojd_over_golv_m: float = 1.5,
    fasad_avstand_m: float = 0.5,
    max_vaningar: int | None = None,
    fallback_fasad_avstand_m: float = FALLBACK_FASAD_AVSTAND_M,
    fallback_fasad_hojd_m: float = FALLBACK_FASAD_HOJD_M,
    fallback_gard_hojd_m: float = FALLBACK_GARD_HOJD_M,
) -> Utvarderingspunkter:
    """Hämtar primära K11-fasadpunkter eller genererar fallback-punkter när K11 saknas.

    Primärt: befintliga K11-fasadpunkter (`karna.geometri.fasad.fasadpunkter`).
    Fallback när K11 saknas/är tomt:
    - Autogenererade fasadpunkter ``2,0 m`` utanför varje fasad var ``5,0 m`` på höjd ``4,0 m``.
    - Utvalda gårds- och markpunkter på höjd ``1,5 m``.
    """
    varningar: list[str] = []
    fp = k11_fasadpunkter
    if fp is None and rutor:
        try:
            from karna.geometri.fasad import fasadpunkter
            from karna.geometri.rasterfil import GeometriFel

            rut_mappar = [r.mapp if hasattr(r, "mapp") else r for r in rutor]
            fp = fasadpunkter(
                rut_mappar,
                steg_m=fasad_steg_m,
                vaningshojd_m=vaningshojd_m,
                hojd_over_golv_m=hojd_over_golv_m,
            )
        except (GeometriFel, OSError, ValueError) as exc:
            varningar.append(
                f"K11-fasadpunkter saknades eller kunde inte läsas ({exc}); använder fallback."
            )
            fp = None

    if fp is not None and len(fp) > 0:
        from buller.scen.k1v2 import mottagar_id

        e = (
            np.asarray(fp.e_m, dtype=np.float64)
            + np.asarray(fp.normal_e, dtype=np.float64) * fasad_avstand_m
        )
        n = (
            np.asarray(fp.n_m, dtype=np.float64)
            + np.asarray(fp.normal_n, dtype=np.float64) * fasad_avstand_m
        )
        inom = scen.inom_raster(e, n)
        i_bygg = np.zeros(e.shape, dtype=bool)
        if scen.byggnader and bool(inom.any()):
            i_bygg[inom] = scen.i_byggnad(e[inom], n[inom])

        mott: list[Mottagare] = []
        punkt_id: dict[int, str] = {}
        ar_k11: dict[int, bool] = {}
        sedda_id: set[int] = set()
        for k in np.flatnonzero(inom & ~i_bygg):
            van = int(fp.vaning[k])
            if max_vaningar is not None and van > max_vaningar:
                continue
            fid = str(fp.fasadpunkt_id[k])
            mid = mottagar_id(fid)
            while mid in sedda_id:
                mid += 1
            sedda_id.add(mid)
            punkt_id[mid] = fid
            ar_k11[mid] = True
            mott.append(
                Mottagare(
                    id=mid,
                    e_m=float(e[k]),
                    n_m=float(n[k]),
                    hojd_over_mark_m=float(fp.hojd_over_mark_m[k]),
                    byggnad_id=str(fp.byggnad_id[k]),
                    vaning=van,
                    fasadnormal_deg=float(fp.normal_azimut_grader[k]),
                )
            )
        if mott:
            return Utvarderingspunkter(
                mottagare=tuple(mott),
                punkt_id=punkt_id,
                ar_k11=ar_k11,
                kalla_typ="k11",
                varningar=tuple(varningar),
            )

    # Fallback: 2.0 m utanför fasad var 5.0 m på 4.0 m höjd + utvalda gårdspunkter på 1.5 m.
    mott_fb: list[Mottagare] = []
    pid_fb: dict[int, str] = {}
    k11_fb: dict[int, bool] = {}
    vaggar = scen.vaggar

    kand_e: list[float] = []
    kand_n: list[float] = []
    kand_h: list[float] = []
    kand_bid: list[str | None] = []
    kand_norm: list[float | None] = []
    kand_fid: list[str] = []

    if vaggar.antal > 0:
        for wi in range(vaggar.antal):
            langd = float(vaggar.langd_m[wi])
            if langd <= 0.0:
                continue
            ae, an = float(vaggar.a_e_m[wi]), float(vaggar.a_n_m[wi])
            be, bn = float(vaggar.b_e_m[wi]), float(vaggar.b_n_m[wi])
            ne, nn = float(vaggar.normal_e[wi]), float(vaggar.normal_n[wi])
            bid = scen.byggnader[int(vaggar.byggnad_index[wi])].id
            az = math.degrees(math.atan2(ne, nn)) % 360.0
            n_steg = max(1, math.ceil(langd / fasad_steg_m - 1e-9))
            for i in range(n_steg):
                t = (i + 0.5) / n_steg
                wx, wy = ae + (be - ae) * t, an + (bn - an) * t
                # Hoppa över gemensamma innerväggar mellan sammanbyggda hus.
                if scen.byggnader:
                    g_test = scen.i_byggnad(
                        np.array([wx + ne * _GRANNTEST_AVSTAND_M]),
                        np.array([wy + nn * _GRANNTEST_AVSTAND_M]),
                    )
                    if bool(g_test[0]):
                        continue
                px = wx + ne * fallback_fasad_avstand_m
                py = wy + nn * fallback_fasad_avstand_m
                kand_e.append(px)
                kand_n.append(py)
                kand_h.append(fallback_fasad_hojd_m)
                kand_bid.append(bid)
                kand_norm.append(az)
                kand_fid.append(f"fb_fasad:{bid}:{wi}:{i}")

    # Gårdspunkter (inre hål i sammanbyggda kvarter) + utvalda markpunkter på 1.5 m.
    if scen.byggnader:
        buff_union = shapely.unary_union([p.buffer(0.25) for p in scen.polygoner])
        for g_idx, poly in enumerate(shapely.get_parts(buff_union)):
            if poly.geom_type != "Polygon":
                continue
            for h_idx, hole in enumerate(poly.interiors):
                hp = shapely.Polygon(hole)
                if float(hp.area) < 4.0:
                    continue
                rp = hp.representative_point()
                kand_e.append(float(rp.x))
                kand_n.append(float(rp.y))
                kand_h.append(fallback_gard_hojd_m)
                kand_bid.append(None)
                kand_norm.append(None)
                kand_fid.append(f"fb_gard:{g_idx}:{h_idx}")

    # Grovt rutnät av markpunkter på 1.5 m (högst 5x5 = 25 utvalda punkter).
    span_e = scen.e_max_m - scen.e_min_m
    span_n = scen.n_max_m - scen.n_min_m
    n_grid = 5
    for ir in range(n_grid):
        for ic in range(n_grid):
            ge = scen.e_min_m + (ic + 0.5) / n_grid * span_e
            gn = scen.n_min_m + (ir + 0.5) / n_grid * span_n
            kand_e.append(ge)
            kand_n.append(gn)
            kand_h.append(fallback_gard_hojd_m)
            kand_bid.append(None)
            kand_norm.append(None)
            kand_fid.append(f"fb_mark:{ir}:{ic}")

    if kand_e:
        ke_arr = np.asarray(kand_e, dtype=np.float64)
        kn_arr = np.asarray(kand_n, dtype=np.float64)
        inom = scen.inom_raster(ke_arr, kn_arr)
        i_bygg = np.zeros(ke_arr.shape, dtype=bool)
        if scen.byggnader and bool(inom.any()):
            i_bygg[inom] = scen.i_byggnad(ke_arr[inom], kn_arr[inom])
        for idx in np.flatnonzero(inom & ~i_bygg):
            mid = len(mott_fb)
            fid = kand_fid[int(idx)]
            pid_fb[mid] = fid
            k11_fb[mid] = False
            mott_fb.append(
                Mottagare(
                    id=mid,
                    e_m=float(ke_arr[idx]),
                    n_m=float(kn_arr[idx]),
                    hojd_over_mark_m=float(kand_h[int(idx)]),
                    byggnad_id=kand_bid[int(idx)],
                    vaning=1 if kand_bid[int(idx)] is not None else None,
                    fasadnormal_deg=kand_norm[int(idx)],
                )
            )

    varningar.append(
        "K11-fasadpunkter saknades; utvärdering sker på fallback-punkter (2 m ut / 5 m steg / "
        "4 m höjd + gård/mark 1,5 m)."
    )
    return Utvarderingspunkter(
        mottagare=tuple(mott_fb),
        punkt_id=pid_fb,
        ar_k11=k11_fb,
        kalla_typ="fallback",
        varningar=tuple(varningar),
    )


def jamfor_skuggzon_med_refraktiv_bifurkation(
    punkter: Sequence[SkissFasadResultat],
    *,
    h_kalla_m: float = 0.3,
    dc_dz_intervall: tuple[float, float] = (-0.05, 0.05),
) -> list[tuple[SkissFasadResultat, bool, AkustiskBifurkation | None]]:
    """Kombinerar geometrisk `SKUGGZONSKANT` med refraktiv analys i `buller.optimering`.

    `SKUGGZONSKANT` testar om rak siktlinje ligger inom ±1,0 m från skärm-/takkant.
    `detektera_akustiska_bifurkationer` testar om dominerande källavstånd passerar
    den refraktiva skuggzonsgränsen inom `dc_dz_intervall`.
    """
    ut: list[tuple[SkissFasadResultat, bool, AkustiskBifurkation | None]] = []
    for pt in punkter:
        geom_kant = bool(berakna_riskflaggor(pt) & SKUGGZONSKANT)
        bif: AkustiskBifurkation | None = None
        if (
            pt.dominant_kalla_avstand_m is not None
            and math.isfinite(pt.dominant_kalla_avstand_m)
            and pt.dominant_kalla_avstand_m > 0.0
        ):
            res = detektera_akustiska_bifurkationer(
                np.array([float(pt.dominant_kalla_avstand_m)], dtype=np.float64),
                h_kalla_m=h_kalla_m,
                h_mottagare_m=max(0.0, float(pt.hojd_over_mark_m)),
                dc_dz_intervall=dc_dz_intervall,
            )
            bif = res[0]
        ut.append((pt, geom_kant, bif))
    return ut
