"""Motoroberoende datatyper, protokoll och validering för surrogatmodulen."""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Protocol, runtime_checkable

import numpy as np
from numpy.typing import NDArray

MARKSLAG_BYGGNAD: int = 9

MotorKvalitet = Literal["statisk", "2d"]
MottagarKategori = Literal["kanslig", "granne", "ovrigt"]
ParameterRoll = Literal[
    "hojdyta_delta_m",
    "magasin_djup_m",
    "vall_hojd_m",
    "hardgjord_andel",
    "klimatfaktor",
    "regn_varaktighet_min",
]
BeskedStatus = Literal["under", "over", "osakert"]

BESKED_ETIKETTER: dict[BeskedStatus, str] = {
    "under": "Under gränsvärdet",
    "over": "Över gränsvärdet",
    "osakert": "Osäkert: simulera i 2D",
}

_MOTOR_KVALITETER: frozenset[str] = frozenset({"statisk", "2d"})
_MOTTAGAR_KATEGORIER: frozenset[str] = frozenset({"kanslig", "granne", "ovrigt"})
_PARAMETER_ROLLER: frozenset[str] = frozenset(
    {
        "hojdyta_delta_m",
        "magasin_djup_m",
        "vall_hojd_m",
        "hardgjord_andel",
        "klimatfaktor",
        "regn_varaktighet_min",
    }
)


class SurrogatFel(ValueError):
    """Fel vid ogiltiga indata, kontrakt eller körning i surrogatmodulen."""


def _validera_text(varde: Any, namn: str) -> str:
    if not isinstance(varde, str) or not varde.strip():
        raise SurrogatFel(f"{namn} måste vara en icke-tom sträng.")
    return varde.strip()


def _validera_ut_mapp(ut_mapp: Any, namn: str = "ut_mapp") -> Path:
    if not isinstance(ut_mapp, str | Path):
        raise SurrogatFel(
            f"{namn} måste vara str eller Path, fick {type(ut_mapp).__name__}."
        )
    raw_str = ut_mapp if isinstance(ut_mapp, str) else str(ut_mapp)
    if "\x00" in raw_str:
        raise SurrogatFel(f"{namn} får inte innehålla NUL-tecken (\\x00).")
    stripped = raw_str.strip()
    if not stripped or os.path.normpath(stripped) == ".":
        raise SurrogatFel(
            f"{namn} måste vara en specifik katalogsökväg (inte tom eller '.')."
        )
    return Path(stripped) if isinstance(ut_mapp, str) else ut_mapp


def _ar_reell_numerisk_dtype(dtype: np.dtype[Any]) -> bool:
    return bool(
        (np.issubdtype(dtype, np.floating) or np.issubdtype(dtype, np.integer))
        and not np.issubdtype(dtype, np.bool_)
    )


def _ar_reell_heltals_dtype(dtype: np.dtype[Any]) -> bool:
    return bool(np.issubdtype(dtype, np.integer) and not np.issubdtype(dtype, np.bool_))


def _validera_andlig(
    varde: Any,
    namn: str,
    *,
    minst: float | None = None,
    storre_an_minst: bool = False,
) -> float:
    if isinstance(varde, bool | np.bool_) or not isinstance(
        varde, int | float | np.integer | np.floating
    ):
        raise SurrogatFel(f"{namn} måste vara ett reellt tal (inte bool/None/str), fick {varde!r}.")
    tal = float(varde)
    if not math.isfinite(tal):
        raise SurrogatFel(f"{namn} måste vara ändligt (inte NaN/Inf), fick {varde!r}.")
    if minst is not None:
        if storre_an_minst and tal <= minst:
            raise SurrogatFel(f"{namn} måste vara > {minst}, fick {tal}.")
        if not storre_an_minst and tal < minst:
            raise SurrogatFel(f"{namn} måste vara >= {minst}, fick {tal}.")
    return tal


