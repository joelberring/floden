"""Datatyper, validering och K3/v1-I/O för projektlappar (T04)."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from gemensamt.hash import sha256_bytes
from gemensamt.konfig import KonfigFel, las_konfig

KONTRAKT_K3 = "K3/v1"
GILTIGA_OPERATIONSTYPER: frozenset[str] = frozenset(
    {"hojdyta", "byggnad", "gata", "magasin", "markslag"}
)
GILTIGA_MARKSLAG: frozenset[int] = frozenset(range(10))
GILTIGA_KOORDINATORDNINGAR: frozenset[str] = frozenset({"NEZ", "ENZ"})


class LappFel(Exception):
    """Fel vid validering, inläsning, tillämpning eller omräkning av projektlapp."""


def _validera_andlig(varde: Any, namn: str, *, minst: float | None = None) -> float:
    if isinstance(varde, bool | np.bool_ | str | bytes):
        raise LappFel(f"Fältet '{namn}' måste vara ett ändligt tal, fick {varde!r}.")
    try:
        tal = float(varde)
    except (TypeError, ValueError, OverflowError) as exc:
        raise LappFel(f"Fältet '{namn}' måste vara ändligt, fick {varde!r}.") from exc
    if not math.isfinite(tal):
        raise LappFel(f"Fältet '{namn}' måste vara ändligt, fick {varde!r}.")
    if minst is not None and tal < minst:
        raise LappFel(f"Fältet '{namn}' måste vara >= {minst}, fick {tal}.")
    return tal


def _validera_markslag(varde: Any, namn: str) -> int:
    if isinstance(varde, bool | np.bool_):
        raise LappFel(f"Ogiltigt {namn}: {varde!r} (måste vara 0..9).")
    if isinstance(varde, int | np.integer) or (
        isinstance(varde, float | np.floating)
        and math.isfinite(float(varde))
        and float(varde).is_integer()
    ):
        kod = int(varde)
    else:
        raise LappFel(f"Ogiltigt {namn}: {varde!r} (måste vara 0..9).")
    if kod not in GILTIGA_MARKSLAG:
        raise LappFel(f"Ogiltigt {namn}: {varde!r} (måste vara 0..9).")
    return kod


def _validera_punkt(punkt: Any, sammanhang: str) -> tuple[float, float]:
    if isinstance(punkt, Mapping | str | bytes) or not isinstance(punkt, Sequence | np.ndarray):
        raise LappFel(f"{sammanhang} måste ha exakt 2 koordinater (E, N).")
    if isinstance(punkt, np.ndarray) and punkt.ndim != 1:
        raise LappFel(f"{sammanhang} måste ha exakt 2 koordinater (E, N).")
    if len(punkt) != 2:
        raise LappFel(f"{sammanhang} måste ha exakt 2 koordinater (E, N), fick {len(punkt)}.")
    e = _validera_andlig(punkt[0], f"{sammanhang}.E")
    n = _validera_andlig(punkt[1], f"{sammanhang}.N")
    return (e, n)


def _validera_punkter(
    punkter: Any,
    minst_antal: int,
    sammanhang: str,
) -> tuple[tuple[float, float], ...]:
    if isinstance(punkter, Mapping | str | bytes) or not isinstance(punkter, Sequence | np.ndarray):
        raise LappFel(f"{sammanhang} måste vara en sekvens av punkter.")
    if isinstance(punkter, np.ndarray) and punkter.ndim != 2:
        raise LappFel(f"{sammanhang} måste vara en sekvens av punkter.")
    if len(punkter) < minst_antal:
        raise LappFel(
            f"{sammanhang} måste ha minst {minst_antal} punkter, fick {len(punkter)}."
        )
    return tuple(_validera_punkt(p, f"{sammanhang}[{idx}]") for idx, p in enumerate(punkter))


@dataclass(frozen=True)
class Gatusektion:
    """Parametrisk gatusektion enligt `config.toml` under `[sektioner]` (K3/v1)."""

    namn: str
    total_bredd_m: float
    korbana_bredd_m: float
    gangbana_bredd_m: float
    kantsten_hojd_m: float
    tvarfall_korbana_andel: float
    tvarfall_gangbana_andel: float
    brunnsavstand_m: float

    def __post_init__(self) -> None:
        if not isinstance(self.namn, str) or not self.namn.strip():
            raise LappFel("Gatusektion.namn måste vara en icke-tom sträng.")
        total = _validera_andlig(self.total_bredd_m, "total_bredd_m", minst=0.0)
        korbana = _validera_andlig(self.korbana_bredd_m, "korbana_bredd_m", minst=0.0)
        gangbana = _validera_andlig(self.gangbana_bredd_m, "gangbana_bredd_m", minst=0.0)
        kantsten = _validera_andlig(self.kantsten_hojd_m, "kantsten_hojd_m", minst=0.0)
        tv_kor = _validera_andlig(
            self.tvarfall_korbana_andel, "tvarfall_korbana_andel", minst=0.0
        )
        tv_gang = _validera_andlig(
            self.tvarfall_gangbana_andel, "tvarfall_gangbana_andel", minst=0.0
        )
        brunn = _validera_andlig(self.brunnsavstand_m, "brunnsavstand_m", minst=0.0)

        if total <= 0.0:
            raise LappFel(f"total_bredd_m måste vara > 0, fick {total}.")
        if korbana <= 0.0:
            raise LappFel(f"korbana_bredd_m måste vara > 0, fick {korbana}.")
        if korbana > total + 1e-9:
            raise LappFel(
                f"korbana_bredd_m ({korbana}) får inte överstiga total_bredd_m ({total})."
            )
        if korbana + 2.0 * gangbana > total + 1e-6:
            raise LappFel(
                f"korbana_bredd_m ({korbana}) + 2 * gangbana_bredd_m ({gangbana}) "
                f"överstiger total_bredd_m ({total})."
            )

        object.__setattr__(self, "total_bredd_m", total)
        object.__setattr__(self, "korbana_bredd_m", korbana)
        object.__setattr__(self, "gangbana_bredd_m", gangbana)
        object.__setattr__(self, "kantsten_hojd_m", kantsten)
        object.__setattr__(self, "tvarfall_korbana_andel", tv_kor)
        object.__setattr__(self, "tvarfall_gangbana_andel", tv_gang)
        object.__setattr__(self, "brunnsavstand_m", brunn)

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar gatusektionen till ett JSON-kompatibelt lexikon."""
        return {
            "namn": self.namn,
            "total_bredd_m": self.total_bredd_m,
            "korbana_bredd_m": self.korbana_bredd_m,
            "gangbana_bredd_m": self.gangbana_bredd_m,
            "kantsten_hojd_m": self.kantsten_hojd_m,
            "tvarfall_korbana_andel": self.tvarfall_korbana_andel,
            "tvarfall_gangbana_andel": self.tvarfall_gangbana_andel,
            "brunnsavstand_m": self.brunnsavstand_m,
        }


