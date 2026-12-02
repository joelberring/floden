"""Deterministiska rimlighetsvakter och artefaktflaggor för skyfallsberäkningar.

Kontrollerar resultat från både statisk fyllning, dynamik och 2D-lösaren:
1. Hårt fysikaliskt hastighetstak (`MAX_FYSIKALISK_HASTIGHET_M_S = 15,0 m/s`) samt
   kontroll mot `NaN`/`Inf`/negativa värden på aktiva markceller. Överträdelse ger
   `RimlighetsFel` (eller `rimlighet_ok = False` i diagnostikläge) med exakt maxvärde
   och koordinat `(E, N)` i SWEREF 99 18 00 – aldrig en dold fotnot.
2. Deterministisk schakt- och djupartefaktflagga för markceller med
   `mark_z < -1,0 m` (RH 2000) eller `djup > 2,0 m` utanför vattenytor
   (`markslag != 8`), t.ex. byggschakt som Västlänken (`-7,06 m`). Flaggorna sparas
   i `run.json`-diagnostiken (`artefakt_flaggor`) så webb och rapport kan skilja
   artefakten från kvarterets översvämning.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage

from sankgraf.typer import MARKSLAG_BYGGNAD
from testsvit.k1_io import GeoTransformInfo

MAX_FYSIKALISK_HASTIGHET_M_S: float = 15.0
"""Hårt fysikaliskt tak för strömningshastighet i urban skyfallsberäkning (m/s)."""

ARTEFAKT_MIN_MARK_Z_RH2000_M: float = -1.0
"""Marknivå under havsnivå (m RH 2000) utanför vattenytor som flaggas som möjligt schakt."""

ARTEFAKT_MAX_DJUP_UTANFOR_VATTEN_M: float = 2.0
"""Vattendjup (m) utanför vattenytor som flaggas som extremt djup/artefakt."""

MARKSLAG_VATTEN: int = 8
_NEG_TOL = -1e-6
_MAX_ARTEFAKT_KOMPONENTER = 20


class RimlighetsFel(ValueError):
    """Kastas när en skyfallsberäkning bryter mot fysikaliska rimlighetsvakter."""

    def __init__(self, meddelande: str, *, rapport: RimlighetsRapport | None = None) -> None:
        super().__init__(meddelande)
        self.rapport = rapport


@dataclass(frozen=True)
class ArtefaktFlagga:
    """En sammanhängande schakt- eller djupartefakt utanför kända vattenytor."""

    slag: str
    max_djup_m: float
    min_mark_z_m: float
    yta_m2: float
    e_m: float
    n_m: float
    antal_celler: int
    beskrivning: str

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar flaggan till JSON-kompatibelt format för `run.json`."""
        return {
            "slag": self.slag,
            "max_djup_m": float(self.max_djup_m),
            "min_mark_z_m": float(self.min_mark_z_m),
            "yta_m2": float(self.yta_m2),
            "e_m": float(self.e_m),
            "n_m": float(self.n_m),
            "antal_celler": int(self.antal_celler),
            "beskrivning": self.beskrivning,
        }


@dataclass(frozen=True)
class RimlighetsRapport:
    """Resultat från deterministisk rimlighets- och artefaktkontroll."""

    rimlighet_ok: bool
    max_hastighet_m_s: float | None
    max_hastighet_grans_m_s: float
    max_hastighet_e_m: float | None
    max_hastighet_n_m: float | None
    icke_andliga_celler: int
    felmeddelande: str | None
    artefakt_flaggor: tuple[ArtefaktFlagga, ...]
    varningar: tuple[str, ...]

    def till_matvarden(self) -> dict[str, Any]:
        """Additiva mätvärden för `run.json` och körningens resultatordbok."""
        ut: dict[str, Any] = {
            "rimlighet_ok": bool(self.rimlighet_ok),
            "rimlighet_max_hastighet_grans_m_s": float(self.max_hastighet_grans_m_s),
            "artefakt_flaggor": [f.till_dict() for f in self.artefakt_flaggor],
        }
        if self.felmeddelande is not None:
            ut["rimlighet_fel"] = self.felmeddelande
        return ut


def _cell_en(rad: int, kol: int, geo: GeoTransformInfo) -> tuple[float, float]:
    """Cellcentrum `(E, N)` i SWEREF 99 18 00 (EPSG:3011)."""
    e_m = float(geo.x_min) + (float(kol) + 0.5) * float(geo.pixelstorlek_x)
    n_m = float(geo.y_max) - (float(rad) + 0.5) * float(geo.pixelstorlek_y)
    return e_m, n_m