def _validera_geo_grund(
    geo: Any, *, krav_koordinater: bool = False
) -> tuple[int, int, float, float, float | None, float | None]:
    krav = ["hojd", "bredd", "pixelstorlek_x", "pixelstorlek_y"]
    if krav_koordinater:
        krav.extend(["x_min", "y_max"])
    for attr in krav:
        if not hasattr(geo, attr):
            raise SurrogatFel(f"Ogiltig geo: saknar attribut {attr!r}.")
    try:
        raw_hojd = geo.hojd
        raw_bredd = geo.bredd
        raw_dx = geo.pixelstorlek_x
        raw_dy = geo.pixelstorlek_y
        raw_xmin = geo.x_min if (krav_koordinater or hasattr(geo, "x_min")) else None
        raw_ymax = geo.y_max if (krav_koordinater or hasattr(geo, "y_max")) else None
    except SurrogatFel:
        raise
    except Exception as exc:
        raise SurrogatFel(f"Ogiltig geo: {exc}") from exc

    if (
        isinstance(raw_hojd, bool | np.bool_)
        or not isinstance(raw_hojd, int | np.integer)
        or isinstance(raw_bredd, bool | np.bool_)
        or not isinstance(raw_bredd, int | np.integer)
    ):
        raise SurrogatFel(
            f"geo.hojd och geo.bredd måste vara heltal, fick ({raw_hojd!r}, {raw_bredd!r})."
        )
    hojd = int(raw_hojd)
    bredd = int(raw_bredd)
    if hojd <= 0 or bredd <= 0:
        raise SurrogatFel(f"Rastermått måste vara > 0, fick ({hojd}, {bredd}).")
    dx = _validera_andlig(raw_dx, "geo.pixelstorlek_x", minst=0.0, storre_an_minst=True)
    dy = _validera_andlig(raw_dy, "geo.pixelstorlek_y", minst=0.0, storre_an_minst=True)
    x_min = (
        _validera_andlig(raw_xmin, "geo.x_min")
        if (krav_koordinater or raw_xmin is not None)
        else None
    )
    y_max = (
        _validera_andlig(raw_ymax, "geo.y_max")
        if (krav_koordinater or raw_ymax is not None)
        else None
    )
    return hojd, bredd, dx, dy, x_min, y_max


def _validera_geo(geo: Any) -> tuple[int, int, float, float, float, float]:
    hojd, bredd, dx, dy, x_min, y_max = _validera_geo_grund(geo, krav_koordinater=True)
    if x_min is None or y_max is None:
        raise SurrogatFel("geo.x_min och geo.y_max måste vara ändliga tal.")
    return hojd, bredd, dx, dy, x_min, y_max


def _validera_mottagarlista(mottagare: Any) -> list[Mottagare]:
    if isinstance(mottagare, str | bytes | Mapping) or not isinstance(mottagare, Iterable):
        raise SurrogatFel("mottagare måste vara en sekvens av Mottagare-objekt.")
    mott_lista = list(mottagare)
    sedda_id: set[str] = set()
    for idx, m in enumerate(mott_lista):
        if not isinstance(m, Mottagare):
            raise SurrogatFel(
                f"mottagare[{idx}] måste vara en Mottagare, fick {type(m).__name__}."
            )
        if m.mottagare_id in sedda_id:
            raise SurrogatFel(f"Duplicerat mottagare_id: {m.mottagare_id!r}.")
        sedda_id.add(m.mottagare_id)
    return mott_lista