@dataclass(frozen=True)
class LappOperation:
    """En deklarerad operation i `lapp.json` enligt kontrakt K3/v1."""

    typ: str
    lager: str
    entre_rh2000: str | None = None
    sektion: str | None = None
    volym_m3: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.typ, str) or self.typ not in GILTIGA_OPERATIONSTYPER:
            tillatna = ", ".join(sorted(GILTIGA_OPERATIONSTYPER))
            raise LappFel(f"Ogiltig operationstyp '{self.typ}'. Giltiga: {tillatna}.")
        if not isinstance(self.lager, str) or not self.lager.strip():
            raise LappFel("LappOperation.lager måste vara en icke-tom sträng.")
        if self.entre_rh2000 is not None and not isinstance(self.entre_rh2000, str):
            raise LappFel("LappOperation.entre_rh2000 måste vara en sträng eller null.")
        if self.sektion is not None and not isinstance(self.sektion, str):
            raise LappFel("LappOperation.sektion måste vara en sträng eller null.")
        if self.volym_m3 is not None and not isinstance(self.volym_m3, str):
            raise LappFel("LappOperation.volym_m3 måste vara en sträng eller null.")

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar operationen i K3/v1-format."""
        ut: dict[str, Any] = {"typ": self.typ, "lager": self.lager}
        if self.entre_rh2000 is not None:
            ut["entre_rh2000"] = self.entre_rh2000
        if self.sektion is not None:
            ut["sektion"] = self.sektion
        if self.volym_m3 is not None:
            ut["volym_m3"] = self.volym_m3
        return ut

    @classmethod
    def fran_dict(cls, data: Any) -> LappOperation:
        """Läser och validerar en `LappOperation` från ett JSON-objekt."""
        if not isinstance(data, Mapping):
            raise LappFel("LappOperation måste vara ett JSON-objekt.")
        for falt in ("typ", "lager"):
            if falt not in data or not isinstance(data[falt], str):
                raise LappFel(f"LappOperation saknar strängfält '{falt}'.")
        entre = data.get("entre_rh2000")
        sektion = data.get("sektion")
        volym = data.get("volym_m3")
        if entre is not None and not isinstance(entre, str):
            raise LappFel("LappOperation.entre_rh2000 måste vara en sträng eller null.")
        if sektion is not None and not isinstance(sektion, str):
            raise LappFel("LappOperation.sektion måste vara en sträng eller null.")
        if volym is not None and not isinstance(volym, str):
            raise LappFel("LappOperation.volym_m3 måste vara en sträng eller null.")
        return cls(
            typ=data["typ"],
            lager=data["lager"],
            entre_rh2000=entre,
            sektion=sektion,
            volym_m3=volym,
        )


def _punkt3(p: Any, sammanhang: str) -> list[float]:
    if isinstance(p, Mapping | str | bytes) or not isinstance(p, Sequence | np.ndarray):
        raise LappFel(f"{sammanhang} måste vara [E, N, z] (tre tal).")
    if isinstance(p, np.ndarray) and p.ndim != 1:
        raise LappFel(f"{sammanhang} måste vara [E, N, z] (tre tal).")
    if len(p) != 3:
        raise LappFel(f"{sammanhang} måste vara [E, N, z] (tre tal).")
    return [_validera_andlig(v, f"{sammanhang}[{i}]") for i, v in enumerate(p)]


def _linje3(rader: Any, sammanhang: str) -> list[list[float]]:
    if isinstance(rader, Mapping | str | bytes) or not isinstance(rader, Sequence | np.ndarray):
        raise LappFel(f"{sammanhang} måste vara en lista med minst två punkter [E, N, z].")
    if isinstance(rader, np.ndarray) and rader.ndim != 2:
        raise LappFel(f"{sammanhang} måste vara en lista med minst två punkter [E, N, z].")
    if len(rader) < 2:
        raise LappFel(f"{sammanhang} måste vara en lista med minst två punkter [E, N, z].")
    return [_punkt3(p, f"{sammanhang}[{i}]") for i, p in enumerate(rader)]


LUTNING_FORMER: tuple[str, ...] = ("punkter", "a+b", "punkt+fall", "hojdlinje_a+hojdlinje_b")


def normalisera_lutning(raw: Any, sammanhang: str = "lutning") -> dict[str, Any]:
    """Validerar och normaliserar en lutande yta (K3 `HojdYta.lutning`, K9 `markhojd.lutning`).

    Fyra former (exakt en får anges), alla i EPSG:3011 och m RH 2000:

    - `{"punkter": [[E, N, z], ...]}` (minst tre, inte på en rak linje): plan i minsta kvadrat.
    - `{"a": [E, N, z], "b": [E, N, z]}`: plan som faller (stiger) från a till b, utan tvärfall.
    - `{"punkt": [E, N, z], "fall": 0.02, "riktning_grader": 190}`: plan genom punkten; `fall`
      är lutningen (m/m, kan vara negativ) nedåt i riktningen `riktning_grader` (azimut medurs
      från norr, 0 = norrut; förval 0).
    - `{"hojdlinje_a": [[E, N, z], ...], "hojdlinje_b": [[E, N, z], ...]}`: två höjdlinjer
      (polylinjer med z per punkt); ytan interpoleras linjärt mellan dem efter avståndet till
      respektive linje.
    """
    if not isinstance(raw, Mapping):
        raise LappFel(f"{sammanhang} måste vara ett JSON-objekt.")
    nycklar = set(raw)
    if not all(isinstance(k, str) for k in nycklar):
        raise LappFel(
            f"{sammanhang} måste vara exakt en av formerna {', '.join(LUTNING_FORMER)} "
            f"(fick nycklarna {sorted(str(k) for k in nycklar)})."
        )
    former = {
        "punkter": {"punkter"},
        "a+b": {"a", "b"},
        "punkt+fall": {"punkt", "fall", "riktning_grader"},
        "hojdlinje_a+hojdlinje_b": {"hojdlinje_a", "hojdlinje_b"},
    }
    obligatoriska = {
        "punkter": {"punkter"},
        "a+b": {"a", "b"},
        "punkt+fall": {"punkt", "fall"},
        "hojdlinje_a+hojdlinje_b": {"hojdlinje_a", "hojdlinje_b"},
    }
    traffar = [f for f, ob in obligatoriska.items() if ob <= nycklar]
    if len(traffar) != 1 or not nycklar <= former[traffar[0]]:
        raise LappFel(
            f"{sammanhang} måste vara exakt en av formerna {', '.join(LUTNING_FORMER)} "
            f"(fick nycklarna {sorted(str(k) for k in nycklar)})."
        )
    form = traffar[0]
    if form == "punkter":
        pk = raw["punkter"]
        if (
            isinstance(pk, Mapping | str | bytes)
            or not isinstance(pk, Sequence | np.ndarray)
            or (isinstance(pk, np.ndarray) and pk.ndim != 2)
            or len(pk) < 3
        ):
            raise LappFel(f"{sammanhang}.punkter måste vara minst tre punkter [E, N, z].")
        punkter = [_punkt3(p, f"{sammanhang}.punkter[{i}]") for i, p in enumerate(pk)]
        xs = [p[0] for p in punkter]
        ys = [p[1] for p in punkter]
        x_mid = 0.5 * min(xs) + 0.5 * max(xs)
        y_mid = 0.5 * min(ys) + 0.5 * max(ys)
        xy = np.column_stack(
            [
                np.asarray(xs, dtype=np.float64) - x_mid,
                np.asarray(ys, dtype=np.float64) - y_mid,
            ]
        )
        if not np.all(np.isfinite(xy)):
            raise LappFel(f"{sammanhang}.punkter har koordinater utanför beräkningsbart intervall.")
        scale = float(np.max(np.abs(xy)))
        if scale == 0.0:
            raise LappFel(f"{sammanhang}.punkter ligger på en rak linje; ytan är inte bestämd.")
        if scale > 1e150:
            xy_check = xy / scale
            tol = 1e-12
        else:
            xy_check = xy
            tol = 1e-6
        try:
            rank = int(np.linalg.matrix_rank(xy_check, tol=tol))
        except (np.linalg.LinAlgError, ValueError, FloatingPointError) as exc:
            raise LappFel(
                f"{sammanhang}.punkter ligger på en rak linje; ytan är inte bestämd."
            ) from exc
        if rank < 2:
            raise LappFel(f"{sammanhang}.punkter ligger på en rak linje; ytan är inte bestämd.")
        return {"punkter": punkter}
    if form == "a+b":
        a = _punkt3(raw["a"], f"{sammanhang}.a")
        b = _punkt3(raw["b"], f"{sammanhang}.b")
        if math.hypot(b[0] - a[0], b[1] - a[1]) <= 1e-9:
            raise LappFel(f"{sammanhang}: a och b har samma läge (E, N); riktningen är obestämd.")
        return {"a": a, "b": b}
    if form == "punkt+fall":
        punkt = _punkt3(raw["punkt"], f"{sammanhang}.punkt")
        fall = _validera_andlig(raw["fall"], f"{sammanhang}.fall")
        rikt = _validera_andlig(raw.get("riktning_grader", 0.0), f"{sammanhang}.riktning_grader")
        return {"punkt": punkt, "fall": fall, "riktning_grader": rikt}
    la = _linje3(raw["hojdlinje_a"], f"{sammanhang}.hojdlinje_a")
    lb = _linje3(raw["hojdlinje_b"], f"{sammanhang}.hojdlinje_b")
    return {"hojdlinje_a": la, "hojdlinje_b": lb}


@dataclass(frozen=True)
class HojdYta:
    """En ny markyta i projektlappen: plan, lutande yta, delta mot basen eller LandXML-TIN.

    Höjden anges med exakt ett av `hojd_rh2000` (plan), `lutning` (lutande yta, se
    `normalisera_lutning`), `delta_m` (basens höjd plus delta) eller `landxml` (TIN). De tre
    senare nya fälten är additiva (R4): en yta utan `lutning`, `delta_m` och slänt läses och
    räknas exakt som tidigare (hård kant, cellcentrum i polygonen).

    Släntfälten ger en övergångszon utanför polygonen ned (eller upp) till befintlig mark:
    `slant_forhallande` n (1:n; zonens bredd W = |Δ| · n där Δ är nivåskillnaden mot basen vid
    kanten) eller `slant_bredd_m` (fast bredd), och valfritt `slant_markslag` (förval 4, gräs).
    """

    yta_id: str
    polygon: tuple[tuple[float, float], ...] = ()
    hojd_rh2000: float | None = None
    landxml: str | None = None
    koordinat_ordning: str = "NEZ"
    osakerhet_m: float = 0.05
    markslag: int | None = None
    lutning: Mapping[str, Any] | None = field(default=None, hash=False)
    delta_m: float | None = None
    slant_forhallande: float | None = None
    slant_bredd_m: float | None = None
    slant_markslag: int | None = None
    terrang: Mapping[str, Any] | None = field(default=None, hash=False)
    """Inbäddat höjdraster (`lapp.hojdraster`, `floden-hojdraster/v1`): bearbetad terräng."""

    def __post_init__(self) -> None:
        if not isinstance(self.yta_id, str) or not self.yta_id.strip():
            raise LappFel("HojdYta.yta_id måste vara en icke-tom sträng.")
        osak = _validera_andlig(self.osakerhet_m, "osakerhet_m", minst=0.0)
        object.__setattr__(self, "osakerhet_m", osak)

        if not isinstance(self.koordinat_ordning, str):
            raise LappFel(
                f"Ogiltig koordinat_ordning '{self.koordinat_ordning}'. "
                f"Giltiga: {sorted(GILTIGA_KOORDINATORDNINGAR)}."
            )
        ordning = self.koordinat_ordning.strip().upper()
        if ordning not in GILTIGA_KOORDINATORDNINGAR:
            raise LappFel(
                f"Ogiltig koordinat_ordning '{self.koordinat_ordning}'. "
                f"Giltiga: {sorted(GILTIGA_KOORDINATORDNINGAR)}."
            )
        object.__setattr__(self, "koordinat_ordning", ordning)

        if self.markslag is not None:
            object.__setattr__(
                self, "markslag", _validera_markslag(self.markslag, "markslag i HojdYta")
            )

        if self.landxml is not None and not isinstance(self.landxml, str):
            raise LappFel("HojdYta.landxml måste vara en sträng eller null.")
        if isinstance(self.polygon, Mapping | str | bytes) or not isinstance(
            self.polygon, Sequence | np.ndarray
        ):
            raise LappFel(f"HojdYta '{self.yta_id}'.polygon måste vara en sekvens av punkter.")
        har_landxml = isinstance(self.landxml, str) and bool(self.landxml.strip())
        har_polygon = len(self.polygon) > 0
        if not har_landxml and not har_polygon:
            raise LappFel(f"HojdYta '{self.yta_id}' måste ange antingen polygon eller landxml.")
        if har_polygon:
            rensad = _validera_punkter(self.polygon, 3, f"HojdYta '{self.yta_id}'.polygon")
            object.__setattr__(self, "polygon", rensad)
        har_slant = (
            self.slant_forhallande is not None
            or self.slant_bredd_m is not None
            or self.slant_markslag is not None
        )
        nya = [
            n
            for n, v in (
                ("lutning", self.lutning),
                ("delta_m", self.delta_m),
                ("terrang", self.terrang),
            )
            if v is not None
        ]
        if har_landxml and (nya or har_slant):
            raise LappFel(
                f"HojdYta '{self.yta_id}': lutning, delta_m, terrang och slänt kan inte "
                "kombineras med landxml."
            )
        givna = [
            n
            for n, v in (
                ("hojd_rh2000", self.hojd_rh2000),
                ("lutning", self.lutning),
                ("delta_m", self.delta_m),
                ("terrang", self.terrang),
            )
            if v is not None
        ]
        if not har_landxml and not givna:
            raise LappFel(
                f"HojdYta '{self.yta_id}' med polygon utan landxml måste ange hojd_rh2000, "
                "lutning, delta_m eller terrang."
            )
        if not har_landxml and len(givna) > 1:
            raise LappFel(
                f"HojdYta '{self.yta_id}': ange exakt en av hojd_rh2000, lutning, delta_m och "
                f"terrang (fick {', '.join(givna)})."
            )
        if self.terrang is not None:
            from lapp.hojdraster import avkoda_hojdraster  # noqa: PLC0415

            if not har_polygon:
                raise LappFel(f"HojdYta '{self.yta_id}': terrang kräver en polygon.")
            avkoda_hojdraster(self.terrang)
            if har_slant:
                raise LappFel(
                    f"HojdYta '{self.yta_id}': terrang har egen skarv (terrang.skarv_m); "
                    "slänt kan inte kombineras med den."
                )
            skarv = self.terrang.get("skarv_m", 0.0)
            if (
                isinstance(skarv, bool)
                or not isinstance(skarv, int | float)
                or not math.isfinite(skarv)
                or not 0.0 <= skarv <= 200.0
            ):
                raise LappFel(f"HojdYta '{self.yta_id}': terrang.skarv_m måste vara 0–200 m.")
            object.__setattr__(self, "terrang", dict(self.terrang))
        if self.hojd_rh2000 is not None:
            object.__setattr__(
                self, "hojd_rh2000", _validera_andlig(self.hojd_rh2000, "hojd_rh2000")
            )
        if self.lutning is not None:
            object.__setattr__(
                self,
                "lutning",
                normalisera_lutning(self.lutning, f"HojdYta '{self.yta_id}'.lutning"),
            )
        if self.delta_m is not None:
            object.__setattr__(self, "delta_m", _validera_andlig(self.delta_m, "delta_m"))
        if self.slant_forhallande is not None and self.slant_bredd_m is not None:
            raise LappFel(
                f"HojdYta '{self.yta_id}': ange slant_forhallande eller slant_bredd_m, inte båda."
            )
        if self.slant_forhallande is not None:
            fh = _validera_andlig(self.slant_forhallande, "slant_forhallande")
            if fh <= 0.0:
                raise LappFel(f"slant_forhallande måste vara > 0 (1:n, n > 0), fick {fh}.")
            object.__setattr__(self, "slant_forhallande", fh)
        if self.slant_bredd_m is not None:
            bm = _validera_andlig(self.slant_bredd_m, "slant_bredd_m")
            if bm <= 0.0:
                raise LappFel(f"slant_bredd_m måste vara > 0, fick {bm}.")
            object.__setattr__(self, "slant_bredd_m", bm)
        if self.slant_markslag is not None:
            if self.slant_forhallande is None and self.slant_bredd_m is None:
                raise LappFel("slant_markslag kräver slant_forhallande eller slant_bredd_m.")
            object.__setattr__(
                self,
                "slant_markslag",
                _validera_markslag(self.slant_markslag, "slant_markslag"),
            )

    @property
    def har_nya_falt(self) -> bool:
        """True om ytan använder något av R4-fälten (lutning, delta_m, slänt) eller terrang."""
        return (
            self.lutning is not None
            or self.delta_m is not None
            or self.terrang is not None
            or self.slant_forhallande is not None
            or self.slant_bredd_m is not None
        )

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar höjdytan till JSON-kompatibelt lexikon."""
        ut: dict[str, Any] = {
            "yta_id": self.yta_id,
            "polygon": [[p[0], p[1]] for p in self.polygon],
            "hojd_rh2000": self.hojd_rh2000,
            "landxml": self.landxml,
            "koordinat_ordning": self.koordinat_ordning,
            "osakerhet_m": self.osakerhet_m,
            "markslag": self.markslag,
        }
        # R4: nya fält skrivs bara när de används, så att äldre lappar får oförändrad hash.
        for namn in (
            "lutning",
            "delta_m",
            "slant_forhallande",
            "slant_bredd_m",
            "slant_markslag",
            "terrang",
        ):
            varde = getattr(self, namn)
            if varde is not None:
                ut[namn] = varde
        return ut

    @classmethod
    def fran_dict(cls, data: Any) -> HojdYta:
        """Läser en `HojdYta` från JSON-objekt."""
        if not isinstance(data, Mapping):
            raise LappFel("HojdYta måste vara ett JSON-objekt.")
        raw_yta_id = data.get("yta_id", "")
        if not isinstance(raw_yta_id, str):
            raise LappFel("HojdYta.yta_id måste vara en sträng.")
        raw_landxml = data.get("landxml")
        if raw_landxml is not None and not isinstance(raw_landxml, str):
            raise LappFel("HojdYta.landxml måste vara en sträng eller null.")
        raw_ord = data.get("koordinat_ordning", "NEZ")
        if not isinstance(raw_ord, str):
            raise LappFel("HojdYta.koordinat_ordning måste vara en sträng.")
        raw_poly = data.get("polygon", [])
        if not isinstance(raw_poly, list):
            raise LappFel("HojdYta.polygon måste vara en lista.")
        poly = tuple(_validera_punkt(p, "HojdYta.polygon") for p in raw_poly)
        hojd = data.get("hojd_rh2000")
        slag = data.get("markslag")
        nya: dict[str, Any] = {}
        if data.get("lutning") is not None:
            nya["lutning"] = data["lutning"]
        if data.get("terrang") is not None:
            if not isinstance(data["terrang"], Mapping):
                raise LappFel("HojdYta.terrang måste vara ett JSON-objekt.")
            nya["terrang"] = data["terrang"]
        for namn in ("delta_m", "slant_forhallande", "slant_bredd_m"):
            if data.get(namn) is not None:
                nya[namn] = _validera_andlig(data[namn], f"HojdYta.{namn}")
        if data.get("slant_markslag") is not None:
            nya["slant_markslag"] = _validera_markslag(
                data["slant_markslag"], "HojdYta.slant_markslag"
            )
        return cls(
            yta_id=raw_yta_id,
            polygon=poly,
            hojd_rh2000=_validera_andlig(hojd, "HojdYta.hojd_rh2000") if hojd is not None else None,
            landxml=raw_landxml,
            koordinat_ordning=raw_ord,
            osakerhet_m=_validera_andlig(data.get("osakerhet_m", 0.05), "HojdYta.osakerhet_m"),
            markslag=_validera_markslag(slag, "HojdYta.markslag") if slag is not None else None,
            **nya,
        )


