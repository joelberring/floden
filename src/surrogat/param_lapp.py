"""Parametriserad planändringsgenerator (`K3/v1`) för surrogatkörningar."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

import numpy as np
from shapely.errors import ShapelyError
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon, box

from gemensamt.hash import sha256_bytes
from gemensamt.regn import RegnFel, dahlstrom_2010_intensitet_mm_h
from lapp.kontrakt import (
    BRYTLINJE_TYPER_K3,
    GILTIGA_MARKSLAG,
    KONTRAKT_K3,
    HojdYta,
    LappBrytlinje,
    LappFel,
    LappMagasin,
    LappMarkslag,
    ProjektLapp,
)
from surrogat.kontrakt import (
    ByggbarhetsVillkor,
    ParameterRoll,
    ParameterSpec,
    SurrogatFel,
    _validera_andlig,
    _validera_text,
)

GeometriTyp = Literal["polygon", "brytlinje"]

_GEOMETRI_TYPER: frozenset[str] = frozenset({"polygon", "brytlinje"})
_SPATIALA_ROLLER: frozenset[ParameterRoll] = frozenset(
    {"hojdyta_delta_m", "magasin_djup_m", "vall_hojd_m", "hardgjord_andel"}
)
_POLYGON_KRAVDA_ROLLER: frozenset[ParameterRoll] = frozenset(
    {"hojdyta_delta_m", "magasin_djup_m", "hardgjord_andel"}
)


def _normalisera_flyttal(varde: float) -> float:
    return 0.0 if varde == 0.0 else float(varde)


def _validera_markslag_kod(varde: Any, namn: str) -> int:
    if isinstance(varde, bool | np.bool_) or not isinstance(varde, int | np.integer):
        raise SurrogatFel(f"{namn} måste vara ett heltal i 0..9, fick {varde!r}.")
    kod = int(varde)
    if kod not in GILTIGA_MARKSLAG:
        raise SurrogatFel(f"Ogiltig {namn}={kod}, måste vara i 0..9.")
    return kod


def _normalisera_koordinater(
    punkter: Sequence[Sequence[float]],
    namn: str,
) -> tuple[tuple[float, float], ...]:
    if isinstance(punkter, str | bytes) or not isinstance(punkter, Sequence):
        raise SurrogatFel(f"{namn} måste vara en sekvens av (E, N)-koordinatpar.")
    norm: list[tuple[float, float]] = []
    for idx, punkt in enumerate(punkter):
        if isinstance(punkt, str | bytes) or not isinstance(punkt, Sequence) or len(punkt) != 2:
            raise SurrogatFel(f"{namn}[{idx}] måste ha exakt 2 koordinater (E, N).")
        e = _normalisera_flyttal(_validera_andlig(punkt[0], f"{namn}[{idx}].E"))
        n = _normalisera_flyttal(_validera_andlig(punkt[1], f"{namn}[{idx}].N"))
        norm.append((e, n))
    return tuple(norm)


def _extrakt_polygoner(geom: Any, min_area: float = 1e-9) -> list[Any]:
    """Plockar ut giltiga Shapely-polygoner med area > `min_area` i deterministisk ordning."""
    if geom is None or bool(geom.is_empty):
        return []
    if isinstance(geom, Polygon):
        if float(geom.area) > min_area:
            return [geom]
        return []
    if isinstance(geom, MultiPolygon | GeometryCollection):
        delar: list[Any] = []
        for del_geom in geom.geoms:
            delar.extend(_extrakt_polygoner(del_geom, min_area=min_area))
        delar.sort(
            key=lambda p: (
                float(p.bounds[0]),
                float(p.bounds[1]),
                float(p.bounds[2]),
                float(p.bounds[3]),
                -float(p.area),
            )
        )
        return delar
    return []


def _polygon_till_koordinater(poly: Any) -> tuple[tuple[float, float], ...]:
    coords = [
        (_normalisera_flyttal(float(x)), _normalisera_flyttal(float(y)))
        for x, y in poly.exterior.coords
    ]
    if len(coords) >= 4 and coords[0] == coords[-1]:
        coords.pop()
    if len(coords) < 3:
        raise SurrogatFel("Delpolygon efter klippning har färre än 3 hörn.")
    return tuple(coords)


@dataclass(frozen=True)
class GeometriSpec:
    """Geometrisk referensspecifikation i SWEREF 99 18 00 (EPSG:3011) för en parameter."""

    polygon: tuple[tuple[float, float], ...]
    typ: GeometriTyp = "polygon"
    markslag: int | None = None
    markslag_genomslapplig: int = 4
    osakerhet_m: float = 0.05
    referens_niva_rh2000: float | None = None
    slant_forhallande: float | None = None
    slant_bredd_m: float | None = None
    slant_markslag: int | None = None
    brytlinje_typ: str = "bankkant"

    def __post_init__(self) -> None:
        if self.typ not in _GEOMETRI_TYPER:
            raise SurrogatFel(
                f"Ogiltig geometrityp {self.typ!r}, tillåtna: {sorted(_GEOMETRI_TYPER)}."
            )
        norm_poly = _normalisera_koordinater(self.polygon, "polygon")
        if self.typ == "polygon":
            if len(norm_poly) < 3:
                raise SurrogatFel(
                    f"Polygon-geometri kräver minst 3 hörn, fick {len(norm_poly)}."
                )
            try:
                shp_poly = Polygon(norm_poly)
                ar_giltig = bool(shp_poly.is_valid) and not bool(shp_poly.is_empty)
                area = float(shp_poly.area)
            except (ShapelyError, ValueError) as exc:
                raise SurrogatFel(f"Ogiltig polygongeometri: {exc}") from exc
            if not ar_giltig or not math.isfinite(area) or area <= 0.0:
                raise SurrogatFel(
                    f"Polygon-geometri måste vara giltig med area > 0 m², fick area={area}."
                )
        else:
            if len(norm_poly) < 2:
                raise SurrogatFel(
                    f"Brytlinje-geometri kräver minst 2 punkter, fick {len(norm_poly)}."
                )
            try:
                shp_line = LineString(norm_poly)
                ar_giltig = bool(shp_line.is_valid) and not bool(shp_line.is_empty)
                langd = float(shp_line.length)
            except (ShapelyError, ValueError) as exc:
                raise SurrogatFel(f"Ogiltig brytlinjegeometri: {exc}") from exc
            if not ar_giltig or not math.isfinite(langd) or langd <= 0.0:
                raise SurrogatFel(
                    f"Brytlinje-geometri måste ha längd > 0 m, fick längd={langd}."
                )
        object.__setattr__(self, "polygon", norm_poly)

        if self.markslag is not None:
            object.__setattr__(
                self, "markslag", _validera_markslag_kod(self.markslag, "markslag")
            )
        object.__setattr__(
            self,
            "markslag_genomslapplig",
            _validera_markslag_kod(self.markslag_genomslapplig, "markslag_genomslapplig"),
        )
        object.__setattr__(
            self,
            "osakerhet_m",
            _normalisera_flyttal(_validera_andlig(self.osakerhet_m, "osakerhet_m", minst=0.0)),
        )
        if self.referens_niva_rh2000 is not None:
            object.__setattr__(
                self,
                "referens_niva_rh2000",
                _normalisera_flyttal(
                    _validera_andlig(self.referens_niva_rh2000, "referens_niva_rh2000")
                ),
            )

        if self.slant_forhallande is not None and self.slant_bredd_m is not None:
            raise SurrogatFel(
                "slant_forhallande och slant_bredd_m kan inte anges samtidigt."
            )
        if self.slant_forhallande is not None:
            object.__setattr__(
                self,
                "slant_forhallande",
                _normalisera_flyttal(
                    _validera_andlig(
                        self.slant_forhallande,
                        "slant_forhallande",
                        minst=0.0,
                        storre_an_minst=True,
                    )
                ),
            )
        if self.slant_bredd_m is not None:
            object.__setattr__(
                self,
                "slant_bredd_m",
                _normalisera_flyttal(
                    _validera_andlig(
                        self.slant_bredd_m,
                        "slant_bredd_m",
                        minst=0.0,
                        storre_an_minst=True,
                    )
                ),
            )
        if self.slant_markslag is not None:
            if self.slant_forhallande is None and self.slant_bredd_m is None:
                raise SurrogatFel(
                    "slant_markslag kräver att slant_forhallande eller slant_bredd_m anges."
                )
            object.__setattr__(
                self,
                "slant_markslag",
                _validera_markslag_kod(self.slant_markslag, "slant_markslag"),
            )

        bryt_typ = _validera_text(self.brytlinje_typ, "brytlinje_typ")
        if bryt_typ not in BRYTLINJE_TYPER_K3:
            raise SurrogatFel(
                f"Ogiltig brytlinje_typ {bryt_typ!r}, tillåtna: {sorted(BRYTLINJE_TYPER_K3)}."
            )
        object.__setattr__(self, "brytlinje_typ", bryt_typ)

    @property
    def area_m2(self) -> float:
        """Returnerar polygonarean i m² (0.0 för brytlinje)."""
        if self.typ == "brytlinje":
            return 0.0
        return float(Polygon(self.polygon).area)

    def till_dict(self, *, inkludera_polygon: bool = True) -> dict[str, Any]:
        """Serialiserar geometrispecifikationen till JSON-kompatibelt lexikon."""
        ut: dict[str, Any] = {
            "typ": self.typ,
            "area_m2": self.area_m2,
            "markslag": self.markslag,
            "markslag_genomslapplig": self.markslag_genomslapplig,
            "osakerhet_m": self.osakerhet_m,
            "referens_niva_rh2000": self.referens_niva_rh2000,
            "slant_forhallande": self.slant_forhallande,
            "slant_bredd_m": self.slant_bredd_m,
            "slant_markslag": self.slant_markslag,
            "brytlinje_typ": self.brytlinje_typ,
        }
        if inkludera_polygon:
            ut["polygon"] = [[p[0], p[1]] for p in self.polygon]
        return ut


@dataclass(frozen=True)
class ParametriseradMall:
    """Parametriserat designrum med referensgeometrier och basregn för `K3/v1`-lappar."""

    mall_id: str
    bas_recept_sha256: str
    parametrar: tuple[ParameterSpec, ...]
    villkor: tuple[ByggbarhetsVillkor, ...] = ()
    geometrier: Mapping[str, GeometriSpec | Sequence[Sequence[float]]] = field(
        default_factory=dict, hash=False
    )
    bas_regn_mm: float = 60.0
    bas_klimatfaktor: float = 1.0
    bas_varaktighet_min: float = 60.0
    efterrinning_s: float = 600.0
    aterkomsttid_ar: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "mall_id", _validera_text(self.mall_id, "mall_id"))
        object.__setattr__(
            self,
            "bas_recept_sha256",
            _validera_text(self.bas_recept_sha256, "bas_recept_sha256"),
        )

        if isinstance(self.parametrar, str | bytes) or not isinstance(self.parametrar, Sequence):
            raise SurrogatFel("parametrar måste vara en sekvens av ParameterSpec.")
        if len(self.parametrar) == 0:
            raise SurrogatFel("parametrar får inte vara tom.")
        norm_params: list[ParameterSpec] = []
        sedda_namn: set[str] = set()
        antal_klimatfaktor = 0
        antal_varaktighet = 0
        for idx, spec in enumerate(self.parametrar):
            if not isinstance(spec, ParameterSpec):
                raise SurrogatFel(
                    f"parametrar[{idx}] måste vara ParameterSpec, fick {type(spec).__name__}."
                )
            if spec.namn in sedda_namn:
                raise SurrogatFel(f"Duplicerat parameternamn: {spec.namn!r}.")
            sedda_namn.add(spec.namn)
            if spec.roll == "klimatfaktor":
                antal_klimatfaktor += 1
                if spec.min_varde <= 0.0:
                    raise SurrogatFel(
                        f"Parameter {spec.namn!r} (klimatfaktor) måste ha min_varde > 0.0."
                    )
            elif spec.roll == "regn_varaktighet_min":
                antal_varaktighet += 1
                if spec.min_varde <= 0.0:
                    raise SurrogatFel(
                        f"Parameter {spec.namn!r} (regn_varaktighet_min) måste ha "
                        "min_varde > 0.0."
                    )
            elif spec.roll == "hardgjord_andel":
                if spec.min_varde < 0.0 or spec.max_varde > 1.0:
                    raise SurrogatFel(
                        f"Parameter {spec.namn!r} (hardgjord_andel) måste ligga inom [0.0, 1.0], "
                        f"fick [{spec.min_varde}, {spec.max_varde}]."
                    )
            elif spec.roll == "magasin_djup_m":
                if spec.min_varde < 0.0:
                    raise SurrogatFel(
                        f"Parameter {spec.namn!r} (magasin_djup_m) måste ha min_varde >= 0.0."
                    )
            elif spec.roll == "vall_hojd_m" and spec.min_varde < 0.0:
                raise SurrogatFel(
                    f"Parameter {spec.namn!r} (vall_hojd_m) måste ha min_varde >= 0.0."
                )
            norm_params.append(spec)

        if antal_klimatfaktor > 1:
            raise SurrogatFel("Högst en parameter med roll 'klimatfaktor' tillåts per mall.")
        if antal_varaktighet > 1:
            raise SurrogatFel(
                "Högst en parameter med roll 'regn_varaktighet_min' tillåts per mall."
            )
        object.__setattr__(self, "parametrar", tuple(norm_params))

        if isinstance(self.villkor, str | bytes) or not isinstance(self.villkor, Sequence):
            raise SurrogatFel("villkor måste vara en sekvens av ByggbarhetsVillkor.")
        norm_villkor: list[ByggbarhetsVillkor] = []
        for idx, v in enumerate(self.villkor):
            if not isinstance(v, ByggbarhetsVillkor):
                raise SurrogatFel(
                    f"villkor[{idx}] måste vara ByggbarhetsVillkor, fick {type(v).__name__}."
                )
            norm_villkor.append(v)
        object.__setattr__(self, "villkor", tuple(norm_villkor))

        if not isinstance(self.geometrier, Mapping):
            raise SurrogatFel("geometrier måste vara en Mapping.")
        norm_geom: dict[str, GeometriSpec] = {}
        for raw_key, raw_val in self.geometrier.items():
            gid = _validera_text(raw_key, "geometrier-nyckel")
            if isinstance(raw_val, GeometriSpec):
                norm_geom[gid] = raw_val
            else:
                norm_geom[gid] = GeometriSpec(
                    polygon=_normalisera_koordinater(raw_val, f"geometrier[{gid!r}]")
                )
        object.__setattr__(self, "geometrier", MappingProxyType(norm_geom))

        for spec in norm_params:
            if spec.roll in _SPATIALA_ROLLER:
                mal = spec.mal_id or spec.namn
                if mal not in norm_geom:
                    raise SurrogatFel(
                        f"Spatial parameter {spec.namn!r} (roll={spec.roll!r}) saknar "
                        f"geometri för nyckel {mal!r}."
                    )
                geom = norm_geom[mal]
                if spec.roll in _POLYGON_KRAVDA_ROLLER and geom.typ != "polygon":
                    raise SurrogatFel(
                        f"Parameter {spec.namn!r} (roll={spec.roll!r}) kräver "
                        f"typ='polygon', fick {geom.typ!r}."
                    )

        object.__setattr__(
            self,
            "bas_regn_mm",
            _normalisera_flyttal(_validera_andlig(self.bas_regn_mm, "bas_regn_mm", minst=0.0)),
        )
        object.__setattr__(
            self,
            "bas_klimatfaktor",
            _normalisera_flyttal(
                _validera_andlig(
                    self.bas_klimatfaktor,
                    "bas_klimatfaktor",
                    minst=0.0,
                    storre_an_minst=True,
                )
            ),
        )
        object.__setattr__(
            self,
            "bas_varaktighet_min",
            _normalisera_flyttal(
                _validera_andlig(
                    self.bas_varaktighet_min,
                    "bas_varaktighet_min",
                    minst=0.0,
                    storre_an_minst=True,
                )
            ),
        )
        object.__setattr__(
            self,
            "efterrinning_s",
            _normalisera_flyttal(
                _validera_andlig(self.efterrinning_s, "efterrinning_s", minst=0.0)
            ),
        )
        if self.aterkomsttid_ar is not None:
            object.__setattr__(
                self,
                "aterkomsttid_ar",
                _normalisera_flyttal(
                    _validera_andlig(
                        self.aterkomsttid_ar,
                        "aterkomsttid_ar",
                        minst=0.0,
                        storre_an_minst=True,
                    )
                ),
            )

    def geometri_for(self, spec: ParameterSpec) -> GeometriSpec:
        """Returnerar `GeometriSpec` kopplad till en spatial `ParameterSpec`."""
        if not isinstance(spec, ParameterSpec):
            raise SurrogatFel("spec måste vara en ParameterSpec.")
        if spec.roll not in _SPATIALA_ROLLER:
            raise SurrogatFel(f"Parameter {spec.namn!r} (roll={spec.roll!r}) har ingen geometri.")
        nyckel = spec.mal_id or spec.namn
        if nyckel not in self.geometrier:
            raise SurrogatFel(
                f"Saknar geometri för parameter {spec.namn!r} (nyckel {nyckel!r})."
            )
        geom = self.geometrier[nyckel]
        if not isinstance(geom, GeometriSpec):
            return GeometriSpec(polygon=_normalisera_koordinater(geom, f"geometrier[{nyckel!r}]"))
        return geom

    def till_dict(self, *, inkludera_geometrier: bool = True) -> dict[str, Any]:
        """Serialiserar hela designrummet till ett JSON-kompatibelt `designrum.json`-lexikon."""
        regn_bas: dict[str, Any] = {
            "regn_mm": self.bas_regn_mm,
            "klimatfaktor": self.bas_klimatfaktor,
            "varaktighet_min": self.bas_varaktighet_min,
            "efterrinning_s": self.efterrinning_s,
            "aterkomsttid_ar": self.aterkomsttid_ar,
        }
        geometrier_dict: dict[str, Any] = {}
        for gid, g in sorted(self.geometrier.items()):
            spec_g = (
                g
                if isinstance(g, GeometriSpec)
                else GeometriSpec(polygon=_normalisera_koordinater(g, f"geometrier[{gid!r}]"))
            )
            geometrier_dict[gid] = spec_g.till_dict(inkludera_polygon=inkludera_geometrier)
        return {
            "kontrakt": "surrogat-designrum/v1",
            "mall_id": self.mall_id,
            "bas_recept_sha256": self.bas_recept_sha256,
            "epsg": 3011,
            "regn_bas": regn_bas,
            "parametrar": [p.till_dict() for p in self.parametrar],
            "villkor": [v.till_dict() for v in self.villkor],
            "geometrier": geometrier_dict,
        }


def _kontrollera_rollgrans(spec: ParameterSpec, val: float) -> str | None:
    if spec.roll == "magasin_djup_m" and val < 0.0:
        return f"Parameter {spec.namn!r} (magasin_djup_m) måste vara >= 0.0, fick {val}."
    if spec.roll == "vall_hojd_m" and val < 0.0:
        return f"Parameter {spec.namn!r} (vall_hojd_m) måste vara >= 0.0, fick {val}."
    if spec.roll == "hardgjord_andel" and (val < 0.0 or val > 1.0):
        return f"Parameter {spec.namn!r} (hardgjord_andel) måste ligga i [0.0, 1.0], fick {val}."
    if spec.roll == "klimatfaktor" and val <= 0.0:
        return f"Parameter {spec.namn!r} (klimatfaktor) måste vara > 0.0, fick {val}."
    if spec.roll == "regn_varaktighet_min" and val <= 0.0:
        return f"Parameter {spec.namn!r} (regn_varaktighet_min) måste vara > 0.0, fick {val}."
    return None


def validera_byggbarhet(
    mall: ParametriseradMall,
    punkt: Mapping[str, float],
) -> tuple[bool, list[str]]:
    """Kontrollerar parametervektorn mot alla gränser, nivåer, rollkrav och bivillkor.

    Kastar `SurrogatFel` om `mall` inte är en `ParametriseradMall` eller om `punkt`
    inte är en `Mapping`. Alla parameter- och villkorsfel samlas utan kortslutning
    och returneras som `(False, orsaker)`.
    """
    if not isinstance(mall, ParametriseradMall):
        raise SurrogatFel("mall måste vara en ParametriseradMall.")
    if not isinstance(punkt, Mapping):
        raise SurrogatFel("punkt måste vara en Mapping.")

    orsaker: list[str] = []
    spec_per_namn = {spec.namn: spec for spec in mall.parametrar}
    norm_punkt: dict[str, float] = {}
    alla_giltiga = True

    for spec in mall.parametrar:
        if spec.namn not in punkt:
            orsaker.append(f"Saknad parameter {spec.namn!r}.")
            alla_giltiga = False
            continue
        try:
            tal = _normalisera_flyttal(_validera_andlig(punkt[spec.namn], f"punkt[{spec.namn!r}]"))
        except SurrogatFel as exc:
            orsaker.append(str(exc))
            alla_giltiga = False
            continue

        norm_punkt[spec.namn] = tal
        if tal < spec.min_varde or tal > spec.max_varde:
            orsaker.append(
                f"Parameter {spec.namn!r}={tal} ligger utanför "
                f"[{spec.min_varde}, {spec.max_varde}]."
            )
        if spec.nivaer is not None and not any(
            math.isclose(tal, niv, rel_tol=0.0, abs_tol=1e-9) for niv in spec.nivaer
        ):
            orsaker.append(
                f"Parameter {spec.namn!r}={tal} matchar ingen tillåten nivå {list(spec.nivaer)}."
            )
        roll_fel = _kontrollera_rollgrans(spec, tal)
        if roll_fel is not None:
            orsaker.append(roll_fel)

    okanda = [nyckel for nyckel in punkt if nyckel not in spec_per_namn]
    for nyckel in okanda:
        orsaker.append(f"Okänd parameter i punkt: {nyckel!r}.")

    if alla_giltiga:
        for villkor in mall.villkor:
            try:
                if not villkor.utvardera(norm_punkt):
                    orsaker.append(
                        f"Byggbarhetsvillkor {villkor.namn!r} ej uppfyllt: {villkor.beskrivning}."
                    )
            except SurrogatFel as exc:
                orsaker.append(f"Byggbarhetsvillkor {villkor.namn!r} fel: {exc}")

    return (len(orsaker) == 0, orsaker)


def _normalisera_exakt_punkt(
    mall: ParametriseradMall,
    punkt: Mapping[str, float],
) -> dict[str, float]:
    if not isinstance(mall, ParametriseradMall):
        raise SurrogatFel("mall måste vara en ParametriseradMall.")
    if not isinstance(punkt, Mapping):
        raise SurrogatFel("punkt måste vara en Mapping.")

    spec_per_namn = {spec.namn: spec for spec in mall.parametrar}
    saknade = [spec.namn for spec in mall.parametrar if spec.namn not in punkt]
    if saknade:
        raise SurrogatFel(f"Saknade parametrar i punkt: {saknade}.")
    okanda = [nyckel for nyckel in punkt if nyckel not in spec_per_namn]
    if okanda:
        raise SurrogatFel(f"Okända parametrar i punkt: {okanda}.")

    norm: dict[str, float] = {}
    for spec in mall.parametrar:
        norm[spec.namn] = _normalisera_flyttal(
            _validera_andlig(punkt[spec.namn], f"punkt[{spec.namn!r}]")
        )
    return norm


def berakna_punkt_sha256(
    mall: ParametriseradMall,
    punkt: Mapping[str, float],
    bas_recept_sha256: str | None = None,
) -> str:
    """Beräknar deterministisk 64-teckens hex SHA-256 över mall, basrecept och parameterpunkt."""
    if not isinstance(mall, ParametriseradMall):
        raise SurrogatFel("mall måste vara en ParametriseradMall.")
    eff_bas_sha = _validera_text(
        bas_recept_sha256 if bas_recept_sha256 is not None else mall.bas_recept_sha256,
        "bas_recept_sha256",
    )
    norm_punkt = _normalisera_exakt_punkt(mall, punkt)
    geometrier_dict: dict[str, Any] = {}
    for gid, g in sorted(mall.geometrier.items()):
        spec_g = (
            g
            if isinstance(g, GeometriSpec)
            else GeometriSpec(polygon=_normalisera_koordinater(g, f"geometrier[{gid!r}]"))
        )
        geometrier_dict[gid] = spec_g.till_dict(inkludera_polygon=True)

    payload = {
        "kontrakt": "surrogat-punkt/v1",
        "mall_id": mall.mall_id,
        "bas_recept_sha256": eff_bas_sha,
        "regn_bas": {
            "regn_mm": mall.bas_regn_mm,
            "klimatfaktor": mall.bas_klimatfaktor,
            "varaktighet_min": mall.bas_varaktighet_min,
            "efterrinning_s": mall.efterrinning_s,
            "aterkomsttid_ar": mall.aterkomsttid_ar,
        },
        "geometrier": geometrier_dict,
        "parametrar": [
            [spec.namn, norm_punkt[spec.namn]]
            for spec in sorted(mall.parametrar, key=lambda s: s.namn)
        ],
    }
    kanonisk = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(kanonisk.encode("utf-8"))


def _dela_polygon_ost_bisektion(
    polygon: tuple[tuple[float, float], ...],
    andel_hardgjord: float,
) -> tuple[list[tuple[tuple[float, float], ...]], list[tuple[tuple[float, float], ...]]]:
    """Delar `polygon` deterministiskt längs ostlig koordinat (E) via 60-stegs bisektion.

    Returnerar `(genomslappliga_polygoner, hardgjorda_polygoner)`.
    """
    if andel_hardgjord <= 0.0:
        return ([polygon], [])
    if andel_hardgjord >= 1.0:
        return ([], [polygon])

    shp_poly = Polygon(polygon)
    total_area = float(shp_poly.area)
    if total_area <= 0.0:
        raise SurrogatFel("Polygon för hardgjord_andel har area <= 0.")

    min_e, min_n, max_e, max_n = (float(c) for c in shp_poly.bounds)
    n0 = min_n - 1.0
    n1 = max_n + 1.0
    e_lo_pad = min_e - 1.0
    e_hi_pad = max_e + 1.0
    mal_area = andel_hardgjord * total_area

    lo = min_e
    hi = max_e
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        vanster_area = float(shp_poly.intersection(box(e_lo_pad, n0, mid, n1)).area)
        if vanster_area < mal_area:
            lo = mid
        else:
            hi = mid
    e_cut = 0.5 * (lo + hi)

    hard_geom = shp_poly.intersection(box(e_lo_pad, n0, e_cut, n1))
    perm_geom = shp_poly.intersection(box(e_cut, n0, e_hi_pad, n1))

    perm_delar = [_polygon_till_koordinater(p) for p in _extrakt_polygoner(perm_geom)]
    hard_delar = [_polygon_till_koordinater(p) for p in _extrakt_polygoner(hard_geom)]
    return (perm_delar, hard_delar)


def _bygg_hojdyta(
    yta_id: str,
    geom: GeometriSpec,
    delta_m: float,
) -> HojdYta:
    if geom.referens_niva_rh2000 is not None:
        return HojdYta(
            yta_id=yta_id,
            polygon=geom.polygon,
            hojd_rh2000=geom.referens_niva_rh2000 + delta_m,
            osakerhet_m=geom.osakerhet_m,
            markslag=geom.markslag,
            slant_forhallande=geom.slant_forhallande,
            slant_bredd_m=geom.slant_bredd_m,
            slant_markslag=geom.slant_markslag,
        )
    return HojdYta(
        yta_id=yta_id,
        polygon=geom.polygon,
        delta_m=delta_m,
        osakerhet_m=geom.osakerhet_m,
        markslag=geom.markslag,
        slant_forhallande=geom.slant_forhallande,
        slant_bredd_m=geom.slant_bredd_m,
        slant_markslag=geom.slant_markslag,
    )


def bygg_lapp_och_regn(
    mall: ParametriseradMall,
    punkt: Mapping[str, float],
    bas_recept_sha256: str | None = None,
) -> tuple[ProjektLapp, dict[str, float]]:
    """Översätter en byggbar parameterpunkt till deterministisk `ProjektLapp` (`K3/v1`) och regn."""
    if not isinstance(mall, ParametriseradMall):
        raise SurrogatFel("mall måste vara en ParametriseradMall.")
    eff_bas_sha = _validera_text(
        bas_recept_sha256 if bas_recept_sha256 is not None else mall.bas_recept_sha256,
        "bas_recept_sha256",
    )
    ok, orsaker = validera_byggbarhet(mall, punkt)
    if not ok:
        raise SurrogatFel("Obyggbar parameterpunkt: " + "; ".join(orsaker))

    norm_punkt = _normalisera_exakt_punkt(mall, punkt)
    punkt_sha = berakna_punkt_sha256(mall, norm_punkt, eff_bas_sha)

    hojdytor: list[HojdYta] = []
    magasin: list[LappMagasin] = []
    markslag_andringar: list[LappMarkslag] = []
    brytlinjer_nya: list[LappBrytlinje] = []

    eff_kf = mall.bas_klimatfaktor
    eff_var_min = mall.bas_varaktighet_min

    try:
        for spec in sorted(mall.parametrar, key=lambda s: s.namn):
            val = norm_punkt[spec.namn]
            if spec.roll == "hojdyta_delta_m":
                geom = mall.geometri_for(spec)
                if (
                    val != 0.0
                    or geom.markslag is not None
                    or geom.referens_niva_rh2000 is not None
                ):
                    hojdytor.append(_bygg_hojdyta(f"hojdyta_{spec.namn}", geom, val))
            elif spec.roll == "vall_hojd_m":
                geom = mall.geometri_for(spec)
                if val > 0.0:
                    if geom.typ == "polygon":
                        hojdytor.append(_bygg_hojdyta(f"vall_{spec.namn}", geom, val))
                    else:
                        brytlinjer_nya.append(
                            LappBrytlinje(
                                brytlinje_id=f"vall_{spec.namn}",
                                koordinater=geom.polygon,
                                typ=geom.brytlinje_typ,
                                hojd_m=val,
                            )
                        )
            elif spec.roll == "magasin_djup_m":
                geom = mall.geometri_for(spec)
                if val > 0.0 or (geom.referens_niva_rh2000 is not None and val >= 0.0):
                    botten = (
                        geom.referens_niva_rh2000 - val
                        if geom.referens_niva_rh2000 is not None
                        else None
                    )
                    magasin.append(
                        LappMagasin(
                            magasin_id=f"magasin_{spec.namn}",
                            polygon=geom.polygon,
                            volym_m3=val * geom.area_m2,
                            botten_rh2000=botten,
                            markslag=geom.markslag if geom.markslag is not None else 4,
                            osakerhet_m=geom.osakerhet_m,
                        )
                    )
            elif spec.roll == "hardgjord_andel":
                geom = mall.geometri_for(spec)
                markslag_perm = geom.markslag_genomslapplig
                markslag_hard = geom.markslag if geom.markslag is not None else 1
                perm_poly, hard_poly = _dela_polygon_ost_bisektion(geom.polygon, val)
                for idx, poly_coords in enumerate(perm_poly):
                    markslag_andringar.append(
                        LappMarkslag(
                            omrade_id=f"markslag_{spec.namn}_genomslapplig_{idx}",
                            polygon=poly_coords,
                            markslag=markslag_perm,
                        )
                    )
                for idx, poly_coords in enumerate(hard_poly):
                    markslag_andringar.append(
                        LappMarkslag(
                            omrade_id=f"markslag_{spec.namn}_hardgjord_{idx}",
                            polygon=poly_coords,
                            markslag=markslag_hard,
                        )
                    )
            elif spec.roll == "klimatfaktor":
                eff_kf = val
            elif spec.roll == "regn_varaktighet_min":
                eff_var_min = val

        lapp = ProjektLapp(
            kontrakt=KONTRAKT_K3,
            lapp_id=f"{mall.mall_id}_{punkt_sha[:16]}",
            bas_recept=(eff_bas_sha,),
            hojdytor=tuple(hojdytor),
            magasin=tuple(magasin),
            markslag_andringar=tuple(markslag_andringar),
            beskrivning=f"Surrogatpunkt {punkt_sha}",
            brytlinjer_nya=tuple(brytlinjer_nya),
        )
    except LappFel as exc:
        raise SurrogatFel(f"Kunde inte bygga ProjektLapp: {exc}") from exc

    if mall.aterkomsttid_ar is not None:
        try:
            intens_mm_h = dahlstrom_2010_intensitet_mm_h(
                eff_var_min,
                mall.aterkomsttid_ar,
                klimatfaktor=eff_kf,
            )
        except RegnFel as exc:
            raise SurrogatFel(f"Ogiltiga regnparametrar för Dahlström (2010): {exc}") from exc
        eff_regn_mm = intens_mm_h * (eff_var_min / 60.0)
    else:
        eff_regn_mm = mall.bas_regn_mm * (eff_kf / mall.bas_klimatfaktor)
        intens_mm_h = eff_regn_mm / (eff_var_min / 60.0)

    varaktighet_s = eff_var_min * 60.0
    slut_s = varaktighet_s + mall.efterrinning_s
    regn_parametrar: dict[str, float] = {
        "regn_mm": _normalisera_flyttal(eff_regn_mm),
        "klimatfaktor": _normalisera_flyttal(eff_kf),
        "varaktighet_min": _normalisera_flyttal(eff_var_min),
        "varaktighet_s": _normalisera_flyttal(varaktighet_s),
        "regn_mm_h": _normalisera_flyttal(intens_mm_h),
        "regn_tid_slut_s": _normalisera_flyttal(slut_s),
        "slut_tid_s": _normalisera_flyttal(slut_s),
    }
    return lapp, regn_parametrar