@dataclass(frozen=True)
class Mottagare:
    """Känslig mottagare i SWEREF 99 18 00 (EPSG:3011) med gränsvärde i meter."""

    mottagare_id: str
    namn: str
    e_m: float
    n_m: float
    gransvarde_m: float
    radie_m: float = 2.0
    kategori: MottagarKategori = "ovrigt"

    def __post_init__(self) -> None:
        object.__setattr__(self, "mottagare_id", _validera_text(self.mottagare_id, "mottagare_id"))
        object.__setattr__(self, "namn", _validera_text(self.namn, "namn"))
        object.__setattr__(self, "e_m", _validera_andlig(self.e_m, "e_m"))
        object.__setattr__(self, "n_m", _validera_andlig(self.n_m, "n_m"))
        object.__setattr__(
            self, "gransvarde_m", _validera_andlig(self.gransvarde_m, "gransvarde_m", minst=0.0)
        )
        object.__setattr__(self, "radie_m", _validera_andlig(self.radie_m, "radie_m", minst=0.0))
        if self.kategori not in _MOTTAGAR_KATEGORIER:
            raise SurrogatFel(
                f"Ogiltig kategori {self.kategori!r}, tillåtna: {sorted(_MOTTAGAR_KATEGORIER)}."
            )

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar mottagaren till ett JSON-kompatibelt lexikon."""
        return {
            "mottagare_id": self.mottagare_id,
            "namn": self.namn,
            "e_m": self.e_m,
            "n_m": self.n_m,
            "gransvarde_m": self.gransvarde_m,
            "radie_m": self.radie_m,
            "kategori": self.kategori,
        }


@dataclass(frozen=True)
class ParameterSpec:
    """Specifikation för en plan- eller regnparameter i designrummet."""

    namn: str
    enhet: str
    min_varde: float
    max_varde: float
    roll: ParameterRoll
    nivaer: tuple[float, ...] | None = None
    mal_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "namn", _validera_text(self.namn, "namn"))
        object.__setattr__(self, "enhet", _validera_text(self.enhet, "enhet"))
        min_v = _validera_andlig(self.min_varde, "min_varde")
        max_v = _validera_andlig(self.max_varde, "max_varde")
        if min_v > max_v:
            raise SurrogatFel(
                f"min_varde ({min_v}) får inte vara större än max_varde ({max_v})."
            )
        object.__setattr__(self, "min_varde", min_v)
        object.__setattr__(self, "max_varde", max_v)
        if self.roll not in _PARAMETER_ROLLER:
            raise SurrogatFel(
                f"Ogiltig parameterroll {self.roll!r}, tillåtna: {sorted(_PARAMETER_ROLLER)}."
            )
        if self.nivaer is not None:
            if isinstance(self.nivaer, str | bytes) or not isinstance(self.nivaer, Sequence):
                raise SurrogatFel("nivaer måste vara en sekvens av ändliga tal.")
            if len(self.nivaer) == 0:
                raise SurrogatFel("nivaer får inte vara tom när den anges.")
            norm = tuple(_validera_andlig(v, f"nivaer[{i}]") for i, v in enumerate(self.nivaer))
            for i, v in enumerate(norm):
                if v < min_v or v > max_v:
                    raise SurrogatFel(
                        f"nivaer[{i}]={v} ligger utanför [{min_v}, {max_v}]."
                    )
                if i > 0 and v <= norm[i - 1]:
                    raise SurrogatFel("nivaer måste vara strängt växande.")
            object.__setattr__(self, "nivaer", norm)
        if self.mal_id is not None:
            object.__setattr__(self, "mal_id", _validera_text(self.mal_id, "mal_id"))

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar parameterspecifikationen till ett JSON-kompatibelt lexikon."""
        return {
            "namn": self.namn,
            "enhet": self.enhet,
            "min_varde": self.min_varde,
            "max_varde": self.max_varde,
            "roll": self.roll,
            "nivaer": list(self.nivaer) if self.nivaer is not None else None,
            "mal_id": self.mal_id,
        }