@dataclass(frozen=True)
class LappByggnad:
    """En planerad byggnad i projektlappen med entréhöjd (`entre_rh2000`) och entrépunkt."""

    byggnad_id: str
    polygon: tuple[tuple[float, float], ...]
    entre_rh2000: float
    entre_punkt: tuple[float, float]
    hinderhojd_m: float = 10.0
    tak_rh2000: float | None = None
    gransdjup_m: float = 0.10

    def __post_init__(self) -> None:
        if not isinstance(self.byggnad_id, str) or not self.byggnad_id.strip():
            raise LappFel("LappByggnad.byggnad_id måste vara en icke-tom sträng.")
        rensad_poly = _validera_punkter(
            self.polygon, 3, f"LappByggnad '{self.byggnad_id}'.polygon"
        )
        entre_z = _validera_andlig(self.entre_rh2000, "entre_rh2000")
        entre_p = _validera_punkt(self.entre_punkt, f"LappByggnad '{self.byggnad_id}'.entre_punkt")
        hinder = _validera_andlig(self.hinderhojd_m, "hinderhojd_m", minst=0.0)
        grans = _validera_andlig(self.gransdjup_m, "gransdjup_m", minst=0.0)
        if grans <= 0.0:
            raise LappFel(f"gransdjup_m måste vara > 0, fick {grans}.")
        tak = (
            _validera_andlig(self.tak_rh2000, "tak_rh2000")
            if self.tak_rh2000 is not None
            else None
        )

        object.__setattr__(self, "polygon", rensad_poly)
        object.__setattr__(self, "entre_rh2000", entre_z)
        object.__setattr__(self, "entre_punkt", entre_p)
        object.__setattr__(self, "hinderhojd_m", hinder)
        object.__setattr__(self, "tak_rh2000", tak)
        object.__setattr__(self, "gransdjup_m", grans)

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar byggnaden till JSON-kompatibelt lexikon."""
        return {
            "byggnad_id": self.byggnad_id,
            "polygon": [[p[0], p[1]] for p in self.polygon],
            "entre_rh2000": self.entre_rh2000,
            "entre_punkt": [self.entre_punkt[0], self.entre_punkt[1]],
            "hinderhojd_m": self.hinderhojd_m,
            "tak_rh2000": self.tak_rh2000,
            "gransdjup_m": self.gransdjup_m,
        }

    @classmethod
    def fran_dict(cls, data: Any) -> LappByggnad:
        """Läser en `LappByggnad` från JSON-objekt."""
        if not isinstance(data, Mapping):
            raise LappFel("LappByggnad måste vara ett JSON-objekt.")
        for falt in ("byggnad_id", "polygon", "entre_rh2000", "entre_punkt"):
            if falt not in data:
                raise LappFel(f"LappByggnad saknar obligatoriskt fält '{falt}'.")
        if not isinstance(data["byggnad_id"], str):
            raise LappFel("LappByggnad.byggnad_id måste vara en sträng.")
        tak = data.get("tak_rh2000")
        return cls(
            byggnad_id=data["byggnad_id"],
            polygon=_validera_punkter(data["polygon"], 3, "LappByggnad.polygon"),
            entre_rh2000=_validera_andlig(data["entre_rh2000"], "LappByggnad.entre_rh2000"),
            entre_punkt=_validera_punkt(data["entre_punkt"], "LappByggnad.entre_punkt"),
            hinderhojd_m=_validera_andlig(
                data.get("hinderhojd_m", 10.0), "LappByggnad.hinderhojd_m"
            ),
            tak_rh2000=(
                _validera_andlig(tak, "LappByggnad.tak_rh2000") if tak is not None else None
            ),
            gransdjup_m=_validera_andlig(
                data.get("gransdjup_m", 0.10), "LappByggnad.gransdjup_m"
            ),
        )


@dataclass(frozen=True)
class LappGata:
    """En parametrisk gata i projektlappen: mittlinje + gatusektion + valfri höjdprofil."""

    gata_id: str
    mittlinje: tuple[tuple[float, float], ...]
    sektion: str
    profil_rh2000: tuple[float, ...] | None = None
    markslag_korbana: int = 1
    markslag_gangbana: int = 1
    osakerhet_m: float = 0.02

    def __post_init__(self) -> None:
        if not isinstance(self.gata_id, str) or not self.gata_id.strip():
            raise LappFel("LappGata.gata_id måste vara en icke-tom sträng.")
        if not isinstance(self.sektion, str) or not self.sektion.strip():
            raise LappFel("LappGata.sektion måste vara en icke-tom sträng.")
        rensad = _validera_punkter(self.mittlinje, 2, f"LappGata '{self.gata_id}'.mittlinje")
        object.__setattr__(self, "mittlinje", rensad)

        if self.profil_rh2000 is not None:
            if isinstance(self.profil_rh2000, Mapping | str | bytes) or not isinstance(
                self.profil_rh2000, Sequence | np.ndarray
            ):
                raise LappFel(
                    f"LappGata '{self.gata_id}'.profil_rh2000 måste vara en sekvens av tal."
                )
            if len(self.profil_rh2000) != len(rensad):
                raise LappFel(
                    f"LappGata '{self.gata_id}'.profil_rh2000 måste ha samma längd som "
                    f"mittlinje ({len(rensad)}), fick {len(self.profil_rh2000)}."
                )
            rensad_prof = tuple(
                _validera_andlig(z, f"profil_rh2000[{i}]")
                for i, z in enumerate(self.profil_rh2000)
            )
            object.__setattr__(self, "profil_rh2000", rensad_prof)

        object.__setattr__(
            self,
            "markslag_korbana",
            _validera_markslag(self.markslag_korbana, "markslag_korbana"),
        )
        object.__setattr__(
            self,
            "markslag_gangbana",
            _validera_markslag(self.markslag_gangbana, "markslag_gangbana"),
        )
        object.__setattr__(
            self, "osakerhet_m", _validera_andlig(self.osakerhet_m, "osakerhet_m", minst=0.0)
        )

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar gatan till JSON-kompatibelt lexikon."""
        return {
            "gata_id": self.gata_id,
            "mittlinje": [[p[0], p[1]] for p in self.mittlinje],
            "sektion": self.sektion,
            "profil_rh2000": list(self.profil_rh2000) if self.profil_rh2000 is not None else None,
            "markslag_korbana": self.markslag_korbana,
            "markslag_gangbana": self.markslag_gangbana,
            "osakerhet_m": self.osakerhet_m,
        }

    @classmethod
    def fran_dict(cls, data: Any) -> LappGata:
        """Läser en `LappGata` från JSON-objekt."""
        if not isinstance(data, Mapping):
            raise LappFel("LappGata måste vara ett JSON-objekt.")
        for falt in ("gata_id", "mittlinje", "sektion"):
            if falt not in data:
                raise LappFel(f"LappGata saknar obligatoriskt fält '{falt}'.")
        if not isinstance(data["gata_id"], str):
            raise LappFel("LappGata.gata_id måste vara en sträng.")
        if not isinstance(data["sektion"], str):
            raise LappFel("LappGata.sektion måste vara en sträng.")
        raw_prof = data.get("profil_rh2000")
        if raw_prof is not None:
            if isinstance(raw_prof, Mapping | str | bytes) or not isinstance(
                raw_prof, Sequence | np.ndarray
            ):
                raise LappFel("LappGata.profil_rh2000 måste vara en lista av tal.")
            prof: tuple[float, ...] | None = tuple(
                _validera_andlig(z, f"LappGata.profil_rh2000[{i}]")
                for i, z in enumerate(raw_prof)
            )
        else:
            prof = None
        return cls(
            gata_id=data["gata_id"],
            mittlinje=_validera_punkter(data["mittlinje"], 2, "LappGata.mittlinje"),
            sektion=data["sektion"],
            profil_rh2000=prof,
            markslag_korbana=_validera_markslag(
                data.get("markslag_korbana", 1), "LappGata.markslag_korbana"
            ),
            markslag_gangbana=_validera_markslag(
                data.get("markslag_gangbana", 1), "LappGata.markslag_gangbana"
            ),
            osakerhet_m=_validera_andlig(data.get("osakerhet_m", 0.02), "LappGata.osakerhet_m"),
        )