def _extrahera_artefakt_komponenter(
    mask: NDArray[np.bool_],
    *,
    slag: str,
    djup: NDArray[np.float64],
    mark_z: NDArray[np.float64],
    geo: GeoTransformInfo,
    min_mark_z_grans_m: float,
    max_djup_grans_m: float,
) -> list[ArtefaktFlagga]:
    """Grupperar 8-grannkomponenter i `mask` till deterministiska `ArtefaktFlagga`-poster."""
    if not bool(np.any(mask)):
        return []
    struktur = np.ones((3, 3), dtype=np.int8)
    etiketter, antal = ndimage.label(mask, structure=struktur)
    cell_area_m2 = float(geo.pixelstorlek_x) * float(geo.pixelstorlek_y)
    flaggor: list[ArtefaktFlagga] = []

    for komp_id in range(1, int(antal) + 1):
        rader, kolumner = np.nonzero(etiketter == komp_id)
        if rader.size == 0:
            continue
        z_sub = mark_z[rader, kolumner]
        d_raw = djup[rader, kolumner]
        d_sub = np.where(np.isfinite(d_raw), d_raw, 0.0)
        min_z = float(np.min(z_sub))
        max_d = float(np.max(d_sub))
        yta_m2 = float(rader.size) * cell_area_m2

        # Välj representativ punkt deterministiskt: djupaste våta cellen, annars lägsta markcellen.
        if max_d > 0.0:
            kand = np.flatnonzero(d_sub >= max_d - 1e-12)
            vald_lokal = int(kand[int(np.argmin(z_sub[kand]))])
        else:
            vald_lokal = int(np.argmin(z_sub))
        rad_v = int(rader[vald_lokal])
        kol_v = int(kolumner[vald_lokal])
        e_m, n_m = _cell_en(rad_v, kol_v, geo)

        if slag == "schakt_under_havsniva":
            beskr = (
                f"Möjligt schakt/artefakt under {min_mark_z_grans_m:.1f} m RH 2000 "
                f"(utanför vattenyta): lägsta marknivå {min_z:.2f} m, största djup "
                f"{max_d:.2f} m på {yta_m2:.1f} m² vid E={e_m:.1f}, N={n_m:.1f}."
            )
        else:
            beskr = (
                f"Extremt vattendjup över {max_djup_grans_m:.1f} m utanför vattenyta: "
                f"största djup {max_d:.2f} m (min marknivå {min_z:.2f} m RH 2000) "
                f"på {yta_m2:.1f} m² vid E={e_m:.1f}, N={n_m:.1f}."
            )

        flaggor.append(
            ArtefaktFlagga(
                slag=slag,
                max_djup_m=max_d,
                min_mark_z_m=min_z,
                yta_m2=yta_m2,
                e_m=e_m,
                n_m=n_m,
                antal_celler=int(rader.size),
                beskrivning=beskr,
            )
        )

    flaggor.sort(key=lambda f: (-f.max_djup_m, f.min_mark_z_m, f.e_m, f.n_m))
    return flaggor[:_MAX_ARTEFAKT_KOMPONENTER]