@dataclass(frozen=True)
class ByggbarhetsVillkor:
    """Byggbarhetsvillkor över parametervektorer (linjär olikhet och/eller funktion)."""

    namn: str
    beskrivning: str
    kontroll: Callable[[Mapping[str, float]], bool] | None = None
    koefficienter: Mapping[str, float] | None = field(default=None, hash=False)
    max_summa: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "namn", _validera_text(self.namn, "namn"))
        object.__setattr__(self, "beskrivning", _validera_text(self.beskrivning, "beskrivning"))
        if (self.koefficienter is None) != (self.max_summa is None):
            raise SurrogatFel(
                "koefficienter och max_summa måste anges tillsammans för linjärt villkor."
            )
        if self.kontroll is None and self.koefficienter is None:
            raise SurrogatFel(
                "ByggbarhetsVillkor kräver minst kontroll eller (koefficienter och max_summa)."
            )
        if self.kontroll is not None and not callable(self.kontroll):
            raise SurrogatFel("kontroll måste vara anropbar (callable).")
        if self.koefficienter is not None:
            if not isinstance(self.koefficienter, Mapping) or len(self.koefficienter) == 0:
                raise SurrogatFel("koefficienter måste vara en icke-tom Mapping.")
            norm_koeff: dict[str, float] = {}
            for nyckel, varde in self.koefficienter.items():
                k_namn = _validera_text(nyckel, "koefficienter-nyckel")
                norm_koeff[k_namn] = _validera_andlig(varde, f"koefficienter[{k_namn!r}]")
            object.__setattr__(self, "koefficienter", MappingProxyType(norm_koeff))
            object.__setattr__(
                self, "max_summa", _validera_andlig(self.max_summa, "max_summa")
            )

    def utvardera(self, punkt: Mapping[str, float]) -> bool:
        """Utvärderar villkoret för en parameterpunkt; avvisar icke-ändliga värden."""
        if not isinstance(punkt, Mapping):
            raise SurrogatFel("punkt måste vara en Mapping.")
        norm_punkt: dict[str, float] = {}
        for nyckel, varde in punkt.items():
            p_namn = _validera_text(nyckel, "punkt-nyckel")
            norm_punkt[p_namn] = _validera_andlig(varde, f"punkt[{p_namn!r}]")

        if self.koefficienter is not None and self.max_summa is not None:
            saknade = [n for n in self.koefficienter if n not in norm_punkt]
            if saknade:
                raise SurrogatFel(
                    f"Villkor {self.namn!r} saknar parametrar i punkt: {saknade}."
                )
            summa = math.fsum(
                koeff * norm_punkt[p_namn] for p_namn, koeff in self.koefficienter.items()
            )
            if summa > self.max_summa + 1e-12:
                return False

        if self.kontroll is not None:
            try:
                utfall = self.kontroll(norm_punkt)
            except SurrogatFel:
                raise
            except Exception as exc:
                raise SurrogatFel(
                    f"kontroll för {self.namn!r} kastade {type(exc).__name__}: {exc}"
                ) from exc
            if not isinstance(utfall, bool | np.bool_):
                raise SurrogatFel(
                    f"kontroll för {self.namn!r} måste returnera bool, "
                    f"fick {type(utfall).__name__}."
                )
            if not bool(utfall):
                return False

        return True

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar villkorets metadata till ett JSON-kompatibelt lexikon."""
        if self.koefficienter is not None and self.kontroll is not None:
            typ = "kombinerad"
        elif self.koefficienter is not None:
            typ = "linjar"
        else:
            typ = "funktion"
        ut: dict[str, Any] = {
            "namn": self.namn,
            "beskrivning": self.beskrivning,
            "typ": typ,
            "har_funktion": self.kontroll is not None,
        }
        if self.koefficienter is not None:
            ut["koefficienter"] = dict(self.koefficienter)
            ut["max_summa"] = self.max_summa
        return ut


@dataclass(frozen=True)
class MotorResultat:
    """Motoroberoende resultat för en utvärderad parameterpunkt."""

    motor_namn: str
    kvalitet: MotorKvalitet
    punkt_sha256: str
    djup_per_mottagare_m: Mapping[str, float] = field(hash=False)
    kortid_s: float
    volymfel_rel: float | None = None
    varningar: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "motor_namn", _validera_text(self.motor_namn, "motor_namn"))
        if self.kvalitet not in _MOTOR_KVALITETER:
            raise SurrogatFel(
                f"Ogiltig motorkvalitet {self.kvalitet!r}, tillåtna: {sorted(_MOTOR_KVALITETER)}."
            )
        object.__setattr__(self, "punkt_sha256", _validera_text(self.punkt_sha256, "punkt_sha256"))
        if not isinstance(self.djup_per_mottagare_m, Mapping):
            raise SurrogatFel("djup_per_mottagare_m måste vara en Mapping.")
        norm_djup: dict[str, float] = {}
        for mid, djup in self.djup_per_mottagare_m.items():
            m_id = _validera_text(mid, "mottagare_id")
            norm_djup[m_id] = _validera_andlig(djup, f"djup_per_mottagare_m[{m_id!r}]", minst=0.0)
        object.__setattr__(self, "djup_per_mottagare_m", MappingProxyType(norm_djup))
        object.__setattr__(self, "kortid_s", _validera_andlig(self.kortid_s, "kortid_s", minst=0.0))
        if self.volymfel_rel is not None:
            object.__setattr__(
                self,
                "volymfel_rel",
                _validera_andlig(self.volymfel_rel, "volymfel_rel", minst=0.0),
            )
        if isinstance(self.varningar, str | bytes) or not isinstance(self.varningar, Sequence):
            raise SurrogatFel("varningar måste vara en sekvens av strängar.")
        norm_varn = tuple(str(v) if isinstance(v, str) else _fel_varning(v) for v in self.varningar)
        object.__setattr__(self, "varningar", norm_varn)

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar motorresultatet till ett JSON-kompatibelt lexikon."""
        return {
            "motor_namn": self.motor_namn,
            "kvalitet": self.kvalitet,
            "punkt_sha256": self.punkt_sha256,
            "djup_per_mottagare_m": dict(self.djup_per_mottagare_m),
            "kortid_s": self.kortid_s,
            "volymfel_rel": self.volymfel_rel,
            "varningar": list(self.varningar),
        }