@dataclass(frozen=True)
class LappMagasin:
    """Ett fördröjningsmagasin i projektlappen med känd volym (`volym_m3`)."""

    magasin_id: str
    polygon: tuple[tuple[float, float], ...]
    volym_m3: float
    botten_rh2000: float | None = None
    markslag: int = 4
    osakerhet_m: float = 0.03

    def __post_init__(self) -> None:
        if not isinstance(self.magasin_id, str) or not self.magasin_id.strip():
            raise LappFel("LappMagasin.magasin_id måste vara en icke-tom sträng.")
        rensad = _validera_punkter(self.polygon, 3, f"LappMagasin '{self.magasin_id}'.polygon")
        vol = _validera_andlig(self.volym_m3, "volym_m3", minst=0.0)
        botten = (
            _validera_andlig(self.botten_rh2000, "botten_rh2000")
            if self.botten_rh2000 is not None
            else None
        )
        kod = _validera_markslag(self.markslag, "markslag i LappMagasin")
        osak = _validera_andlig(self.osakerhet_m, "osakerhet_m", minst=0.0)

        object.__setattr__(self, "polygon", rensad)
        object.__setattr__(self, "volym_m3", vol)
        object.__setattr__(self, "botten_rh2000", botten)
        object.__setattr__(self, "markslag", kod)
        object.__setattr__(self, "osakerhet_m", osak)

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar magasinet till JSON-kompatibelt lexikon."""
        return {
            "magasin_id": self.magasin_id,
            "polygon": [[p[0], p[1]] for p in self.polygon],
            "volym_m3": self.volym_m3,
            "botten_rh2000": self.botten_rh2000,
            "markslag": self.markslag,
            "osakerhet_m": self.osakerhet_m,
        }

    @classmethod
    def fran_dict(cls, data: Any) -> LappMagasin:
        """Läser ett `LappMagasin` från JSON-objekt."""
        if not isinstance(data, Mapping):
            raise LappFel("LappMagasin måste vara ett JSON-objekt.")
        for falt in ("magasin_id", "polygon", "volym_m3"):
            if falt not in data:
                raise LappFel(f"LappMagasin saknar obligatoriskt fält '{falt}'.")
        if not isinstance(data["magasin_id"], str):
            raise LappFel("LappMagasin.magasin_id måste vara en sträng.")
        botten = data.get("botten_rh2000")
        return cls(
            magasin_id=data["magasin_id"],
            polygon=_validera_punkter(data["polygon"], 3, "LappMagasin.polygon"),
            volym_m3=_validera_andlig(data["volym_m3"], "LappMagasin.volym_m3"),
            botten_rh2000=(
                _validera_andlig(botten, "LappMagasin.botten_rh2000")
                if botten is not None
                else None
            ),
            markslag=_validera_markslag(data.get("markslag", 4), "LappMagasin.markslag"),
            osakerhet_m=_validera_andlig(
                data.get("osakerhet_m", 0.03), "LappMagasin.osakerhet_m"
            ),
        )


@dataclass(frozen=True)
class LappMarkslag:
    """Ändring av markslagskod (0..9) inom en polygon i projektlappen."""

    omrade_id: str
    polygon: tuple[tuple[float, float], ...]
    markslag: int

    def __post_init__(self) -> None:
        if not isinstance(self.omrade_id, str) or not self.omrade_id.strip():
            raise LappFel("LappMarkslag.omrade_id måste vara en icke-tom sträng.")
        rensad = _validera_punkter(self.polygon, 3, f"LappMarkslag '{self.omrade_id}'.polygon")
        kod = _validera_markslag(self.markslag, "markslag")
        object.__setattr__(self, "polygon", rensad)
        object.__setattr__(self, "markslag", kod)

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar markslagsändringen till JSON-kompatibelt lexikon."""
        return {
            "omrade_id": self.omrade_id,
            "polygon": [[p[0], p[1]] for p in self.polygon],
            "markslag": self.markslag,
        }

    @classmethod
    def fran_dict(cls, data: Any) -> LappMarkslag:
        """Läser en `LappMarkslag` från JSON-objekt."""
        if not isinstance(data, Mapping):
            raise LappFel("LappMarkslag måste vara ett JSON-objekt.")
        for falt in ("omrade_id", "polygon", "markslag"):
            if falt not in data:
                raise LappFel(f"LappMarkslag saknar obligatoriskt fält '{falt}'.")
        if not isinstance(data["omrade_id"], str):
            raise LappFel("LappMarkslag.omrade_id måste vara en sträng.")
        return cls(
            omrade_id=data["omrade_id"],
            polygon=_validera_punkter(data["polygon"], 3, "LappMarkslag.polygon"),
            markslag=_validera_markslag(data["markslag"], "LappMarkslag.markslag"),
        )