def kontrollera_skyfall_rimlighet(
    djup_m: NDArray[np.floating[Any]],
    mark_z: NDArray[np.floating[Any]],
    markslag: NDArray[np.uint8],
    geo: GeoTransformInfo,
    *,
    max_hastighet_m_s: NDArray[np.floating[Any]] | None = None,
    max_fysikalisk_hastighet_m_s: float = MAX_FYSIKALISK_HASTIGHET_M_S,
    min_mark_z_rh2000_m: float = ARTEFAKT_MIN_MARK_Z_RH2000_M,
    max_djup_utanfor_vatten_m: float = ARTEFAKT_MAX_DJUP_UTANFOR_VATTEN_M,
    kasta_vid_fel: bool = True,
    recipient_mask: NDArray[np.bool_] | None = None,
) -> RimlighetsRapport:
    """Utför deterministisk rimlighets- och artefaktkontroll av ett skyfallsresultat.

    Args:
        djup_m: Beräknat max- eller slutdjup (m), samma form som `mark_z`.
        mark_z: Markhöjd (m RH 2000).
        markslag: K1-markslag (`8` = vattenyta, `9` = byggnad).
        geo: Geotransform i EPSG:3011 (SWEREF 99 18 00).
        max_hastighet_m_s: Valfri 2D-maxhastighet (m/s). Kontrolleras mot
            `max_fysikalisk_hastighet_m_s` och mot `NaN`/`Inf`.
        max_fysikalisk_hastighet_m_s: Hårt hastighetstak i m/s (standard 15,0).
        min_mark_z_rh2000_m: Marknivå under vilken landceller flaggas som schakt/artefakt.
        max_djup_utanfor_vatten_m: Djup över vilket landceller flaggas som extremt djup.
        kasta_vid_fel: Om True kastas `RimlighetsFel` när `rimlighet_ok` är False.

    Returns:
        `RimlighetsRapport` med status, diagnostik, artefaktflaggor och varningstexter.
    """
    if not math.isfinite(max_fysikalisk_hastighet_m_s) or max_fysikalisk_hastighet_m_s <= 0.0:
        raise ValueError(
            "max_fysikalisk_hastighet_m_s måste vara ändligt och > 0, "
            f"fick {max_fysikalisk_hastighet_m_s}."
        )
    if not math.isfinite(min_mark_z_rh2000_m):
        raise ValueError(f"min_mark_z_rh2000_m måste vara ändligt, fick {min_mark_z_rh2000_m}.")
    if not math.isfinite(max_djup_utanfor_vatten_m) or max_djup_utanfor_vatten_m <= 0.0:
        raise ValueError(
            "max_djup_utanfor_vatten_m måste vara ändligt och > 0, "
            f"fick {max_djup_utanfor_vatten_m}."
        )

    djup = np.asarray(djup_m, dtype=np.float64)
    z = np.asarray(mark_z, dtype=np.float64)
    slag = np.asarray(markslag, dtype=np.uint8)
    forv_form = (int(geo.hojd), int(geo.bredd))
    if djup.shape != forv_form or z.shape != forv_form or slag.shape != forv_form:
        raise ValueError(
            f"Rasterformer matchar inte geo {forv_form}: "
            f"djup={djup.shape}, mark_z={z.shape}, markslag={slag.shape}."
        )

    hast: NDArray[np.float64] | None = None
    if max_hastighet_m_s is not None:
        hast = np.asarray(max_hastighet_m_s, dtype=np.float64)
        if hast.shape != forv_form:
            raise ValueError(
                f"max_hastighet_m_s har form {hast.shape}, förväntade {forv_form}."
            )

    aktiv = (slag != MARKSLAG_BYGGNAD) & np.isfinite(z)

    fel_lista: list[str] = []
    icke_andliga = 0
    max_hast_val: float | None = None
    max_hast_e: float | None = None
    max_hast_n: float | None = None

    # 1. Icke-ändliga eller negativa djup på aktiva celler
    ej_andlig_d = aktiv & (~np.isfinite(djup))
    n_ej_d = int(np.count_nonzero(ej_andlig_d))
    if n_ej_d > 0:
        icke_andliga += n_ej_d
        r0, c0 = (int(x[0]) for x in np.nonzero(ej_andlig_d))
        e0, n0 = _cell_en(r0, c0, geo)
        fel_lista.append(
            f"Icke-ändligt vattendjup (NaN/Inf) i {n_ej_d} aktiva celler "
            f"(första vid E={e0:.1f}, N={n0:.1f}, SWEREF 99 18 00)."
        )

    neg_d = aktiv & np.isfinite(djup) & (djup < _NEG_TOL)
    n_neg_d = int(np.count_nonzero(neg_d))
    if n_neg_d > 0:
        r0, c0 = (int(x[0]) for x in np.nonzero(neg_d))
        e0, n0 = _cell_en(r0, c0, geo)
        min_d = float(np.min(djup[neg_d]))
        fel_lista.append(
            f"Negativt vattendjup ({min_d:.4f} m) i {n_neg_d} aktiva celler "
            f"(första vid E={e0:.1f}, N={n0:.1f}, SWEREF 99 18 00)."
        )

    # 2. Hastighetskontroll: NaN/Inf, negativt värde samt fysikaliskt tak
    if hast is not None:
        ej_andlig_v = aktiv & (~np.isfinite(hast))
        n_ej_v = int(np.count_nonzero(ej_andlig_v))
        if n_ej_v > 0:
            icke_andliga += n_ej_v
            r0, c0 = (int(x[0]) for x in np.nonzero(ej_andlig_v))
            e0, n0 = _cell_en(r0, c0, geo)
            fel_lista.append(
                f"Icke-ändlig strömningshastighet (NaN/Inf) i {n_ej_v} aktiva celler "
                f"(första vid E={e0:.1f}, N={n0:.1f}, SWEREF 99 18 00)."
            )

        andlig_v_mask = aktiv & np.isfinite(hast)
        if bool(np.any(andlig_v_mask)):
            neg_v = andlig_v_mask & (hast < _NEG_TOL)
            n_neg_v = int(np.count_nonzero(neg_v))
            if n_neg_v > 0:
                r0, c0 = (int(x[0]) for x in np.nonzero(neg_v))
                e0, n0 = _cell_en(r0, c0, geo)
                min_v = float(np.min(hast[neg_v]))
                fel_lista.append(
                    f"Negativ strömningshastighet ({min_v:.4f} m/s) i {n_neg_v} aktiva celler "
                    f"(första vid E={e0:.1f}, N={n0:.1f}, SWEREF 99 18 00)."
                )

            masked_v = np.where(andlig_v_mask, hast, -np.inf)
            max_idx = int(np.argmax(masked_v))
            rad_max, kol_max = divmod(max_idx, int(geo.bredd))
            max_hast_val = float(masked_v[rad_max, kol_max])
            max_hast_e, max_hast_n = _cell_en(rad_max, kol_max, geo)
            if max_hast_val > float(max_fysikalisk_hastighet_m_s):
                fel_lista.append(
                    f"Ofysikalisk strömningshastighet {max_hast_val:.2f} m/s överskrider "
                    f"fysikaliskt tak {max_fysikalisk_hastighet_m_s:.1f} m/s vid "
                    f"E={max_hast_e:.1f}, N={max_hast_n:.1f} (SWEREF 99 18 00, "
                    f"rad={rad_max}, kol={kol_max})."
                )
        else:
            max_hast_val = 0.0

    # 3. Schakt- och djupartefaktflaggor utanför vattenytor och öppna recipienter
    if recipient_mask is not None:
        rec_arr = np.asarray(recipient_mask, dtype=bool)
        if rec_arr.shape != forv_form:
            raise ValueError(
                f"recipient_mask har form {rec_arr.shape}, förväntade {forv_form}."
            )
        land = aktiv & (slag != MARKSLAG_VATTEN) & (~rec_arr)
    else:
        land = aktiv & (slag != MARKSLAG_VATTEN)
    schakt_mask = land & (z < float(min_mark_z_rh2000_m))
    djupt_mask = (
        land
        & (~schakt_mask)
        & np.isfinite(djup)
        & (djup > float(max_djup_utanfor_vatten_m))
    )

    flaggor: list[ArtefaktFlagga] = []
    flaggor.extend(
        _extrahera_artefakt_komponenter(
            schakt_mask,
            slag="schakt_under_havsniva",
            djup=djup,
            mark_z=z,
            geo=geo,
            min_mark_z_grans_m=min_mark_z_rh2000_m,
            max_djup_grans_m=max_djup_utanfor_vatten_m,
        )
    )
    flaggor.extend(
        _extrahera_artefakt_komponenter(
            djupt_mask,
            slag="extremt_djup_utanfor_vatten",
            djup=djup,
            mark_z=z,
            geo=geo,
            min_mark_z_grans_m=min_mark_z_rh2000_m,
            max_djup_grans_m=max_djup_utanfor_vatten_m,
        )
    )
    flaggor.sort(key=lambda f: (-f.max_djup_m, f.min_mark_z_m, f.e_m, f.n_m))

    rimlighet_ok = len(fel_lista) == 0
    felmeddelande = " ".join(fel_lista) if fel_lista else None
    varningar = tuple(f.beskrivning for f in flaggor)

    rapport = RimlighetsRapport(
        rimlighet_ok=rimlighet_ok,
        max_hastighet_m_s=max_hast_val,
        max_hastighet_grans_m_s=float(max_fysikalisk_hastighet_m_s),
        max_hastighet_e_m=max_hast_e,
        max_hastighet_n_m=max_hast_n,
        icke_andliga_celler=icke_andliga,
        felmeddelande=felmeddelande,
        artefakt_flaggor=tuple(flaggor),
        varningar=varningar,
    )
    if not rimlighet_ok and kasta_vid_fel:
        assert felmeddelande is not None
        raise RimlighetsFel(felmeddelande, rapport=rapport)
    return rapport