def _fel_varning(varde: Any) -> str:
    raise SurrogatFel(f"Varje varning måste vara en sträng, fick {type(varde).__name__}.")


@dataclass(frozen=True)
class MottagarBesked:
    """Klassificerat gränsvärdesbesked för en mottagare."""

    mottagare_id: str
    djup_min_m: float
    djup_max_m: float
    gransvarde_m: float
    status: BeskedStatus
    etikett: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "mottagare_id", _validera_text(self.mottagare_id, "mottagare_id"))
        d_min = _validera_andlig(self.djup_min_m, "djup_min_m", minst=0.0)
        d_max = _validera_andlig(self.djup_max_m, "djup_max_m", minst=0.0)
        grans = _validera_andlig(self.gransvarde_m, "gransvarde_m", minst=0.0)
        forvantad = klassificera_besked(d_min, d_max, grans)
        if self.status != forvantad:
            raise SurrogatFel(
                f"status {self.status!r} stämmer inte med intervall [{d_min}, {d_max}] "
                f"mot gränsvärde {grans} (förväntade {forvantad!r})."
            )
        object.__setattr__(self, "djup_min_m", d_min)
        object.__setattr__(self, "djup_max_m", d_max)
        object.__setattr__(self, "gransvarde_m", grans)
        object.__setattr__(self, "etikett", _validera_text(self.etikett, "etikett"))

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar mottagarbeskedet till ett JSON-kompatibelt lexikon."""
        return {
            "mottagare_id": self.mottagare_id,
            "djup_min_m": self.djup_min_m,
            "djup_max_m": self.djup_max_m,
            "gransvarde_m": self.gransvarde_m,
            "status": self.status,
            "etikett": self.etikett,
        }


@dataclass(frozen=True)
class MotorIndata:
    """Lättviktscontainer för rasterindata som uppfyller `RasterUnderlag`."""

    mark_z: NDArray[np.float32]
    osakerhet_z: NDArray[np.float32]
    markslag: NDArray[np.uint8]
    geo: Any
    brytlinjer: tuple[Any, ...] = ()
    oppningar: tuple[Any, ...] = ()
    recipient_mask: NDArray[np.bool_] | None = None
    k1_mapp: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.mark_z, np.ndarray):
            raise SurrogatFel(
                f"mark_z måste vara numpy.ndarray, fick {type(self.mark_z).__name__}."
            )
        if not _ar_reell_numerisk_dtype(self.mark_z.dtype):
            raise SurrogatFel(
                "mark_z måste ha reell numerisk dtype (float/int, inte bool/complex/str/object), "
                f"fick dtype={self.mark_z.dtype}."
            )
        if not isinstance(self.osakerhet_z, np.ndarray):
            raise SurrogatFel(
                f"osakerhet_z måste vara numpy.ndarray, fick {type(self.osakerhet_z).__name__}."
            )
        if not _ar_reell_numerisk_dtype(self.osakerhet_z.dtype):
            raise SurrogatFel(
                "osakerhet_z måste ha reell numerisk dtype (float/int, inte "
                f"bool/complex/str/object), fick dtype={self.osakerhet_z.dtype}."
            )
        if not isinstance(self.markslag, np.ndarray):
            raise SurrogatFel(
                f"markslag måste vara numpy.ndarray, fick {type(self.markslag).__name__}."
            )
        if not _ar_reell_heltals_dtype(self.markslag.dtype):
            raise SurrogatFel(
                "markslag måste ha heltalsdtype (inte bool/float/str/object), "
                f"fick dtype={self.markslag.dtype}."
            )
        if self.mark_z.ndim != 2:
            raise SurrogatFel(f"mark_z måste vara 2D, fick {self.mark_z.ndim}D.")
        if self.osakerhet_z.shape != self.mark_z.shape:
            raise SurrogatFel(
                f"osakerhet_z har form {self.osakerhet_z.shape}, förväntade {self.mark_z.shape}."
            )
        if self.markslag.shape != self.mark_z.shape:
            raise SurrogatFel(
                f"markslag har form {self.markslag.shape}, förväntade {self.mark_z.shape}."
            )
        hojd, bredd, _, _, _, _ = _validera_geo_grund(self.geo, krav_koordinater=False)
        if (hojd, bredd) != self.mark_z.shape:
            raise SurrogatFel(
                f"geo ({hojd}x{bredd}) matchar inte mark_z {self.mark_z.shape}."
            )
        if self.recipient_mask is not None:
            if not isinstance(self.recipient_mask, np.ndarray):
                raise SurrogatFel(
                    "recipient_mask måste vara numpy.ndarray eller None, "
                    f"fick {type(self.recipient_mask).__name__}."
                )
            if not np.issubdtype(self.recipient_mask.dtype, np.bool_):
                raise SurrogatFel(
                    "recipient_mask måste ha bool-dtype, "
                    f"fick dtype={self.recipient_mask.dtype}."
                )
            if self.recipient_mask.shape != self.mark_z.shape:
                raise SurrogatFel(
                    f"recipient_mask har form {self.recipient_mask.shape}, "
                    f"förväntade {self.mark_z.shape}."
                )


def klassificera_besked(
    djup_min_m: float,
    djup_max_m: float,
    gransvarde_m: float,
) -> BeskedStatus:
    """Klassificerar ett konfidensintervall för djup mot gränsvärde.

    - `djup_max_m < gransvarde_m` -> `"under"`
    - `djup_min_m >= gransvarde_m` -> `"over"`
    - annars -> `"osakert"`
    """
    d_min = _validera_andlig(djup_min_m, "djup_min_m", minst=0.0)
    d_max = _validera_andlig(djup_max_m, "djup_max_m", minst=0.0)
    grans = _validera_andlig(gransvarde_m, "gransvarde_m", minst=0.0)
    if d_min > d_max:
        raise SurrogatFel(f"djup_min_m ({d_min}) får inte överstiga djup_max_m ({d_max}).")
    if d_max < grans:
        return "under"
    if d_min >= grans:
        return "over"
    return "osakert"


def skapa_mottagarbesked(
    mottagare_id: str,
    djup_min_m: float,
    djup_max_m: float,
    gransvarde_m: float,
) -> MottagarBesked:
    """Skapar ett komplett `MottagarBesked` med standardetikett."""
    status = klassificera_besked(djup_min_m, djup_max_m, gransvarde_m)
    return MottagarBesked(
        mottagare_id=mottagare_id,
        djup_min_m=djup_min_m,
        djup_max_m=djup_max_m,
        gransvarde_m=gransvarde_m,
        status=status,
        etikett=BESKED_ETIKETTER[status],
    )


def extrahera_mottagardjup(
    djup_m: NDArray[np.floating[Any]],
    markslag: NDArray[np.uint8],
    geo: Any,
    mottagare: Sequence[Mottagare],
) -> dict[str, float]:
    """Extraherar maximalt vattendjup (m) per mottagare ur ett 2D-djupraster.

    Byggnadsceller (`markslag == MARKSLAG_BYGGNAD`) exkluderas uttryckligen innan
    `np.isfinite`-kontroll så att NaN/NoData på byggnadstak inte smittar ned mottagare
    och så att byggnadsceller med `0.0` aldrig tolkas som torr mark. Saknas giltiga
    icke-byggnadsceller eller om någon kvarvarande cell har NaN/Inf/negativt djup
    kastas `SurrogatFel`.
    """
    try:
        djup_raw = np.asarray(djup_m)
    except (ValueError, TypeError) as exc:
        raise SurrogatFel(f"Ogiltig djup_m-array: {exc}") from exc
    if np.issubdtype(djup_raw.dtype, np.bool_) or not (
        np.issubdtype(djup_raw.dtype, np.floating)
        or np.issubdtype(djup_raw.dtype, np.integer)
    ):
        raise SurrogatFel(
            f"djup_m måste vara numerisk (float/int), fick dtype={djup_raw.dtype}."
        )
    try:
        djup_arr = np.asarray(djup_raw, dtype=np.float64)
    except (ValueError, TypeError) as exc:
        raise SurrogatFel(f"Kunde inte konvertera djup_m till float64: {exc}") from exc

    try:
        slag_arr = np.asarray(markslag)
    except (ValueError, TypeError) as exc:
        raise SurrogatFel(f"Ogiltig markslag-array: {exc}") from exc
    if np.issubdtype(slag_arr.dtype, np.bool_) or not np.issubdtype(
        slag_arr.dtype, np.integer
    ):
        raise SurrogatFel(
            "markslag måste vara en heltals-array (inte bool/float/str), "
            f"fick dtype={slag_arr.dtype}."
        )

    if djup_arr.ndim != 2 or slag_arr.ndim != 2 or djup_arr.shape != slag_arr.shape:
        raise SurrogatFel(
            f"Oförenliga rasterformer: djup_m={djup_arr.shape}, markslag={slag_arr.shape}."
        )
    hojd, bredd, dx, dy, x_min, y_max = _validera_geo(geo)
    if djup_arr.shape != (hojd, bredd):
        raise SurrogatFel(
            f"Rasterform {djup_arr.shape} matchar inte geo ({hojd}, {bredd})."
        )
    x_max = x_min + bredd * dx
    y_min = y_max - hojd * dy

    mott_lista = _validera_mottagarlista(mottagare)
    resultat: dict[str, float] = {}
    for m in mott_lista:

        if not (x_min <= m.e_m <= x_max and y_min <= m.n_m <= y_max):
            raise SurrogatFel(
                f"Mottagare {m.mottagare_id!r} vid ({m.e_m}, {m.n_m}) ligger utanför "
                f"rastrets utbredning [{x_min}, {x_max}] x [{y_min}, {y_max}]."
            )

        if m.radie_m == 0.0:
            kol = min(bredd - 1, max(0, math.floor((m.e_m - x_min) / dx)))
            rad = min(hojd - 1, max(0, math.floor((y_max - m.n_m) / dy)))
            if int(slag_arr[rad, kol]) == MARKSLAG_BYGGNAD:
                raise SurrogatFel(
                    f"Mottagare {m.mottagare_id!r} (radie_m=0.0) träffar enbart byggnadscell "
                    f"vid ({rad}, {kol})."
                )
            val = float(djup_arr[rad, kol])
            if not math.isfinite(val):
                raise SurrogatFel(
                    f"Mottagare {m.mottagare_id!r} har icke-ändligt djup ({val}) "
                    f"i cell ({rad}, {kol})."
                )
            if val < -1e-6:
                raise SurrogatFel(
                    f"Mottagare {m.mottagare_id!r} har negativt djup ({val} m) "
                    f"i cell ({rad}, {kol})."
                )
            resultat[m.mottagare_id] = max(0.0, val)
            continue

        kol0 = max(0, math.floor((m.e_m - m.radie_m - x_min) / dx) - 1)
        kol1 = min(bredd, math.ceil((m.e_m + m.radie_m - x_min) / dx) + 1)
        rad0 = max(0, math.floor((y_max - (m.n_m + m.radie_m)) / dy) - 1)
        rad1 = min(hojd, math.ceil((y_max - (m.n_m - m.radie_m)) / dy) + 1)

        if kol1 <= kol0 or rad1 <= rad0:
            raise SurrogatFel(
                f"Mottagare {m.mottagare_id!r} täcker inga celler inom radie {m.radie_m} m."
            )

        e_vek = x_min + (np.arange(kol0, kol1, dtype=np.float64) + 0.5) * dx
        n_vek = y_max - (np.arange(rad0, rad1, dtype=np.float64) + 0.5) * dy
        sub_e, sub_n = np.meshgrid(e_vek, n_vek)
        i_radie = np.hypot(sub_e - m.e_m, sub_n - m.n_m) <= m.radie_m + 1e-12

        sub_slag = slag_arr[rad0:rad1, kol0:kol1]
        giltig = i_radie & (sub_slag != MARKSLAG_BYGGNAD)
        if not bool(np.any(giltig)):
            raise SurrogatFel(
                f"Mottagare {m.mottagare_id!r} saknar giltiga icke-byggnadsceller inom "
                f"radie {m.radie_m} m."
            )

        sub_djup = djup_arr[rad0:rad1, kol0:kol1]
        vals = np.asarray(sub_djup[giltig], dtype=np.float64)
        if not bool(np.all(np.isfinite(vals))):
            raise SurrogatFel(
                f"Mottagare {m.mottagare_id!r} har NaN/Inf/NoData i giltig cell inom "
                f"radie {m.radie_m} m."
            )
        if bool(np.any(vals < -1e-6)):
            raise SurrogatFel(
                f"Mottagare {m.mottagare_id!r} har negativt djup (< -1e-6 m) inom "
                f"radie {m.radie_m} m."
            )
        resultat[m.mottagare_id] = max(0.0, float(np.max(vals)))

    return resultat


@runtime_checkable
class RasterUnderlag(Protocol):
    """Strukturellt protokoll för K1-indata, LappTillampning och MotorIndata."""

    @property
    def mark_z(self) -> NDArray[np.float32]: ...

    @property
    def osakerhet_z(self) -> NDArray[np.float32]: ...

    @property
    def markslag(self) -> NDArray[np.uint8]: ...

    @property
    def geo(self) -> Any: ...


@runtime_checkable
class DesignRum(Protocol):
    """Strukturellt protokoll för parametriserat designrum med byggbarhetsvillkor."""

    @property
    def parametrar(self) -> tuple[ParameterSpec, ...]: ...

    @property
    def villkor(self) -> tuple[ByggbarhetsVillkor, ...]: ...


@runtime_checkable
class SkyfallsMotor(Protocol):
    """Gemensamt gränssnitt för deterministiska skyfallsmotorer (Floden, LISFLOOD-FP m.fl.)."""

    @property
    def namn(self) -> str: ...

    @property
    def kvalitet(self) -> MotorKvalitet: ...

    def kor(
        self,
        indata_eller_lapp: RasterUnderlag,
        regn_parametrar: Mapping[str, Any],
        mottagare: Sequence[Mottagare],
        punkt_sha256: str,
    ) -> MotorResultat: ...


@runtime_checkable
class UrvalsStrategi(Protocol):
    """Gränssnitt för experimentdesign / urvalsstrategier över ett designrum."""

    @property
    def namn(self) -> str: ...

    def valj_punkter(self, mall: DesignRum, antal: int) -> list[dict[str, float]]: ...


@runtime_checkable
class SurrogatModell(Protocol):
    """Gränssnitt för statistisk eller algebraisk surrogatmodell."""

    @property
    def namn(self) -> str: ...

    def anpassa(
        self,
        punkter: Sequence[Mapping[str, float]],
        mal_djup_m: Sequence[float],
        *,
        bas_djup_m: Sequence[float] | None = None,
    ) -> None: ...

    def prediktera(
        self,
        punkter: Sequence[Mapping[str, float]],
        *,
        bas_djup_m: Sequence[float] | None = None,
    ) -> list[tuple[float, float]]: ...