BRYTLINJE_TYPER_K3: frozenset[str] = frozenset({"kantsten", "mur", "stodmur", "staket", "bankkant"})
OPPNING_TYPER_K3: frozenset[str] = frozenset({"trumma", "port", "passage"})
BORT_TOLERANS_FORVAL_M = 0.5
BORT_TOLERANS_MAX_M = 5.0


@dataclass(frozen=True)
class LappBrytlinje:
    """Ny brytlinje (mur, kantsten, bankkant ...) i projektlappen: K1 `brytlinjer.gpkg` (R3).

    `hojd_m` är höjden över den högre av två grannceller; sänkgrafen läser den som kantbarriär.
    """

    brytlinje_id: str
    koordinater: tuple[tuple[float, float], ...]
    typ: str
    hojd_m: float

    def __post_init__(self) -> None:
        if not isinstance(self.brytlinje_id, str) or not self.brytlinje_id.strip():
            raise LappFel("LappBrytlinje.brytlinje_id måste vara en icke-tom sträng.")
        rensad = _validera_punkter(
            self.koordinater, 2, f"LappBrytlinje '{self.brytlinje_id}'.koordinater"
        )
        if not isinstance(self.typ, str) or self.typ not in BRYTLINJE_TYPER_K3:
            raise LappFel(
                f"Okänd brytlinjetyp '{self.typ}'. "
                f"Tillåtna: {', '.join(sorted(BRYTLINJE_TYPER_K3))}."
            )
        hojd = _validera_andlig(self.hojd_m, "hojd_m")
        if hojd <= 0.0:
            raise LappFel(f"LappBrytlinje '{self.brytlinje_id}': hojd_m måste vara större än 0.")
        object.__setattr__(self, "koordinater", rensad)
        object.__setattr__(self, "hojd_m", hojd)

    def till_dict(self) -> dict[str, Any]:
        return {
            "brytlinje_id": self.brytlinje_id,
            "koordinater": [[p[0], p[1]] for p in self.koordinater],
            "typ": self.typ,
            "hojd_m": self.hojd_m,
        }

    @classmethod
    def fran_dict(cls, data: Any) -> LappBrytlinje:
        if not isinstance(data, Mapping):
            raise LappFel("LappBrytlinje måste vara ett JSON-objekt.")
        for falt in ("brytlinje_id", "koordinater", "typ", "hojd_m"):
            if falt not in data:
                raise LappFel(f"LappBrytlinje saknar obligatoriskt fält '{falt}'.")
        if not isinstance(data["brytlinje_id"], str):
            raise LappFel("LappBrytlinje.brytlinje_id måste vara en sträng.")
        if not isinstance(data["typ"], str):
            raise LappFel("LappBrytlinje.typ måste vara en sträng.")
        return cls(
            brytlinje_id=data["brytlinje_id"],
            koordinater=_validera_punkter(data["koordinater"], 2, "LappBrytlinje.koordinater"),
            typ=data["typ"],
            hojd_m=_validera_andlig(data["hojd_m"], "hojd_m"),
        )


@dataclass(frozen=True)
class LappBrytlinjeBort:
    """Tar bort befintliga brytlinjer längs en given linje (R3, `brytlinje_bort`).

    Delen av en brytlinje i basen som ligger närmare än `tolerans_m` från `koordinater` tas bort
    (resten av linjen finns kvar); `typ` begränsar till en typ. Nya brytlinjer i samma lapp
    berörs inte.
    """

    bort_id: str
    koordinater: tuple[tuple[float, float], ...]
    tolerans_m: float = BORT_TOLERANS_FORVAL_M
    typ: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.bort_id, str) or not self.bort_id.strip():
            raise LappFel("LappBrytlinjeBort.bort_id måste vara en icke-tom sträng.")
        rensad = _validera_punkter(
            self.koordinater, 2, f"LappBrytlinjeBort '{self.bort_id}'.koordinater"
        )
        tol = _validera_andlig(self.tolerans_m, "tolerans_m")
        if not 0.0 < tol <= BORT_TOLERANS_MAX_M:
            raise LappFel(
                f"LappBrytlinjeBort '{self.bort_id}': tolerans_m måste vara större än 0 och högst "
                f"{BORT_TOLERANS_MAX_M:g} m."
            )
        if self.typ is not None and (
            not isinstance(self.typ, str) or self.typ not in BRYTLINJE_TYPER_K3
        ):
            raise LappFel(
                f"Okänd brytlinjetyp '{self.typ}'. "
                f"Tillåtna: {', '.join(sorted(BRYTLINJE_TYPER_K3))}."
            )
        object.__setattr__(self, "koordinater", rensad)
        object.__setattr__(self, "tolerans_m", tol)

    def till_dict(self) -> dict[str, Any]:
        ut: dict[str, Any] = {
            "bort_id": self.bort_id,
            "koordinater": [[p[0], p[1]] for p in self.koordinater],
            "tolerans_m": self.tolerans_m,
        }
        if self.typ is not None:
            ut["typ"] = self.typ
        return ut

    @classmethod
    def fran_dict(cls, data: Any) -> LappBrytlinjeBort:
        if not isinstance(data, Mapping):
            raise LappFel("LappBrytlinjeBort måste vara ett JSON-objekt.")
        for falt in ("bort_id", "koordinater"):
            if falt not in data:
                raise LappFel(f"LappBrytlinjeBort saknar obligatoriskt fält '{falt}'.")
        if not isinstance(data["bort_id"], str):
            raise LappFel("LappBrytlinjeBort.bort_id måste vara en sträng.")
        typ = data.get("typ")
        if typ is not None and not isinstance(typ, str):
            raise LappFel("LappBrytlinjeBort.typ måste vara en sträng eller null.")
        return cls(
            bort_id=data["bort_id"],
            koordinater=_validera_punkter(data["koordinater"], 2, "LappBrytlinjeBort.koordinater"),
            tolerans_m=_validera_andlig(
                data.get("tolerans_m", BORT_TOLERANS_FORVAL_M), "tolerans_m"
            ),
            typ=typ,
        )


@dataclass(frozen=True)
class LappOppning:
    """Ny öppning (trumma, port, passage) i projektlappen: K1 `oppningar.gpkg` (R3).

    Marken längs linjen sänks till `botten_rh2000` (som K1-öppningar) och brytlinjer som korsar
    öppningen klipps bort inom dess bredd, så att vattnet kommer igenom.
    """

    oppning_id: str
    koordinater: tuple[tuple[float, float], ...]
    typ: str
    bredd_m: float
    botten_rh2000: float

    def __post_init__(self) -> None:
        if not isinstance(self.oppning_id, str) or not self.oppning_id.strip():
            raise LappFel("LappOppning.oppning_id måste vara en icke-tom sträng.")
        rensad = _validera_punkter(
            self.koordinater, 2, f"LappOppning '{self.oppning_id}'.koordinater"
        )
        if not isinstance(self.typ, str) or self.typ not in OPPNING_TYPER_K3:
            raise LappFel(
                f"Okänd öppningstyp '{self.typ}'. Tillåtna: {', '.join(sorted(OPPNING_TYPER_K3))}."
            )
        bredd = _validera_andlig(self.bredd_m, "bredd_m")
        if bredd <= 0.0:
            raise LappFel(f"LappOppning '{self.oppning_id}': bredd_m måste vara större än 0.")
        botten = _validera_andlig(self.botten_rh2000, "botten_rh2000")
        object.__setattr__(self, "koordinater", rensad)
        object.__setattr__(self, "bredd_m", bredd)
        object.__setattr__(self, "botten_rh2000", botten)

    def till_dict(self) -> dict[str, Any]:
        return {
            "oppning_id": self.oppning_id,
            "koordinater": [[p[0], p[1]] for p in self.koordinater],
            "typ": self.typ,
            "bredd_m": self.bredd_m,
            "botten_rh2000": self.botten_rh2000,
        }

    @classmethod
    def fran_dict(cls, data: Any) -> LappOppning:
        if not isinstance(data, Mapping):
            raise LappFel("LappOppning måste vara ett JSON-objekt.")
        for falt in ("oppning_id", "koordinater", "typ", "bredd_m", "botten_rh2000"):
            if falt not in data:
                raise LappFel(f"LappOppning saknar obligatoriskt fält '{falt}'.")
        if not isinstance(data["oppning_id"], str):
            raise LappFel("LappOppning.oppning_id måste vara en sträng.")
        if not isinstance(data["typ"], str):
            raise LappFel("LappOppning.typ måste vara en sträng.")
        return cls(
            oppning_id=data["oppning_id"],
            koordinater=_validera_punkter(data["koordinater"], 2, "LappOppning.koordinater"),
            typ=data["typ"],
            bredd_m=_validera_andlig(data["bredd_m"], "bredd_m"),
            botten_rh2000=_validera_andlig(data["botten_rh2000"], "botten_rh2000"),
        )


def _harled_operationer(
    hojdytor: Sequence[HojdYta],
    byggnader: Sequence[LappByggnad],
    gator: Sequence[LappGata],
    magasin: Sequence[LappMagasin],
    markslag_andringar: Sequence[LappMarkslag],
) -> tuple[LappOperation, ...]:
    ops: list[LappOperation] = []
    if hojdytor:
        ops.append(LappOperation(typ="hojdyta", lager="hojdytor"))
    if byggnader:
        ops.append(LappOperation(typ="byggnad", lager="byggnader", entre_rh2000="entre_rh2000"))
    if gator:
        sektion_namn = gator[0].sektion
        ops.append(LappOperation(typ="gata", lager="gator", sektion=sektion_namn))
    if magasin:
        ops.append(LappOperation(typ="magasin", lager="magasin", volym_m3="volym_m3"))
    if markslag_andringar:
        ops.append(LappOperation(typ="markslag", lager="markslag"))
    return tuple(ops)


@dataclass(frozen=True)
class ProjektLapp:
    """Projektlapp enligt kontrakt K3/v1 (`docs/DATAKONTRAKT.md`)."""

    lapp_id: str
    bas_recept: tuple[str, ...]
    operationer: tuple[LappOperation, ...] = field(default_factory=tuple)
    hojdytor: tuple[HojdYta, ...] = field(default_factory=tuple)
    byggnader: tuple[LappByggnad, ...] = field(default_factory=tuple)
    gator: tuple[LappGata, ...] = field(default_factory=tuple)
    magasin: tuple[LappMagasin, ...] = field(default_factory=tuple)
    markslag_andringar: tuple[LappMarkslag, ...] = field(default_factory=tuple)
    kontrakt: str = KONTRAKT_K3
    beskrivning: str = ""
    brytlinjer_nya: tuple[LappBrytlinje, ...] = field(default_factory=tuple)
    """Additivt (R3): nya brytlinjer (K9 `brytlinje_ny`)."""
    brytlinjer_bort: tuple[LappBrytlinjeBort, ...] = field(default_factory=tuple)
    """Additivt (R3): befintliga brytlinjer som tas bort längs en linje (K9 `brytlinje_bort`)."""
    oppningar_nya: tuple[LappOppning, ...] = field(default_factory=tuple)
    """Additivt (R3): nya öppningar (K9 `oppning_ny`)."""

    @property
    def har_vektorandringar(self) -> bool:
        """Ändrar lappen brytlinjer eller öppningar (K1-vektorerna)?"""
        return bool(self.brytlinjer_nya or self.brytlinjer_bort or self.oppningar_nya)

    def __post_init__(self) -> None:
        if self.kontrakt != KONTRAKT_K3:
            raise LappFel(
                f"Ogiltigt lappkontrakt '{self.kontrakt}', förväntade '{KONTRAKT_K3}'."
            )
        if not isinstance(self.lapp_id, str) or not self.lapp_id.strip():
            raise LappFel("ProjektLapp.lapp_id måste vara en icke-tom sträng.")
        if not isinstance(self.beskrivning, str):
            raise LappFel("ProjektLapp.beskrivning måste vara en sträng.")
        if (
            isinstance(self.bas_recept, Mapping | str | bytes)
            or not isinstance(self.bas_recept, Sequence)
            or not all(isinstance(r, str) for r in self.bas_recept)
        ):
            raise LappFel("ProjektLapp.bas_recept måste vara en sekvens av strängar.")

        recept_lista = tuple(self.bas_recept)
        if not recept_lista or any(not r.strip() for r in recept_lista):
            raise LappFel("ProjektLapp.bas_recept måste innehålla minst en icke-tom sha256.")
        object.__setattr__(self, "bas_recept", recept_lista)

        for namn in (
            "operationer",
            "hojdytor",
            "byggnader",
            "gator",
            "magasin",
            "markslag_andringar",
            "brytlinjer_nya",
            "brytlinjer_bort",
            "oppningar_nya",
        ):
            varde = getattr(self, namn)
            if isinstance(varde, Mapping | str | bytes) or not isinstance(varde, Sequence):
                raise LappFel(f"ProjektLapp.{namn} måste vara en sekvens.")

        ops = tuple(self.operationer)
        if not ops:
            ops = _harled_operationer(
                self.hojdytor,
                self.byggnader,
                self.gator,
                self.magasin,
                self.markslag_andringar,
            )
        object.__setattr__(self, "operationer", ops)
        object.__setattr__(self, "hojdytor", tuple(self.hojdytor))
        object.__setattr__(self, "byggnader", tuple(self.byggnader))
        object.__setattr__(self, "gator", tuple(self.gator))
        object.__setattr__(self, "magasin", tuple(self.magasin))
        object.__setattr__(self, "markslag_andringar", tuple(self.markslag_andringar))
        object.__setattr__(self, "brytlinjer_nya", tuple(self.brytlinjer_nya))
        object.__setattr__(self, "brytlinjer_bort", tuple(self.brytlinjer_bort))
        object.__setattr__(self, "oppningar_nya", tuple(self.oppningar_nya))

    def till_dict(self) -> dict[str, Any]:
        """Serialiserar projektlappen till ett K3/v1-lexikon."""
        ut: dict[str, Any] = {
            "kontrakt": self.kontrakt,
            "lapp_id": self.lapp_id,
            "bas_recept": list(self.bas_recept),
            "operationer": [op.till_dict() for op in self.operationer],
        }
        if self.beskrivning:
            ut["beskrivning"] = self.beskrivning
        if self.hojdytor:
            ut["hojdytor"] = [y.till_dict() for y in self.hojdytor]
        if self.byggnader:
            ut["byggnader"] = [b.till_dict() for b in self.byggnader]
        if self.gator:
            ut["gator"] = [g.till_dict() for g in self.gator]
        if self.magasin:
            ut["magasin"] = [m.till_dict() for m in self.magasin]
        if self.markslag_andringar:
            ut["markslag"] = [ms.till_dict() for ms in self.markslag_andringar]
        # Additivt (R3): utelämnas när de är tomma, så att äldre lappar behåller sin kontrollsumma.
        if self.brytlinjer_nya:
            ut["brytlinjer_nya"] = [b.till_dict() for b in self.brytlinjer_nya]
        if self.brytlinjer_bort:
            ut["brytlinjer_bort"] = [b.till_dict() for b in self.brytlinjer_bort]
        if self.oppningar_nya:
            ut["oppningar_nya"] = [o.till_dict() for o in self.oppningar_nya]
        return ut

    def kanonisk_json(self) -> str:
        """Deterministisk kanonisk JSON-sträng för kontrollsumma."""
        return json.dumps(
            self.till_dict(), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )

    def lapp_sha256(self) -> str:
        """Deterministisk SHA-256 över projektlappens kanoniska innehåll."""
        return sha256_bytes(self.kanonisk_json().encode("utf-8"))

    @classmethod
    def fran_dict(cls, data: Any) -> ProjektLapp:
        """Läser och validerar en `ProjektLapp` från ett deserialiserat K3/v1-objekt."""
        if not isinstance(data, Mapping):
            raise LappFel("Projektlapp måste vara ett JSON-objekt.")
        obligatoriska = ("kontrakt", "lapp_id", "bas_recept", "operationer")
        saknade = [f for f in obligatoriska if f not in data]
        if saknade:
            raise LappFel(
                f"Projektlapp saknar obligatoriska K3/v1-fält: {', '.join(saknade)}."
            )
        if data["kontrakt"] != KONTRAKT_K3:
            raise LappFel(
                f"Ogiltigt lappkontrakt '{data['kontrakt']}', förväntade '{KONTRAKT_K3}'."
            )

        if not isinstance(data["lapp_id"], str):
            raise LappFel("ProjektLapp.lapp_id måste vara en sträng.")
        raw_besk = data.get("beskrivning", "")
        if not isinstance(raw_besk, str):
            raise LappFel("ProjektLapp.beskrivning måste vara en sträng.")

        raw_recept = data["bas_recept"]
        if not isinstance(raw_recept, list) or not all(isinstance(r, str) for r in raw_recept):
            raise LappFel("ProjektLapp.bas_recept måste vara en lista av strängar.")

        raw_ops = data["operationer"]
        if not isinstance(raw_ops, list):
            raise LappFel("ProjektLapp.operationer måste vara en lista.")
        ops = tuple(LappOperation.fran_dict(op) for op in raw_ops)

        def _sekvens(nyckel: str, alt: str | None = None) -> Sequence[Any]:
            raw_sek = data[nyckel] if nyckel in data else (data[alt] if alt and alt in data else ())
            if isinstance(raw_sek, Mapping | str | bytes) or not isinstance(raw_sek, Sequence):
                raise LappFel(f"ProjektLapp.{nyckel} måste vara en lista.")
            return raw_sek

        hojdytor = tuple(HojdYta.fran_dict(item) for item in _sekvens("hojdytor"))
        byggnader = tuple(LappByggnad.fran_dict(item) for item in _sekvens("byggnader"))
        gator = tuple(LappGata.fran_dict(item) for item in _sekvens("gator"))
        magasin = tuple(LappMagasin.fran_dict(item) for item in _sekvens("magasin"))
        markslag_raw = _sekvens("markslag", "markslag_andringar")
        markslag_andringar = tuple(LappMarkslag.fran_dict(item) for item in markslag_raw)

        return cls(
            kontrakt=data["kontrakt"],
            lapp_id=data["lapp_id"],
            bas_recept=tuple(raw_recept),
            operationer=ops,
            hojdytor=hojdytor,
            byggnader=byggnader,
            gator=gator,
            magasin=magasin,
            markslag_andringar=markslag_andringar,
            beskrivning=raw_besk,
            brytlinjer_nya=tuple(
                LappBrytlinje.fran_dict(i) for i in _sekvens("brytlinjer_nya")
            ),
            brytlinjer_bort=tuple(
                LappBrytlinjeBort.fran_dict(i) for i in _sekvens("brytlinjer_bort")
            ),
            oppningar_nya=tuple(LappOppning.fran_dict(i) for i in _sekvens("oppningar_nya")),
        )


def skriv_lapp_k3(lapp: ProjektLapp, sokvag: str | Path) -> Path:
    """Skriver en validerad projektlapp (`lapp.json`) enligt kontrakt K3/v1."""
    mal = Path(sokvag)
    mal.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(lapp.till_dict(), indent=2, ensure_ascii=False) + "\n"
    mal.write_text(text, encoding="utf-8")
    return mal


def las_lapp_k3(sokvag: str | Path) -> ProjektLapp:
    """Läser och validerar en projektlapp (`lapp.json`) enligt kontrakt K3/v1."""
    fil = Path(sokvag)
    try:
        text = fil.read_text(encoding="utf-8")
    except OSError as exc:
        raise LappFel(f"Kunde inte läsa lappfilen {fil}: {exc}") from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LappFel(f"Ogiltig JSON i lappfilen {fil}: {exc}") from exc

    return ProjektLapp.fran_dict(data)


def las_gatusektioner_fran_konfig(
    konfig_fil: str | Path = "config.toml",
    *,
    lokal_fil: str | Path | None = None,
) -> dict[str, Gatusektion]:
    """Läser alla `[sektioner.<namn>]` ur `config.toml` och validerar dem som `Gatusektion`."""
    try:
        konfig = las_konfig(bas_fil=konfig_fil, lokal_fil=lokal_fil)
    except KonfigFel as exc:
        raise LappFel(f"Kunde inte läsa gatusektioner ur {konfig_fil}: {exc}") from exc

    raw_sektioner = konfig.get("sektioner")
    if not isinstance(raw_sektioner, Mapping) or not raw_sektioner:
        raise LappFel(f"Konfigurationsfilen {konfig_fil} saknar tabellen [sektioner].")

    obligatoriska = (
        "total_bredd_m",
        "korbana_bredd_m",
        "gangbana_bredd_m",
        "kantsten_hojd_m",
        "tvarfall_korbana_andel",
        "tvarfall_gangbana_andel",
        "brunnsavstand_m",
    )
    resultat: dict[str, Gatusektion] = {}
    for namn, spec in raw_sektioner.items():
        if not isinstance(spec, Mapping):
            raise LappFel(f"Gatusektion '{namn}' måste vara en tabell i {konfig_fil}.")
        saknade = [f for f in obligatoriska if f not in spec]
        if saknade:
            raise LappFel(
                f"Gatusektion '{namn}' saknar obligatoriska fält: {', '.join(saknade)}."
            )
        resultat[str(namn)] = Gatusektion(
            namn=str(namn),
            total_bredd_m=_validera_andlig(spec["total_bredd_m"], f"{namn}.total_bredd_m"),
            korbana_bredd_m=_validera_andlig(spec["korbana_bredd_m"], f"{namn}.korbana_bredd_m"),
            gangbana_bredd_m=_validera_andlig(
                spec["gangbana_bredd_m"], f"{namn}.gangbana_bredd_m"
            ),
            kantsten_hojd_m=_validera_andlig(spec["kantsten_hojd_m"], f"{namn}.kantsten_hojd_m"),
            tvarfall_korbana_andel=_validera_andlig(
                spec["tvarfall_korbana_andel"], f"{namn}.tvarfall_korbana_andel"
            ),
            tvarfall_gangbana_andel=_validera_andlig(
                spec["tvarfall_gangbana_andel"], f"{namn}.tvarfall_gangbana_andel"
            ),
            brunnsavstand_m=_validera_andlig(spec["brunnsavstand_m"], f"{namn}.brunnsavstand_m"),
        )
    return resultat
