# ruff: noqa: E501
"""K33 – Rapport: skissunderlag (nivå 1) av påståenden med belägg, kartor och metodnotis (R1).

En rapport är en lista påståenden (K32) bundna till frågor ur frågekatalogen, plus kartor ritade
av Floden, körningarnas manifest, metodernas valideringsstatus och en händelselogg. Rapporten
sparas som `rapport.json` i en egen mapp under rapportmappen (standard `data/lokal/rapporter/`,
utanför git), med kartorna i `kartor/` och exporterna i `export/`.

**Nivå 1 (skissunderlag):** sållning, inte bedömning mot krav. 2–6 sidor: karta per ämne,
jämförelse av alternativ, trafikljus per fråga ("behöver fördjupas"), saknat underlag och alla
metoder med valideringsstatus. **Nivå 2 (publicerbart planunderlag, R3):** fälten finns
förberedda (`skede`, `revision`, `bedomningsgrunder`, `granskning`, `signering`) men används inte.

`RapportTjanst` är den enda vägen att skapa och ändra en rapport: MCP-verktygen, referensflödet
(`tools/rapport_demo.py`) och webben går genom den. Påståenden utan giltiga belägg vägras.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import math
import os
import re
import sqlite3
import struct
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from floden_mcp.dataklass import DataKlass, Policy
from floden_mcp.karna_api import FlodenFel, FlodenTjanst
from floden_mcp.korlogg import Korlogg, hash_av
from gemensamt.hash import sha256_bytes, sha256_fil
from rapport.amnestext import (
    EKOLOGI_ENHET,
    EKOLOGI_KANSLIGHET_ENHET,
    TITEL,
    bildtext_lagrad,
    tomvarde_lagrad,
)
from rapport.amnestext import kartrubrik as kartrubrik_text
from rapport.belaggskalla import (
    HELA_OMRADET_NAMN,
    PROJEKTOMRADE_NAMN,
    SCHAKT_MARKHOJD_GRANS_M,
    SKYFALL_TROSKEL_M,
    BelaggFel,
    FlodenBelaggKalla,
    Lagpunkt,
    SchaktArtefakt,
    SkyfallsTroskelytor,
    TroskelMatning,
    detektera_schakt_artefakt,
)
from rapport.bestallning import (
    Bestallning,
    BestallningArkiv,
    BestallningFel,
    skapa_bestallning,
)
from rapport.fasadbelagg import ByggnadExponering, las_fasadvarden, topp_utsatta_byggnader
from rapport.fragekatalog import AMNESPREFIX, Fraga, Fragekatalog, FragekatalogFel
from rapport.installningar import (
    FILROLLER,
    InstallningsFel,
    RapportInstallningar,
    hitta_resurs,
    lokala_forval,
    tillampa,
)
from rapport.pastaende import (
    FORFATTARE,
    Pastaende,
    PastaendeFel,
    statusfel,
    textfel,
)

_LOGG = logging.getLogger(__name__)
KONTRAKT_K33: Final[str] = "K33/v1"
STANDARD_RAPPORTMAPP: Final[str] = "data/lokal/rapporter"
AMNEN_NIVA1: Final[tuple[str, ...]] = ("skyfall", "dagsljus", "ekologi", "luft", "buller")
"""Ämnen med skissrapport: skyfall (R1), dagsljus/sol, ekologi, luft och buller (R2 med skiss-brasklapp)."""
_AMNESDOMAN: Final[dict[str, str]] = {
    "skyfall": "vatten",
    "dagsljus": "dagsljus",
    "ekologi": "ekologi",
    "luft": "luft",
    "buller": "buller",
}
_PRIMAR_KARTROLL: Final[dict[str, tuple[str, ...]]] = {
    "skyfall": ("max_djup",),
    "dagsljus": ("soltimmar", "vsc_fasad", "sammanhangande_soltimmar", "svf", "utci_c"),
    "ekologi": ("stromtathet", "gyf"),
    "luft": ("luft_skiss",),
    "buller": ("ekvivalent_ljudniva",),
}
_ID_RE: Final[re.Pattern[str]] = re.compile(r"^r-[0-9a-f]{12}$")
KART_PX: Final[int] = 560
TOMVARDE_TEXT: Final[str] = tomvarde_lagrad("skyfall")


class RapportFel(Exception):
    """Rapporten kan inte skapas eller ändras. Meddelandet är skrivet för användaren och AI:n."""


def _nu() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Mottagare:
    """En plats som påverkas (rapportstod.md): namn, polygon (EPSG:3011) och beskrivning."""

    namn: str
    polygon: tuple[tuple[float, float], ...]
    beskrivning: str

    def till_dict(self) -> dict[str, Any]:
        return {
            "namn": self.namn,
            "polygon": [list(p) for p in self.polygon],
            "beskrivning": self.beskrivning,
        }

    @classmethod
    def fran_dict(cls, d: Mapping[str, Any]) -> Mottagare:
        namn = str(d.get("namn", "")).strip()
        if not re.fullmatch(r"[a-z0-9_]{1,40}", namn):
            raise RapportFel(
                f"Mottagarens namn '{namn}' ska vara 1–40 tecken a–z, 0–9 eller '_' (det ingår i "
                "beläggens adress)."
            )
        try:
            poly = tuple((float(p[0]), float(p[1])) for p in d["polygon"])
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise RapportFel(f"Mottagaren '{namn}' saknar polygon [[e, n], ...].") from exc
        if len(poly) < 3:
            raise RapportFel(f"Mottagarens polygon '{namn}' behöver minst tre hörn.")
        return cls(namn, poly, str(d.get("beskrivning") or namn))


@dataclass(frozen=True)
class Karta:
    """En karta i rapporten, ritad av Floden (`FlodenTjanst.karta`, samma takmask som webben)."""

    kart_id: str
    korning_id: str
    jamforelse: str
    analys: str
    lager_id: str
    typ: str
    scenario: str
    fil: str
    png_sha256: str
    bildtext: str
    meta: dict[str, Any]

    def till_dict(self) -> dict[str, Any]:
        return {
            "kart_id": self.kart_id,
            "korning_id": self.korning_id,
            "jamforelse": self.jamforelse,
            "analys": self.analys,
            "lager_id": self.lager_id,
            "typ": self.typ,
            "scenario": self.scenario,
            "fil": self.fil,
            "png_sha256": self.png_sha256,
            "bildtext": self.bildtext,
            "meta": self.meta,
        }

    @classmethod
    def fran_dict(cls, d: Mapping[str, Any]) -> Karta:
        return cls(**{k: d[k] for k in cls.__dataclass_fields__})


@dataclass(frozen=True)
class Rapport:
    """K33/v1. Se `docs/DATAKONTRAKT.md`."""

    rapport_id: str
    niva: int
    amne: str
    projekt: str
    titel: str
    skapad: str
    fragor: tuple[str, ...]
    korningar: tuple[dict[str, Any], ...]
    mottagare: tuple[Mottagare, ...]
    pastaenden: tuple[Pastaende, ...]
    kartor: tuple[Karta, ...]
    metoder: tuple[dict[str, Any], ...]
    metodnotis: dict[str, Any]
    dataklass: str
    handelser: tuple[dict[str, Any], ...]
    kontroll: dict[str, Any] | None = None
    exporter: tuple[dict[str, Any], ...] = ()
    katalog: dict[str, Any] = field(default_factory=dict)
    # nivå 2 (publicerbart planunderlag, R3): förberett, används inte i nivå 1
    skede: str = "planstart"
    revision: int = 1
    bedomningsgrunder: tuple[dict[str, Any], ...] = ()
    granskning: dict[str, Any] | None = None
    signering: dict[str, Any] | None = None
    installningar: RapportInstallningar = field(default_factory=RapportInstallningar)
    """Språk och layout (valfritt i K33/v1; saknas fältet gäller förvalen)."""
    bestallning: Bestallning | None = None
    """Beställningen (K30) som rapporten bygger på (valfritt i K33/v1, tillagt i R2)."""
    amnen: tuple[str, ...] | None = None
    """Uttryckligt begärda delämnen för `amne="samlad"` (valfritt i K33/v1)."""
    resonemang: dict[str, Any] | None = None
    """Löpande text skriven av en språkmodell ur påståendena (valfritt i K33/v1, tillagt
    2026-11-29; se `rapport.resonemang`). None = de fasta formuleringarna."""
    kontrakt: str = KONTRAKT_K33

    def till_dict(self) -> dict[str, Any]:
        return {
            "kontrakt": self.kontrakt,
            "rapport_id": self.rapport_id,
            "niva": self.niva,
            "amne": self.amne,
            "projekt": self.projekt,
            "titel": self.titel,
            "skapad": self.skapad,
            "fragor": list(self.fragor),
            "korningar": [dict(k) for k in self.korningar],
            "mottagare": [m.till_dict() for m in self.mottagare],
            "pastaenden": [p.till_dict() for p in self.pastaenden],
            "kartor": [k.till_dict() for k in self.kartor],
            "metoder": [dict(m) for m in self.metoder],
            "metodnotis": dict(self.metodnotis),
            "dataklass": self.dataklass,
            "handelser": [dict(h) for h in self.handelser],
            "kontroll": self.kontroll,
            "exporter": [dict(e) for e in self.exporter],
            "katalog": dict(self.katalog),
            "skede": self.skede,
            "revision": self.revision,
            "bedomningsgrunder": [dict(b) for b in self.bedomningsgrunder],
            "granskning": self.granskning,
            "signering": self.signering,
            "installningar": self.installningar.till_dict(),
            "bestallning": None if self.bestallning is None else self.bestallning.till_dict(),
            **({} if self.amnen is None else {"amnen": list(self.amnen)}),
            **({} if self.resonemang is None else {"resonemang": dict(self.resonemang)}),
        }

    @classmethod
    def fran_dict(cls, d: Mapping[str, Any]) -> Rapport:
        if d.get("kontrakt") != KONTRAKT_K33:
            raise RapportFel(f"Rapporten har kontraktet {d.get('kontrakt')!r}, väntade K33/v1.")
        try:
            return cls(
                rapport_id=str(d["rapport_id"]),
                niva=int(d["niva"]),
                amne=str(d["amne"]),
                projekt=str(d["projekt"]),
                titel=str(d["titel"]),
                skapad=str(d["skapad"]),
                fragor=tuple(str(f) for f in d["fragor"]),
                korningar=tuple(dict(k) for k in d["korningar"]),
                mottagare=tuple(Mottagare.fran_dict(m) for m in d.get("mottagare", [])),
                pastaenden=tuple(Pastaende.fran_dict(p) for p in d.get("pastaenden", [])),
                kartor=tuple(Karta.fran_dict(k) for k in d.get("kartor", [])),
                metoder=tuple(dict(m) for m in d.get("metoder", [])),
                metodnotis=dict(d["metodnotis"]),
                dataklass=str(d["dataklass"]),
                handelser=tuple(dict(h) for h in d.get("handelser", [])),
                kontroll=d.get("kontroll"),
                exporter=tuple(dict(e) for e in d.get("exporter", [])),
                katalog=dict(d.get("katalog", {})),
                skede=str(d.get("skede", "planstart")),
                revision=int(d.get("revision", 1)),
                bedomningsgrunder=tuple(dict(b) for b in d.get("bedomningsgrunder", [])),
                granskning=d.get("granskning"),
                signering=d.get("signering"),
                installningar=RapportInstallningar.fran_dict(d.get("installningar")),
                bestallning=(
                    None if not d.get("bestallning") else Bestallning.fran_dict(d["bestallning"])
                ),
                amnen=(
                    tuple(str(a) for a in d["amnen"])
                    if d.get("amnen") is not None
                    else None
                ),
                resonemang=dict(d["resonemang"]) if d.get("resonemang") else None,
            )
        except (KeyError, TypeError, ValueError, BestallningFel) as exc:
            raise RapportFel(f"rapport.json är ofullständig: {exc}.") from exc

    @property
    def mottagare_per_namn(self) -> dict[str, Mottagare]:
        return {m.namn: m for m in self.mottagare}

    def med(self, **andringar: Any) -> Rapport:
        return replace(self, **andringar)


_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$",
    re.IGNORECASE,
)


def ar_ra_uuid(varde: str) -> bool:
    """Sant om strängen är ett rått 32-teckens hex-id eller standard-UUID."""
    return bool(_UUID_RE.fullmatch(str(varde).strip()))


@dataclass(frozen=True)
class ExtraFigur:
    """Tilläggsfigur (detaljkarta eller tvärsektion) ritad deterministiskt ur körningens data."""

    fil: str
    bildtext: str
    rubrik: str
    typ: str  # "detalj" | "sektion"
    sha256: str


@dataclass(frozen=True)
class PlanerarFigurer:
    """Berikade kartor, detaljzoom, tvärsektion och skyfallsmått för planerarvänlig export."""

    kart_filer: dict[str, str] = field(default_factory=dict)
    detaljkartor: tuple[ExtraFigur, ...] = ()
    sektioner: tuple[ExtraFigur, ...] = ()
    lagpunkter: tuple[Lagpunkt, ...] = ()
    trosklar_fore: SkyfallsTroskelytor | None = None
    trosklar_efter: SkyfallsTroskelytor | None = None
    troskel_analys: str = ""
    projekt_har_avgransning: bool = False
    projekt_yta_okning_m2: float | None = None
    projekt_max_okning_m: float | None = None
    projekt_yta_minskning_m2: float | None = None
    projekt_cellstorlek_m: float = 1.0
    vald_troskel_m: float | None = None
    vald_troskel_fore: TroskelMatning | None = None
    vald_troskel_efter: TroskelMatning | None = None
    schakt_artefakt: SchaktArtefakt | None = None
    schakt_inom_projekt: bool = False
    projekt_max_djup_utan_schakt_m: float | None = None
    dagsljusfigurer: tuple[ExtraFigur, ...] = ()
    utsatta_byggnader: tuple[ByggnadExponering, ...] = ()


def metodnotis_text(
    notis: Mapping[str, Any],
    *,
    sbk: bool = False,
    korningar: Sequence[str] = (),
    bilaga: str = "bilaga",
    separat: bool = False,
    resonemang: str = "",
) -> str:
    """Metodnotisen som den står i rapporten (saklig, ärlig metodnotis utan AI-jargong).

    `resonemang` är meningarna om AI-skriven löptext (`rapport.resonemang.notistext`); de ersätter
    då beskedet om att texten följer fasta formuleringar."""
    del korningar  # körnings-slugs redovisas i den tekniska spårbarhetsbilagan
    modeller = [m for m in notis.get("modeller", []) if m]
    ansvarig = notis.get("ansvarig_utredare")
    if sbk:
        bas = (
            "Underlaget är framtaget med Floden (deterministiska fysikberäkningar). "
            "Metodstatus: skiss — avsett för tidig sållning och alternativjämförelse, "
            "inte formell kravprövning. Alla tal och kartor kommer direkt ur beräkningarna "
            "och har kontrollerats automatiskt mot dem."
        )
        if resonemang:
            bas += " " + resonemang
        elif notis.get("ai_stod", True):
            mod = f" ({', '.join(modeller)})" if modeller else ""
            bas += f" Textutkast och urval har sammanställts med AI-stöd{mod}."
        else:
            bas += " Texten följer fasta formuleringar utan AI-stöd."
        del bilaga
        bas += (
            " Fullständig spårbarhet (belägg, körlogg, manifest och kontroll) redovisas i "
            + (
                "den tekniska bilagan, som är ett eget dokument."
                if separat
                else "teknisk bilaga sist i rapporten."
            )
        )
        if ansvarig:
            bas += f" Ansvarig utredare: {ansvarig}."
        return bas
    if notis.get("ai_stod", True):
        mod = f" ({', '.join(modeller)})" if modeller else ""
        bas = (
            "Underlaget har tagits fram med Floden (deterministiska fysikberäkningar) och "
            f"AI-stöd{mod}. Textutkast har sammanställts med AI-stöd; alla tal och kartor "
            "kommer ur Flodens körningar och har kontrollerats automatiskt mot dem."
        )
    else:
        bas = (
            "Underlaget har tagits fram med Floden utan AI-stöd (referensflöde med fasta "
            "formuleringar). Alla tal och kartor kommer ur Flodens körningar och har "
            "kontrollerats automatiskt mot dem."
        )
    bas += " Fullständig spårbarhet och körlogg finns i den tekniska bilagan."
    bas += (
        f" Ansvarig utredare: {ansvarig}."
        if ansvarig
        else " Ansvarig utredare anges inte (frivilligt i ett skissunderlag)."
    )
    return bas


class RapportArkiv:
    """Rapporterna på disk: `<rapportmapp>/<rapport_id>/rapport.json`, `kartor/`, `export/`."""

    def __init__(self, mapp: str | Path) -> None:
        self.mapp = Path(mapp)
        self._lock = threading.Lock()

    def rapportmapp(self, rapport_id: str) -> Path:
        if not _ID_RE.match(rapport_id):
            raise RapportFel(f"Ogiltigt rapport-id '{rapport_id}'.")
        return self.mapp / rapport_id

    def las(self, rapport_id: str) -> Rapport:
        fil = self.rapportmapp(rapport_id) / "rapport.json"
        if not fil.is_file():
            raise RapportFel(f"Rapporten '{rapport_id}' finns inte.")
        return Rapport.fran_dict(json.loads(fil.read_text(encoding="utf-8")))

    def spara(self, rapport: Rapport) -> Path:
        mapp = self.rapportmapp(rapport.rapport_id)
        mapp.mkdir(parents=True, exist_ok=True)
        fil = mapp / "rapport.json"
        tmp = fil.with_suffix(".json.tmp")
        with self._lock:
            tmp.write_text(
                json.dumps(rapport.till_dict(), ensure_ascii=False, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )
            os.replace(tmp, fil)
        return fil

    def lista(self, projekt: str | None = None) -> list[Rapport]:
        if not self.mapp.is_dir():
            return []
        ut: list[Rapport] = []
        for d in sorted(self.mapp.iterdir()):
            if not (d / "rapport.json").is_file() or not _ID_RE.match(d.name):
                continue
            try:
                r = self.las(d.name)
            except (RapportFel, ValueError):
                continue
            if projekt is None or r.projekt == projekt:
                ut.append(r)
        ut.sort(key=lambda r: (r.skapad, r.rapport_id), reverse=True)
        return ut

    def exportfil(self, rapport: Rapport, fmt: str, *, bilaga: bool = False) -> Path | None:
        """Senaste exporterade filen i formatet (`word` eller `pdf`), om den finns och är oförändrad.

        Med `bilaga=True` den tekniska bilagan från samma export (ett eget dokument)."""
        nyckel, summa = ("bilaga_fil", "bilaga_sha256") if bilaga else ("fil", "sha256")
        for e in reversed(rapport.exporter):
            if e.get("format") == fmt:
                if not e.get(nyckel):
                    return None
                fil = self.rapportmapp(rapport.rapport_id) / str(e[nyckel])
                if fil.is_file() and sha256_fil(fil) == e.get(summa):
                    return fil
                return None
        return None


def sammanfattning(rapport: Rapport, arkiv: RapportArkiv | None = None) -> dict[str, Any]:
    """Kort om en rapport: för listor (MCP, webben)."""
    k = rapport.kontroll or {}
    filer = {}
    if arkiv is not None:
        for fmt in ("word", "pdf"):
            f = arkiv.exportfil(rapport, fmt)
            filer[fmt] = None if f is None else f.name
            fb = arkiv.exportfil(rapport, fmt, bilaga=True)
            if fb is not None:
                filer[f"{fmt}_bilaga"] = fb.name
    return {
        "rapport_id": rapport.rapport_id,
        "titel": rapport.titel,
        "projekt": rapport.projekt,
        "amne": rapport.amne,
        "niva": rapport.niva,
        "skapad": rapport.skapad,
        "antal_pastaenden": len(rapport.pastaenden),
        "antal_fragor": len(rapport.fragor),
        "korningar": [kk["korning_id"] for kk in rapport.korningar],
        "kontroll": (
            None
            if not k
            else {
                "godkand": bool(k.get("godkand")),
                "tid": k.get("tid"),
                "antal_fel": len([f for p in k.get("punkter", []) for f in p.get("fel", [])]),
            }
        ),
        "filer": filer,
        "dataklass": rapport.dataklass,
    }


@dataclass(frozen=True)
class _ProjektOppenPolicy(Policy):
    """Policy som slår upp projektets K38-öppenhet (`projekt_oppen`) när projektet saknar explicit projektklass."""

    projekt_oppen: Callable[[str], bool | None] | None = None

    def projektklass(self, projekt_id: str) -> DataKlass:
        if projekt_id in self.projektklasser:
            return self.projektklasser[projekt_id]
        if self.projekt_oppen is not None:
            oppet = self.projekt_oppen(projekt_id)
            if oppet is not None:
                return DataKlass.OPPET if oppet else DataKlass.INTERNT
        return super().projektklass(projekt_id)


class RapportTjanst:
    """Skapa rapporter, lägg till påståenden, kontrollera och exportera (enda vägen in)."""

    def __init__(
        self,
        tjanst: FlodenTjanst,
        *,
        rapportmapp: str | Path | None = None,
        policy: Policy | None = None,
        projekt_oppen: Callable[[str], bool | None] | None = None,
        katalog: Fragekatalog | None = None,
        korlogg: Korlogg | None = None,
        lokala_forval: Mapping[str, Any] | None = None,
        tillatna_resursrotter: Sequence[str | Path] | None = None,
    ) -> None:
        """`lokala_forval`: inställningar som gäller när en rapport skapas (utöver förvalen).
        Utelämnat läses `[rapport]` i `config.local.toml` (och `config.toml`) i Flodens rot."""
        self.tjanst = tjanst
        self._lokala_forval = None if lokala_forval is None else dict(lokala_forval)
        self._tillatna_resursrotter = (
            None
            if tillatna_resursrotter is None
            else tuple(Path(p) for p in tillatna_resursrotter)
        )
        mapp = Path(rapportmapp) if rapportmapp is not None else _rapportmapp_for(tjanst)
        self.arkiv = RapportArkiv(mapp)
        self.bestallningar = BestallningArkiv(mapp / "bestallningar")
        bas_policy = policy or Policy()
        oppen_fn = projekt_oppen if projekt_oppen is not None else getattr(tjanst, "projekt_oppen", None)
        if callable(oppen_fn) and not isinstance(bas_policy, _ProjektOppenPolicy):
            self.policy: Policy = _ProjektOppenPolicy(
                standard=bas_policy.standard,
                per_klient=bas_policy.per_klient,
                projektklasser=bas_policy.projektklasser,
                projekt_oppen=oppen_fn,
            )
        else:
            self.policy = bas_policy
        self._katalog = katalog
        self.korlogg = korlogg
        self.kalla = FlodenBelaggKalla(tjanst)

    @property
    def lokala_forval(self) -> dict[str, Any]:
        if self._lokala_forval is None:
            try:
                self._lokala_forval = lokala_forval(self.tjanst.rot)
            except InstallningsFel as exc:
                raise RapportFel(str(exc)) from exc
        return self._lokala_forval

    def resursmapp(self, rapport_id: str) -> Path:
        return self.arkiv.rapportmapp(rapport_id) / "resurser"

    def resursfiler(self, r: Rapport) -> dict[str, Path]:
        """Logotyp och typsnitt för exporten: rapportens kopior (kontrollsumman stämmer)."""
        ut: dict[str, Path] = {}
        for roll, res in r.installningar.resurser().items():
            fil = hitta_resurs(res, self.resursmapp(r.rapport_id), self.lokala_forval)
            if fil is None:
                raise RapportFel(
                    f"Filen för {FILROLLER[roll]} (sha256 {res.sha256[:12]}) finns varken i "
                    "rapportens mapp eller i config.local.toml. Ange filen igen med "
                    "rapport_installningar."
                )
            ut[roll] = fil
        return ut

    @property
    def katalog(self) -> Fragekatalog:
        if self._katalog is None:
            fil = self.tjanst.rot / "docs" / "utredningar-stockholm" / "fragor.json"
            self._katalog = Fragekatalog.las_alla(fil) if fil.is_file() else Fragekatalog.las_alla()
        return self._katalog

    # ------------------------------------------------------------------ skapa

    def projektnamn(self, projekt: str) -> str:
        """Läsbart projektnamn ur ``projekt.json`` (visar aldrig en rå 32-teckens UUID)."""
        if projekt == "demokvarteret":
            return "Demokvarteret"
        fragor = getattr(self.tjanst, "fragor", None)
        app = getattr(self.tjanst, "app", None)
        rotter: list[Path] = []
        for kand in (
            getattr(fragor, "projektrot", None) if fragor is not None else None,
            getattr(app, "projektmapp", None) if app is not None else None,
        ):
            if kand is not None:
                p = Path(kand)
                if p.is_dir() and p not in rotter:
                    rotter.append(p)
        for proj_rot in rotter:
            for fil in sorted(proj_rot.glob("*/projekt.json")):
                try:
                    d = json.loads(fil.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(d, dict):
                    continue
                pid = d.get("register_id") or d.get("projekt_id")
                if pid == projekt or d.get("projekt_id") == projekt or fil.parent.name == projekt:
                    namn = str(d.get("namn") or "").strip()
                    if namn and not ar_ra_uuid(namn):
                        return namn
                    slug = str(d.get("projekt_id") or fil.parent.name).strip()
                    if slug and not ar_ra_uuid(slug):
                        return slug.replace("-", " ").replace("_", " ").strip().capitalize()
        if ar_ra_uuid(projekt):
            return "Planprojekt"
        return projekt

    def _hitta_geografi_manifest_for_korning(
        self, korning_id: str, projekt: str | None = None
    ) -> tuple[Path | None, tuple[float, float, float, float] | None]:
        """Löser upp projektets K46-geografimanifest och ev. avgränsning (EPSG:3011) för en körning."""
        fragor = getattr(self.tjanst, "fragor", None)
        app = getattr(self.tjanst, "app", None)
        proj_rotter: list[Path] = []
        for kand in (
            getattr(fragor, "projektrot", None) if fragor is not None else None,
            getattr(app, "projektmapp", None) if app is not None else None,
        ):
            if kand is not None:
                p = Path(kand)
                if p.is_dir() and p not in proj_rotter:
                    proj_rotter.append(p)
        if not proj_rotter:
            return None, None

        geo_rotter: list[Path] = []
        for gk in (
            getattr(app, "geomapp", None) if app is not None else None,
            getattr(getattr(app, "_projektskapa", None), "geomapp", None) if app is not None else None,
        ):
            if gk is not None:
                gp = Path(gk)
                if gp.is_dir() and gp not in geo_rotter:
                    geo_rotter.append(gp)

        projekt_id: str | None = None
        if fragor is not None and hasattr(fragor, "korning_eller_none"):
            try:
                k_obj = fragor.korning_eller_none(korning_id)
                if k_obj is not None and getattr(k_obj, "projekt_id", None):
                    projekt_id = str(k_obj.projekt_id)
            except Exception:  # noqa: BLE001
                projekt_id = None
        if not projekt_id:
            projekt_id = projekt
        if not projekt_id:
            return None, None

        for proj_rot in proj_rotter:
            for fil in sorted(proj_rot.glob("*/projekt.json")):
                try:
                    d = json.loads(fil.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(d, dict):
                    continue
                pid = d.get("register_id") or d.get("projekt_id")
                if pid != projekt_id and d.get("projekt_id") != projekt_id and fil.parent.name != projekt_id:
                    continue
                avgr: tuple[float, float, float, float] | None = None
                avgr_ra = d.get("avgransning_3011")
                if isinstance(avgr_ra, list) and len(avgr_ra) == 4:
                    try:
                        vals = tuple(float(v) for v in avgr_ra)
                        if all(math.isfinite(v) for v in vals) and vals[0] < vals[2] and vals[1] < vals[3]:
                            avgr = (vals[0], vals[1], vals[2], vals[3])
                    except (TypeError, ValueError):
                        avgr = None
                mf_expl = d.get("geografi_manifest")
                if isinstance(mf_expl, str) and mf_expl.strip():
                    mf_p = Path(mf_expl.strip())
                    if mf_p.is_file():
                        return mf_p, avgr
                ref = d.get("geografi")
                if isinstance(ref, str) and "@" in ref:
                    gid, ver = ref.split("@", 1)
                    kand_geo = [*geo_rotter, proj_rot.parent / "geo"]
                    for gr in kand_geo:
                        mf_p = gr / gid / ver / "manifest.json"
                        if mf_p.is_file():
                            return mf_p, avgr
                return None, avgr
        return None, None

    def _hitta_projektmapp_for_korning(
        self, korning_id: str, projekt: str | None = None
    ) -> Path | None:
        """Löser upp projektets mapp på disk för en körning (None för demokvarteret / okänt)."""
        fragor = getattr(self.tjanst, "fragor", None)
        app = getattr(self.tjanst, "app", None)
        proj_rotter: list[Path] = []
        for kand in (
            getattr(fragor, "projektrot", None) if fragor is not None else None,
            getattr(app, "projektmapp", None) if app is not None else None,
        ):
            if kand is not None:
                p = Path(kand)
                if p.is_dir() and p not in proj_rotter:
                    proj_rotter.append(p)
        if not proj_rotter:
            return None

        projekt_id: str | None = None
        if fragor is not None and hasattr(fragor, "korning_eller_none"):
            try:
                k_obj = fragor.korning_eller_none(korning_id)
                if k_obj is not None and getattr(k_obj, "projekt_id", None):
                    projekt_id = str(k_obj.projekt_id)
            except Exception:  # noqa: BLE001
                projekt_id = None
        if not projekt_id:
            projekt_id = projekt
        if not projekt_id or projekt_id == "demokvarteret":
            return None

        for proj_rot in proj_rotter:
            for fil in sorted(proj_rot.glob("*/projekt.json")):
                try:
                    d = json.loads(fil.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(d, dict):
                    continue
                pid = d.get("register_id") or d.get("projekt_id")
                if (
                    pid == projekt_id
                    or d.get("projekt_id") == projekt_id
                    or fil.parent.name == projekt_id
                ):
                    return fil.parent
        return None

    def _forbered_ekologi_skrivbord(
        self, korning_id: str, utmapp: Path, *, projekt: str | None = None
    ) -> None:
        """Förser ekologikörningens utmapp med SHA-256-verifierade skrivbordslager ur projektets geografi."""
        from geografi.ekologi_skrivbord import (
            ARTLISTA_FIL,
            FORMAT_SKYDDAD_NATUR,
            SKRIVBORD_SAMMANFATTNING_FIL,
            las_ekologi_skrivbord,
        )
        from geografi.modell import GeografiFel, lager_mapp

        if not utmapp.is_dir():
            return
        manifest_fil, avgr = self._hitta_geografi_manifest_for_korning(korning_id, projekt=projekt)
        if manifest_fil is None:
            return
        try:
            aktuell_sha = sha256_fil(manifest_fil)
        except OSError:
            return

        skrivbord_mapp = utmapp / "ekologi_skrivbord"
        skydd_mal = skrivbord_mapp / SKRIVBORD_SAMMANFATTNING_FIL
        art_mal = skrivbord_mapp / ARTLISTA_FIL

        def _ar_aktuell(fil: Path) -> bool:
            if not fil.is_file():
                return False
            try:
                dok = json.loads(fil.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            return isinstance(dok, dict) and dok.get("manifest_sha256") == aktuell_sha

        if _ar_aktuell(skydd_mal) and _ar_aktuell(art_mal):
            return

        try:
            underlag = las_ekologi_skrivbord(manifest_fil, karna_3011=avgr)
        except (GeografiFel, OSError, ValueError):
            return
        try:
            if underlag.skyddad_natur_sha256 is None and skydd_mal.is_file() and not skydd_mal.is_symlink():
                skydd_mal.unlink(missing_ok=True)
            if (
                (underlag.artfynd_sha256 is None or underlag.artlista is None)
                and art_mal.is_file()
                and not art_mal.is_symlink()
            ):
                art_mal.unlink(missing_ok=True)
        except OSError:
            return
        if underlag.skyddad_natur_sha256 is None and underlag.artfynd_sha256 is None:
            return

        skydd_ok = underlag.skyddad_natur_sha256 is None or _ar_aktuell(skydd_mal)
        art_ok = underlag.artfynd_sha256 is None or underlag.artlista is None or _ar_aktuell(art_mal)
        if skydd_ok and art_ok:
            return

        geo_rot = manifest_fil.resolve().parents[2]
        try:
            skrivbord_mapp.mkdir(parents=True, exist_ok=True)
            if underlag.skyddad_natur_sha256 is not None and not _ar_aktuell(skydd_mal):
                lagrad_fil = lager_mapp(geo_rot, underlag.skyddad_natur_sha256) / SKRIVBORD_SAMMANFATTNING_FIL
                bas_dok: dict[str, Any] = {}
                if lagrad_fil.is_file():
                    ra = json.loads(lagrad_fil.read_text(encoding="utf-8"))
                    if isinstance(ra, dict):
                        bas_dok = dict(ra)
                sam_dok: dict[str, Any] = {
                    **bas_dok,
                    "format": FORMAT_SKYDDAD_NATUR,
                    "epsg": 3011,
                    "buffert_m": float(bas_dok.get("buffert_m", 1000.0)),
                    "skyddade_omraden": underlag.sammanfattning.get("skyddade_omraden") or {},
                    "skogliga_varden": underlag.sammanfattning.get("skogliga_varden") or {},
                    "vmi": underlag.sammanfattning.get("vmi") or {},
                    "geografi": underlag.ref,
                    "manifest_sha256": underlag.manifest_sha256,
                    "lager_sha256": underlag.skyddad_natur_sha256,
                }
                skydd_mal.write_text(
                    json.dumps(sam_dok, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            if (
                underlag.artfynd_sha256 is not None
                and underlag.artlista is not None
                and not _ar_aktuell(art_mal)
            ):
                # Kopierar endast koordinatfri artlista.json (aldrig publika_fynd.geojson).
                art_ut = {
                    **dict(underlag.artlista),
                    "geografi": underlag.ref,
                    "manifest_sha256": underlag.manifest_sha256,
                    "lager_sha256": underlag.artfynd_sha256,
                }
                art_mal.write_text(
                    json.dumps(art_ut, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
        except OSError:
            return

    def _forbered_gyf_utci(
        self,
        korning_id: str,
        utmapp: Path,
        *,
        amne: str,
        projekt: str | None = None,
        scenario: Mapping[str, Any] | None = None,
    ) -> None:
        """Hydrerar projektsparade GYF- (`ekologi`) eller UTCI-resultat (`dagsljus`) till körningens `utmapp`."""
        if not utmapp.is_dir() or amne not in ("ekologi", "dagsljus"):
            return
        pm = self._hitta_projektmapp_for_korning(korning_id, projekt=projekt)
        if pm is None:
            return
        from webb.analys_lagring import hamta_scenariedokument_for_hydrering

        doman = "gyf" if amne == "ekologi" else "utci"
        filnamn = "gyf.json" if amne == "ekologi" else "utci.json"
        dok_per_scen = hamta_scenariedokument_for_hydrering(pm, doman, scenario=scenario)
        if not dok_per_scen:
            return
        for scen_nyckel, dok in dok_per_scen.items():
            mal = utmapp / doman / scen_nyckel / filnamn
            text = json.dumps(dok, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            try:
                if mal.is_file() and not mal.is_symlink():
                    bef = mal.read_text(encoding="utf-8")
                    if bef == text:
                        continue
                mal.parent.mkdir(parents=True, exist_ok=True)
                mal.write_text(text, encoding="utf-8")
            except OSError:
                continue

    def _geografi_koordinater(
        self, korning_id: str, projekt: str | None = None
    ) -> dict[str, Any] | None:
        """Läser geografimanifestets `koordinater` (publicering_epsg, skalfel) för projektet om tillgängligt."""
        fragor = getattr(self.tjanst, "fragor", None)
        app = getattr(self.tjanst, "app", None)
        projektrot = getattr(fragor, "projektrot", None) if fragor is not None else None
        geomapp = getattr(app, "geomapp", None) if app is not None else None
        if projektrot is None or geomapp is None:
            return None
        proj_rot = Path(projektrot)
        geo_rot = Path(geomapp)
        if not proj_rot.is_dir() or not geo_rot.is_dir():
            return None
        projekt_id: str | None = None
        if fragor is not None and hasattr(fragor, "korning_eller_none"):
            try:
                k_obj = fragor.korning_eller_none(korning_id)
                if k_obj is not None and getattr(k_obj, "projekt_id", None):
                    projekt_id = str(k_obj.projekt_id)
            except Exception:  # noqa: BLE001
                projekt_id = None
        if not projekt_id:
            projekt_id = projekt
        if not projekt_id:
            return None
        for fil in sorted(proj_rot.glob("*/projekt.json")):
            try:
                d = json.loads(fil.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(d, dict):
                continue
            pid = d.get("register_id") or d.get("projekt_id")
            if pid != projekt_id and fil.parent.name != projekt_id:
                continue
            ref = d.get("geografi")
            if not isinstance(ref, str) or not ref:
                return None
            if "@" not in ref:
                return None
            gid, ver = ref.split("@", 1)
            manifest_fil = geo_rot / gid / ver / "manifest.json"
            if not manifest_fil.is_file():
                return None
            try:
                g_manifest = json.loads(manifest_fil.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            koord = g_manifest.get("koordinater") if isinstance(g_manifest, dict) else None
            if isinstance(koord, Mapping) and koord.get("publicering_epsg") is not None:
                return dict(koord)
            return None
        return None

    def _korningspost(
        self,
        korning_id: str,
        amne: str,
        scenario: Mapping[str, Any] | None = None,
        *,
        projekt: str | None = None,
        amnen_filter: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        if amne == "samlad":
            return self._korningspost_samlad(
                korning_id, scenario, projekt=projekt, amnen_filter=amnen_filter
            )
        try:
            status = self.tjanst.korning_status(korning_id)
        except FlodenFel as exc:
            raise RapportFel(str(exc)) from exc
        if status["status"] != "klar":
            raise RapportFel(
                f"Körningen '{korning_id}' är inte klar (status {status['status']}); vänta med "
                "vanta innan rapporten skapas."
            )
        res = self.kalla._resultat(korning_id)  # noqa: SLF001
        doman = _AMNESDOMAN[amne]
        if amne == "luft":
            from rapport.luftbelagg import LUFT_LOSARE

            analyser = [t for t in res["tabeller"] if str(t["losare"]).startswith("luft.")]
            mkn_analyser = [t for t in analyser if str(t["losare"]) == LUFT_LOSARE]
            if not analyser:
                raise RapportFel(
                    f"Körningen '{korning_id}' har ingen luftanalys (t.ex. {LUFT_LOSARE}, luft.halt "
                    "eller luft.vindkomfort). Skissunderlaget för luft kräver minst en körd luftlösare."
                )
            if scenario is not None and mkn_analyser and len(mkn_analyser) == len(analyser):
                raise RapportFel(
                    "Luftunderlaget har före och efter som två analyser (en serie var), inte som scenarier; "
                    "ange inget scenario i beställningen."
                )
        else:
            analyser = [t for t in res["tabeller"] if str(t["losare"]).startswith(doman + ".")]
        if not analyser:
            raise RapportFel(
                f"Körningen '{korning_id}' har ingen {doman}analys och kan inte ingå i en "
                f"rapport om {amne}."
            )
        utmapp = self.kalla.utmapp(korning_id)
        manifest = json.loads((utmapp / "run.json").read_text(encoding="utf-8"))
        jamforelser = [
            {k: j[k] for k in ("namn", "analys", "utdata", "fore", "efter", "troskel")}
            for j in res["jamforelser"]
            if any(j["analys"] == t["analys"] for t in analyser)
        ]
        if scenario is not None and amne != "luft":
            jamforelser = [
                j
                for j in jamforelser
                if j["fore"] == scenario["fore"] and j["efter"] in scenario["efter"]
            ]
            if not jamforelser:
                tillgangliga_scen = ", ".join(s["id"] for s in res.get("scenarier", [])) or "inga"
                if not res.get("jamforelser"):
                    raise RapportFel(
                        f"Körningen '{korning_id}' visar enbart nuläget (scenarier: {tillgangliga_scen}) "
                        f"och saknar jämförelse av {', '.join(scenario['efter'])} mot {scenario['fore']} "
                        "som beställningen begär. För att jämföra ett förslag: skapa ett efter-scenario "
                        "med scenario_skapa, kör frågan med [[jamforelser]] (K20) för före och efter, "
                        "och ange den körningen. För en ren nulägesrapport över läget idag: utelämna "
                        "'scenario' i beställningen."
                    )
                fanns = ", ".join(f"{j['efter']} mot {j['fore']}" for j in res["jamforelser"])
                raise RapportFel(
                    f"Körningen '{korning_id}' har ingen jämförelse av "
                    f"{', '.join(scenario['efter'])} mot {scenario['fore']} (beställningens "
                    f"scenario). Körningen innehåller jämförelserna: {fanns}. Kontrollera "
                    "scenariots namn eller kör en fråga med rätt [[jamforelser]] (K20)."
                )
        koord = self._geografi_koordinater(korning_id, projekt=projekt)
        antaganden = _antaganden(res, [t["analys"] for t in analyser], koordinater=koord)
        if amne == "ekologi":
            from rapport.ekologibelagg import ekologiantaganden, skrivbord_antaganden
            from rapport.gyf_utci_belagg import gyf_antaganden

            self._forbered_ekologi_skrivbord(korning_id, utmapp, projekt=projekt)
            self._forbered_gyf_utci(
                korning_id, utmapp, amne="ekologi", projekt=projekt, scenario=scenario
            )
            antaganden = ekologiantaganden(
                self.kalla,
                korning_id,
                {
                    t["analys"]: sorted({r["scenario"] for r in t["rader"]})
                    for t in analyser
                    if t["losare"] == "ekologi.konnektivitet"
                },
            )
            antaganden = list(
                dict.fromkeys([*antaganden, *gyf_antaganden(utmapp), *skrivbord_antaganden(utmapp)])
            )
            skalnot = _skalfelsantagande(koord)
            if skalnot and skalnot not in antaganden:
                antaganden = [*antaganden, skalnot]
        if amne == "dagsljus":
            from rapport.gyf_utci_belagg import utci_antaganden

            self._forbered_gyf_utci(
                korning_id, utmapp, amne="dagsljus", projekt=projekt, scenario=scenario
            )
            utci_ant = utci_antaganden(utmapp)
            if utci_ant:
                antaganden = list(dict.fromkeys([*antaganden, *utci_ant]))
        if amne == "luft":
            from rapport.luftbelagg import LUFT_LOSARE, luftantaganden

            mkn_map = {
                t["analys"]: sorted({r["scenario"] for r in t["rader"]})
                for t in analyser
                if str(t["losare"]) == LUFT_LOSARE
            }
            antaganden = luftantaganden(self.kalla, korning_id, mkn_map) if mkn_map else []
            losare_set = {str(t["losare"]) for t in analyser}
            if "luft.halt" in losare_set:
                antaganden.append(
                    "3D-spridning (luft.halt, skiss): förenklad fotokemisk jämvikt och emissionsschablon "
                    "utan CEDVAL-vindtunnelvalidering eller dynamisk timvis 3D-NO₂-kemi."
                )
            if "luft.vindkomfort" in losare_set:
                antaganden.append(
                    "Vindkomfort (luft.vindkomfort, skiss): NEN 8100 / Lawson LDDC redovisas i avsaknad av "
                    "svensk norm och utan CEDVAL-vindtunnelvalidering."
                )
            skalnot = _skalfelsantagande(koord)
            if skalnot and skalnot not in antaganden:
                antaganden = [*antaganden, skalnot]
        if amne == "buller":
            from rapport.samlad import buller_uteslutningstext

            buller_notis = buller_uteslutningstext()
            if buller_notis not in antaganden:
                antaganden = [buller_notis, *antaganden]
            antaganden.append(
                "Nord2000-kärnan har NORD2000_KONFORM = False (33/80 godkända i testsvit grupp N); "
                "Rust-kärnan kör homogen atmosfär (ingen krökt ljudbana) och saknar årsmedelberäkning "
                "enligt VTT-R-02530-06 samt Lden."
            )
            antaganden = list(dict.fromkeys(antaganden))
        osaker_info = _sammanfatta_osaker_data_i_korning(
            utmapp, getattr(self.tjanst, "fragor", None), korning_id, res
        )
        if osaker_info is not None:
            notis = str(osaker_info["notis"])
            if notis not in antaganden:
                antaganden = [*antaganden, notis]
        post: dict[str, Any] = {
            "korning_id": korning_id,
            "fraga_id": res["fraga_id"],
            "beskrivning": res["beskrivning"],
            "kodversion": manifest.get("kodversion"),
            "manifest": "run.json",
            "manifest_sha256": sha256_fil(utmapp / "run.json"),
            "start": manifest.get("start"),
            "analyser": [
                {
                    "analys": t["analys"],
                    "losare": t["losare"],
                    "scenarier": sorted({r["scenario"] for r in t["rader"]}),
                }
                for t in analyser
            ],
            "jamforelser": jamforelser,
            "antaganden": antaganden,
            "scenarier": [s["id"] for s in res["scenarier"]],
        }
        if osaker_info is not None:
            post["osaker_data"] = osaker_info
        return post

    def _korningspost_samlad(
        self,
        korning_id: str,
        scenario: Mapping[str, Any] | None = None,
        *,
        projekt: str | None = None,
        amnen_filter: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Bygger körningspost för en samlad rapport (kan bära ett eller flera ämnen ur samma körning)."""
        from rapport.luftbelagg import LUFT_LOSARE
        from rapport.samlad import AMNESORDNING, amne_for_tabell_losare

        try:
            status = self.tjanst.korning_status(korning_id)
        except FlodenFel as exc:
            raise RapportFel(str(exc)) from exc
        if status["status"] != "klar":
            raise RapportFel(
                f"Körningen '{korning_id}' är inte klar (status {status['status']}); vänta med "
                "vanta innan rapporten skapas."
            )
        res = self.kalla._resultat(korning_id)  # noqa: SLF001
        tillatna = (
            {"dagsljus" if a == "sol" else a for a in amnen_filter}
            if amnen_filter
            else set(AMNESORDNING)
        )
        funna_amnen = {
            a_amne
            for t in res.get("tabeller", ())
            if (a_amne := amne_for_tabell_losare(str(t.get("losare", "")))) in tillatna
        }
        if not funna_amnen:
            raise RapportFel(
                f"Körningen '{korning_id}' har ingen körbar analys för den samlade rapporten."
            )
        analyser = [
            t
            for t in res["tabeller"]
            if amne_for_tabell_losare(str(t.get("losare", ""))) in funna_amnen
        ]
        utmapp = self.kalla.utmapp(korning_id)
        manifest = json.loads((utmapp / "run.json").read_text(encoding="utf-8"))
        jamforelser: list[dict[str, Any]] = []
        for j in res["jamforelser"]:
            if not any(j["analys"] == t["analys"] for t in analyser):
                continue
            if scenario is not None:
                if j["fore"] == scenario["fore"] and j["efter"] in scenario["efter"]:
                    jamforelser.append({k: j[k] for k in ("namn", "analys", "utdata", "fore", "efter", "troskel")})
            else:
                jamforelser.append({k: j[k] for k in ("namn", "analys", "utdata", "fore", "efter", "troskel")})
        if scenario is not None and not jamforelser and res.get("jamforelser"):
            # Om körningen har jämförelser men ingen matchar beställningens scenario: behåll läget idag bara om ren nulägeskörning.
            pass
        koord = self._geografi_koordinater(korning_id, projekt=projekt)
        antaganden: list[str] = []
        spatial_analyser = [
            t["analys"]
            for t in analyser
            if amne_for_tabell_losare(str(t.get("losare", ""))) in ("skyfall", "dagsljus")
        ]
        if spatial_analyser:
            antaganden.extend(_antaganden(res, spatial_analyser, koordinater=koord))
        if "ekologi" in funna_amnen:
            from rapport.ekologibelagg import ekologiantaganden, skrivbord_antaganden
            from rapport.gyf_utci_belagg import gyf_antaganden

            self._forbered_ekologi_skrivbord(korning_id, utmapp, projekt=projekt)
            self._forbered_gyf_utci(
                korning_id, utmapp, amne="ekologi", projekt=projekt, scenario=scenario
            )
            eko_ant = ekologiantaganden(
                self.kalla,
                korning_id,
                {
                    t["analys"]: sorted({r["scenario"] for r in t["rader"]})
                    for t in analyser
                    if t["losare"] == "ekologi.konnektivitet"
                },
            )
            antaganden.extend([*eko_ant, *gyf_antaganden(utmapp), *skrivbord_antaganden(utmapp)])
        if "dagsljus" in funna_amnen:
            from rapport.gyf_utci_belagg import utci_antaganden

            self._forbered_gyf_utci(
                korning_id, utmapp, amne="dagsljus", projekt=projekt, scenario=scenario
            )
            antaganden.extend(utci_antaganden(utmapp))
        if "luft" in funna_amnen:
            from rapport.luftbelagg import luftantaganden

            mkn_map_s = {
                t["analys"]: sorted({r["scenario"] for r in t["rader"]})
                for t in analyser
                if t["losare"] == LUFT_LOSARE
            }
            if mkn_map_s:
                antaganden.extend(luftantaganden(self.kalla, korning_id, mkn_map_s))
            luft_losare_s = {str(t["losare"]) for t in analyser}
            if "luft.halt" in luft_losare_s:
                antaganden.append(
                    "3D-spridning (luft.halt, skiss): förenklad fotokemisk jämvikt och emissionsschablon "
                    "utan CEDVAL-vindtunnelvalidering."
                )
            if "luft.vindkomfort" in luft_losare_s:
                antaganden.append(
                    "Vindkomfort (luft.vindkomfort, skiss): NEN 8100 / Lawson LDDC utan svensk norm och "
                    "utan CEDVAL-vindtunnelvalidering."
                )
        if "buller" in funna_amnen:
            from rapport.samlad import buller_uteslutningstext

            antaganden.append(buller_uteslutningstext())
            antaganden.append(
                "Nord2000-kärnan har NORD2000_KONFORM = False (33/80 godkända i testsvit grupp N) och "
                "homogen atmosfär utan årsmedelberäkning enligt VTT-R-02530-06."
            )
        skalnot = _skalfelsantagande(koord)
        if skalnot:
            antaganden.append(skalnot)
        osaker_info = _sammanfatta_osaker_data_i_korning(
            utmapp, getattr(self.tjanst, "fragor", None), korning_id, res
        )
        if osaker_info is not None:
            antaganden.append(str(osaker_info["notis"]))
        post: dict[str, Any] = {
            "korning_id": korning_id,
            "fraga_id": res["fraga_id"],
            "beskrivning": res["beskrivning"],
            "kodversion": manifest.get("kodversion"),
            "manifest": "run.json",
            "manifest_sha256": sha256_fil(utmapp / "run.json"),
            "start": manifest.get("start"),
            "analyser": [
                {
                    "analys": t["analys"],
                    "losare": t["losare"],
                    "scenarier": sorted({r["scenario"] for r in t["rader"]}),
                }
                for t in analyser
            ],
            "jamforelser": jamforelser,
            "antaganden": list(dict.fromkeys(antaganden)),
            "scenarier": [s["id"] for s in res["scenarier"]],
        }
        if osaker_info is not None:
            post["osaker_data"] = osaker_info
        return post

    def _metoder(
        self, korningar: Sequence[Mapping[str, Any]], *, amne: str | None = None
    ) -> list[dict[str, Any]]:
        from rapport.gyf_utci_belagg import (
            GYF_LOSARE,
            UTCI_LOSARE,
            hitta_gyf_scenarier,
            hitta_utci_scenarier,
        )

        losare: dict[str, dict[str, Any]] = {}
        alla = {m["namn"]: m for m in self.tjanst.metoder_lista()["metoder"]}
        for k in korningar:
            for a in k["analyser"]:
                n = a["losare"]
                if n in losare:
                    continue
                info = alla.get(n, {})
                st = self.tjanst.metodstatus(n)
                losare[n] = {
                    "losare": n,
                    "visningsnamn": info.get("visningsnamn", n),
                    "version": info.get("version"),
                    "status": st["status"],
                    "underlag": st["underlag"],
                    "anmarkning": st.get("anmarkning") or st.get("motivering"),
                }
            try:
                utmapp = self.kalla.utmapp(str(k["korning_id"]))
            except BelaggFel:
                continue
            if amne in (None, "ekologi", "samlad") and GYF_LOSARE not in losare and hitta_gyf_scenarier(utmapp):
                st = self.tjanst.metodstatus(GYF_LOSARE)
                losare[GYF_LOSARE] = {
                    "losare": GYF_LOSARE,
                    "visningsnamn": "Grönytefaktor (GYF)",
                    "version": "v1-skiss",
                    "status": st["status"],
                    "underlag": st["underlag"],
                    "anmarkning": st.get("anmarkning") or st.get("motivering"),
                }
            if amne in (None, "dagsljus", "samlad") and UTCI_LOSARE not in losare and hitta_utci_scenarier(utmapp):
                st = self.tjanst.metodstatus(UTCI_LOSARE)
                losare[UTCI_LOSARE] = {
                    "losare": UTCI_LOSARE,
                    "visningsnamn": "Termiskt mikroklimat (UTCI)",
                    "version": "v1-skiss",
                    "status": st["status"],
                    "underlag": st["underlag"],
                    "anmarkning": st.get("anmarkning") or st.get("motivering"),
                }
        return list(losare.values())

    def rendera_troskelkarta_bytes(
        self,
        korning_id: str,
        analys: str,
        scenario: str,
        troskel_m: float,
        *,
        utsnitt: Sequence[float] | None = None,
        rubrik: str | None = None,
        max_px: int = KART_PX,
    ) -> tuple[bytes, dict[str, Any]]:
        """Renderar deterministisk riskkarta för översvämmade ytor ≥ ``troskel_m`` (transparent under tröskeln)."""
        from rapport.figurer import (
            berakna_skalstock_m,
            bygg_skyfall_troskel_stil,
            formatera_troskel_text,
            rendera_skyfall_troskelkarta,
        )

        fragor = getattr(self.tjanst, "fragor", None)
        if fragor is None or not hasattr(fragor, "lager_raster"):
            raise RapportFel("Tröskelkarta kräver läsbart max_djup-raster ur körningen.")
        try:
            res = self.kalla._resultat(korning_id)  # noqa: SLF001
        except BelaggFel as exc:
            raise RapportFel(f"Kartan kunde inte ritas: {exc}") from exc
        lager_id = f"{analys}.{scenario}.max_djup"
        try:
            data = fragor.lager_raster(korning_id, lager_id)
        except Exception as exc:  # noqa: BLE001
            raise RapportFel(f"Tröskelkartan kunde inte ritas för lagret '{lager_id}': {exc}") from exc
        la = data["lager"]
        raster = np.asarray(data["raster"], dtype=np.float64)
        tak = None if data.get("tak") is None else np.asarray(data["tak"], dtype=bool)
        osak_raw = data.get("osaker_data")
        osak = None if osak_raw is None else np.asarray(osak_raw, dtype=np.uint8)
        h, b = raster.shape
        vatten_mask: NDArray[np.bool_] | None = None
        if hasattr(self.tjanst, "_vatten_mask_for_lager"):
            try:
                vm = self.tjanst._vatten_mask_for_lager(korning_id, la, (h, b))  # noqa: SLF001
                if vm is not None:
                    vatten_mask = np.asarray(vm, dtype=bool)
            except Exception as exc:  # noqa: BLE001
                _LOGG.warning(
                    "Kunde inte hämta vatten-/recipientmask för tröskelkarta (%s): %s",
                    korning_id,
                    exc,
                )
        r_sub, t_sub, v_sub, _m_sub, geo_sub = _beskar_lager(
            raster, tak, vatten_mask, None, la, utsnitt
        )
        o_sub = _beskar_osaker_data(osak, (h, b), la, utsnitt)
        byggnader = None
        if res.get("byggnader"):
            byggnader = res["byggnader"]["scenarier"].get(scenario)
        proj_poly = _projektpolygon_ring(fragor, korning_id)
        if proj_poly is None:
            p_tup = self.kalla.projektomrade_polygon(korning_id)
            if p_tup is not None:
                proj_poly = list(p_tup)
        losare = ""
        for tab in res.get("tabeller", []):
            if tab.get("analys") == analys:
                losare = str(tab.get("losare") or "")
                break
        metodstatus = str(self.tjanst.metodstatus(losare)["status"]) if losare else "skiss"
        skiss = metodstatus != "rapport"
        tr_f = float(troskel_m)
        stil = bygg_skyfall_troskel_stil(tr_f)
        vis_titel = rubrik or f"Översvämmade ytor ≥ {formatera_troskel_text(tr_f)}"
        anm = (
            "SKISS: metoden är inte klassad för formell kravprövning. Deterministisk fysikberäkning."
            if skiss
            else "Deterministisk fysikberäkning."
        )
        duk = rendera_skyfall_troskelkarta(
            r_sub,
            tr_f,
            titel=vis_titel,
            undertitel="SWEREF 99 18 00 · RH 2000",
            metodstatus="Skissunderlag" if skiss else "Rapportmetod",
            geo=geo_sub,
            byggnad_mask=t_sub,
            vatten_mask=v_sub if (v_sub is not None and bool(np.any(v_sub))) else None,
            osaker_data_mask=o_sub if (o_sub is not None and bool(np.any(o_sub > 0))) else None,
            byggnader_3011=byggnader,
            projektpolygon_3011=proj_poly,
            anmarkning=anm,
            kalla="Floden",
            karta_max_px=max_px,
            legend_placering="sida",
        )
        buf = io.BytesIO()
        duk.save(buf, format="PNG", optimize=True)
        png = buf.getvalue()
        vis_w = max(1, min(max_px, int(round(max_px * (geo_sub.bredd / max(geo_sub.bredd, geo_sub.hojd, 1))))))
        skalstock_m, _ = berakna_skalstock_m(geo_sub, vis_w)
        meta: dict[str, Any] = {
            "lager_id": lager_id,
            "scenario": scenario,
            "png_sha256": sha256_bytes(png),
            "norr": "uppat",
            "skalstock_m": int(skalstock_m),
            "enhet": "m",
            "skala": [
                {
                    "min": k.min_varde,
                    "max": k.max_varde,
                    "etikett": k.etikett,
                    "farg": list(k.farg),
                }
                for k in stil.klasser
            ],
            "cellstorlek_m": float(la["pixelstorlek_m"]),
            "kartutsnitt": [
                float(geo_sub.x_min),
                float(geo_sub.y_min),
                float(geo_sub.x_max),
                float(geo_sub.y_max),
            ],
            "metodstatus": metodstatus,
            "roll": "max_djup",
            "troskel_m": tr_f,
            "kartmotor": "floden_figurer",
            "figurstil": stil.namn,
            "utsnitt": None if utsnitt is None else [float(v) for v in utsnitt],
            "rubrik": vis_titel,
        }
        return png, meta

    def _med_kartdata(self, rapport_id: str, k: Karta) -> Karta:
        """Lägger kartans signerade dataavtryck (`meta['kartdata']`, R1) direkt efter att kartan ritats.

        Med giltig signatur jämför kontrollen inför export datan, inte bildpunkterna. Går datan inte
        att läsa, eller saknar servern hemlighet, finns ingen giltig signatur och kontrollen ritar om
        kartan som för äldre rapporter."""
        from rapport.kartdata import KartdataFel, kartdata, signera

        if "kartdata" in k.meta:
            return k
        try:
            kd = kartdata(
                self,
                korning_id=k.korning_id,
                analys=k.analys,
                typ=k.typ,
                scenario=k.scenario,
                lager_id=k.lager_id,
                meta=k.meta,
            )
        except KartdataFel as exc:
            _LOGG.warning("Kartan %s fick inget dataavtryck: %s", k.kart_id, exc)
            return k
        signatur = signera(
            {
                "rapport_id": rapport_id,
                "kart_id": k.kart_id,
                "korning_id": k.korning_id,
                "lager_id": k.lager_id,
                "typ": k.typ,
                "analys": k.analys,
                "scenario": k.scenario,
                "png_sha256": k.png_sha256,
                "avtryck": kd,
            }
        )
        ny_kd: dict[str, Any] = {**kd, "png_sha256": k.png_sha256}
        if signatur is not None:
            ny_kd["signatur"] = signatur
        return replace(k, meta={**k.meta, "kartdata": ny_kd})

    def _troskelkartor(
        self,
        rapport_id: str,
        korningar: Sequence[Mapping[str, Any]],
        troskel_m: float,
        *,
        sedda_id: set[str] | None = None,
    ) -> list[Karta]:
        """Skapar deterministiska tröskelkartor (typ='troskel') för skyfall vid ``troskel_m``."""
        mapp = self.arkiv.rapportmapp(rapport_id) / "kartor"
        mapp.mkdir(parents=True, exist_ok=True)
        ut: list[Karta] = []
        sedda: set[str] = set() if sedda_id is None else sedda_id
        for k in korningar:
            res = self.kalla._resultat(str(k["korning_id"]))  # noqa: SLF001
            losare_per_analys = {str(a["analys"]): str(a["losare"]) for a in k["analyser"]}
            if k["jamforelser"]:
                for j in k["jamforelser"]:
                    if j.get("utdata") != "max_djup":
                        continue
                    utsnitt = kartutsnitt(res, j)
                    scen = str(j["efter"])
                    rubrik = kartrubrik_text(
                        "skyfall",
                        "troskel",
                        scen,
                        str(j["fore"]),
                        scen,
                        roll="max_djup",
                        troskel_m=troskel_m,
                    )
                    png, meta = self.rendera_troskelkarta_bytes(
                        str(k["korning_id"]),
                        str(j["analys"]),
                        scen,
                        troskel_m,
                        utsnitt=utsnitt,
                        rubrik=rubrik,
                        max_px=KART_PX,
                    )
                    kart_id = f"{j['namn']}.troskel"
                    if kart_id in sedda:
                        kart_id = f"{j['namn']}_{k['korning_id']}.troskel"
                    sedda.add(kart_id)
                    fil = f"kartor/{kart_id}.png"
                    (mapp / f"{kart_id}.png").write_bytes(png)
                    ut.append(
                        Karta(
                            kart_id=kart_id,
                            korning_id=str(k["korning_id"]),
                            jamforelse=str(j["namn"]),
                            analys=str(j["analys"]),
                            lager_id=str(meta["lager_id"]),
                            typ="troskel",
                            scenario=str(meta["scenario"]),
                            fil=fil,
                            png_sha256=str(meta["png_sha256"]),
                            bildtext=bildtext_lagrad(
                                "skyfall",
                                "troskel",
                                j,
                                meta,
                                losare_per_analys.get(str(j["analys"]), ""),
                                str(k["korning_id"]),
                                roll="max_djup",
                                troskel_m=troskel_m,
                            ),
                            meta={
                                key: meta[key]
                                for key in (
                                    "norr",
                                    "skalstock_m",
                                    "enhet",
                                    "skala",
                                    "cellstorlek_m",
                                    "kartutsnitt",
                                    "metodstatus",
                                    "roll",
                                    "troskel_m",
                                    "kartmotor",
                                    "figurstil",
                                    "utsnitt",
                                    "rubrik",
                                )
                            },
                        )
                    )
                continue

            kandidatlager = [
                la
                for la in res.get("lager", [])
                if la.get("analys") in losare_per_analys
                and la.get("typ") != "skillnad"
                and la.get("roll") == "max_djup"
            ]
            baslager = [la for la in kandidatlager if la.get("typ") == "bas"]
            valda_lager = baslager or kandidatlager
            for la in valda_lager:
                analys = str(la["analys"])
                scen = str(la["scenario"])
                j_bas = {
                    "namn": f"{analys}_max_djup_{scen}",
                    "analys": analys,
                    "utdata": "max_djup",
                    "fore": scen,
                    "efter": scen,
                }
                utsnitt = kartutsnitt(res, j_bas)
                rubrik = kartrubrik_text(
                    "skyfall",
                    "troskel",
                    scen,
                    scen,
                    scen,
                    roll="max_djup",
                    troskel_m=troskel_m,
                )
                png, meta = self.rendera_troskelkarta_bytes(
                    str(k["korning_id"]),
                    analys,
                    scen,
                    troskel_m,
                    utsnitt=utsnitt,
                    rubrik=rubrik,
                    max_px=KART_PX,
                )
                kart_id = f"{j_bas['namn']}.troskel"
                if kart_id in sedda:
                    kart_id = f"{j_bas['namn']}_{k['korning_id']}.troskel"
                sedda.add(kart_id)
                fil = f"kartor/{kart_id}.png"
                (mapp / f"{kart_id}.png").write_bytes(png)
                ut.append(
                    Karta(
                        kart_id=kart_id,
                        korning_id=str(k["korning_id"]),
                        jamforelse="",
                        analys=analys,
                        lager_id=str(meta["lager_id"]),
                        typ="troskel",
                        scenario=str(meta["scenario"]),
                        fil=fil,
                        png_sha256=str(meta["png_sha256"]),
                        bildtext=bildtext_lagrad(
                            "skyfall",
                            "troskel",
                            j_bas,
                            meta,
                            losare_per_analys.get(analys, ""),
                            str(k["korning_id"]),
                            roll="max_djup",
                            troskel_m=troskel_m,
                        ),
                        meta={
                            key: meta[key]
                            for key in (
                                "norr",
                                "skalstock_m",
                                "enhet",
                                "skala",
                                "cellstorlek_m",
                                "kartutsnitt",
                                "metodstatus",
                                "roll",
                                "troskel_m",
                                "kartmotor",
                                "figurstil",
                                "utsnitt",
                                "rubrik",
                            )
                        },
                    )
                )
        return [self._med_kartdata(rapport_id, k) for k in ut]

    def _kartor(
        self,
        rapport_id: str,
        amne: str,
        korningar: Sequence[Mapping[str, Any]],
        *,
        skyfall_troskel_m: float | None = None,
        projekt: str | None = None,
    ) -> list[Karta]:
        from rapport.samlad import amne_for_korning, amne_for_tabell_losare

        mapp = self.arkiv.rapportmapp(rapport_id) / "kartor"
        mapp.mkdir(parents=True, exist_ok=True)
        ut: list[Karta] = []
        gjorda_bas: set[tuple[Any, ...]] = set()
        sedda_id: set[str] = set()
        skyfall_korningar: list[Mapping[str, Any]] = []

        def _lagg_till_raster_karta(
            k: Mapping[str, Any],
            res: Mapping[str, Any],
            losare_per_analys: Mapping[str, str],
            la: Mapping[str, Any],
            la_amne: str,
        ) -> None:
            analys = str(la["analys"])
            roll = str(la["roll"])
            scen = str(la["scenario"])
            typ = str(la["typ"])
            j_bas = {
                "namn": f"{analys}_{roll}_{scen}",
                "analys": analys,
                "utdata": roll,
                "fore": scen,
                "efter": scen,
            }
            utsnitt = kartutsnitt(res, j_bas)
            nyckel = (k["korning_id"], analys, roll, scen, tuple(utsnitt or ()))
            if nyckel in gjorda_bas:
                return
            gjorda_bas.add(nyckel)
            rubrik = (
                _nulagesrubrik(la_amne)
                if roll in ("max_djup", "soltimmar", "stromtathet")
                else kartrubrik_text(la_amne, "bas", scen, scen, scen, roll=roll)
            )
            try:
                png, meta = self.tjanst.karta(
                    k["korning_id"],
                    analys,
                    typ=typ,
                    scenario=scen,
                    roll=roll,
                    utsnitt=utsnitt,
                    max_px=KART_PX,
                    rubrik=rubrik,
                )
            except FlodenFel as exc:
                raise RapportFel(f"Kartan kunde inte ritas: {exc}") from exc
            kart_id = f"{j_bas['namn']}.{typ}"
            if kart_id in sedda_id:
                kart_id = f"{j_bas['namn']}_{k['korning_id']}.{typ}"
            sedda_id.add(kart_id)
            fil = f"kartor/{kart_id}.png"
            (mapp / f"{kart_id}.png").write_bytes(png)
            eff_enhet = str(
                meta.get("enhet")
                or ("0–1" if roll == "svf" else ("dBA" if la_amne == "buller" else ""))
            )
            eff_skala = meta.get("skala") or ("45–70 dBA" if la_amne == "buller" else None)
            meta_for_bt = {**meta, "enhet": eff_enhet} if eff_enhet != meta.get("enhet") else meta
            ut.append(
                Karta(
                    kart_id=kart_id,
                    korning_id=str(k["korning_id"]),
                    jamforelse="",
                    analys=analys,
                    lager_id=str(meta["lager_id"]),
                    typ=typ,
                    scenario=str(meta["scenario"]),
                    fil=fil,
                    png_sha256=str(meta["png_sha256"]),
                    bildtext=bildtext_lagrad(
                        la_amne,
                        "bas",
                        j_bas,
                        meta_for_bt,
                        losare_per_analys.get(analys, ""),
                        str(k["korning_id"]),
                        roll=roll,
                    ),
                    meta={
                        key: meta[key]
                        for key in (
                            "norr",
                            "skalstock_m",
                            "enhet",
                            "skala",
                            "cellstorlek_m",
                            "kartutsnitt",
                            "metodstatus",
                            "roll",
                        )
                    }
                    | ({"enhet": eff_enhet} if eff_enhet else {})
                    | ({"skala": eff_skala} if eff_skala else {})
                    | {
                        key: meta[key]
                        for key in ("kartmotor", "figurstil", "kodversion")
                        if key in meta
                    }
                    | ({"enhet": EKOLOGI_ENHET} if la_amne == "ekologi" else {})
                    | {
                        "utsnitt": utsnitt,
                        "rubrik": rubrik,
                    },
                )
            )

        for k in korningar:
            res = self.kalla._resultat(k["korning_id"])  # noqa: SLF001
            losare_per_analys = {a["analys"]: a["losare"] for a in k["analyser"]}
            k_amnen = {
                a_amne
                for a in k["analyser"]
                if (a_amne := amne_for_tabell_losare(str(a.get("losare", "")))) is not None
            }
            if "skyfall" in k_amnen or amne == "skyfall":
                skyfall_korningar.append(k)
            if k["jamforelser"]:
                jfr_par: set[tuple[str, str]] = set()
                for j in k["jamforelser"]:
                    jfr_par.add((str(j["analys"]), str(j["utdata"])))
                    j_amne = (
                        amne_for_tabell_losare(losare_per_analys.get(j["analys"], ""))
                        if amne == "samlad"
                        else amne
                    ) or amne_for_korning(k)
                    utsnitt = kartutsnitt(res, j)
                    for typ, scen in (("bas", j["fore"]), ("scenario", j["efter"]), ("skillnad", j["efter"])):
                        if typ == "bas":
                            # Före-kartan är densamma för alla alternativ med samma utdataroll och utsnitt: en bild.
                            nyckel = (
                                k["korning_id"],
                                j["analys"],
                                j["utdata"],
                                j["fore"],
                                tuple(utsnitt or ()),
                            )
                            if nyckel in gjorda_bas:
                                continue
                            gjorda_bas.add(nyckel)
                        rubrik = kartrubrik_text(
                            j_amne, typ, scen, j["fore"], j["efter"], roll=str(j.get("utdata") or "")
                        )
                        try:
                            png, meta = self.tjanst.karta(
                                k["korning_id"],
                                j["analys"],
                                typ=typ,
                                scenario=scen,
                                roll=j["utdata"],
                                utsnitt=utsnitt,
                                max_px=KART_PX,
                                rubrik=rubrik,
                            )
                        except FlodenFel as exc:
                            raise RapportFel(f"Kartan kunde inte ritas: {exc}") from exc
                        kart_id = f"{j['namn']}.{typ}"
                        if kart_id in sedda_id:
                            kart_id = f"{j['namn']}_{k['korning_id']}.{typ}"
                        sedda_id.add(kart_id)
                        fil = f"kartor/{kart_id}.png"
                        (mapp / f"{kart_id}.png").write_bytes(png)
                        ut.append(
                            Karta(
                                kart_id=kart_id,
                                korning_id=str(k["korning_id"]),
                                jamforelse=str(j["namn"]),
                                analys=str(j["analys"]),
                                lager_id=str(meta["lager_id"]),
                                typ=typ,
                                scenario=str(meta["scenario"]),
                                fil=fil,
                                png_sha256=str(meta["png_sha256"]),
                                bildtext=bildtext_lagrad(
                                    j_amne,
                                    typ,
                                    j,
                                    meta,
                                    losare_per_analys.get(j["analys"], ""),
                                    str(k["korning_id"]),
                                    roll=str(j.get("utdata") or meta.get("roll") or ""),
                                ),
                                meta={
                                    key: meta[key]
                                    for key in (
                                        "norr",
                                        "skalstock_m",
                                        "enhet",
                                        "skala",
                                        "cellstorlek_m",
                                        "kartutsnitt",
                                        "metodstatus",
                                        "roll",
                                    )
                                }
                                | {
                                    key: meta[key]
                                    for key in ("kartmotor", "figurstil", "kodversion")
                                    if key in meta
                                }
                                | (
                                    {
                                        "enhet": (
                                            EKOLOGI_KANSLIGHET_ENHET
                                            if str(j.get("utdata") or meta.get("roll") or "")
                                            == "kansighet"
                                            else EKOLOGI_ENHET
                                        )
                                    }
                                    if j_amne == "ekologi"
                                    else (
                                        {
                                            "enhet": meta.get("enhet") or "dBA",
                                            "skala": meta.get("skala") or "45–70 dBA",
                                        }
                                        if j_amne == "buller"
                                        else {}
                                    )
                                )
                                | {
                                    "utsnitt": utsnitt,
                                    "rubrik": rubrik,
                                },
                            )
                        )
                if amne == "samlad":
                    kand_samlad: list[Mapping[str, Any]] = []
                    for la in res.get("lager", []):
                        a_id = str(la.get("analys") or "")
                        roll = str(la.get("roll") or "")
                        if a_id not in losare_per_analys or la.get("typ") == "skillnad":
                            continue
                        if (a_id, roll) in jfr_par:
                            continue
                        la_amne = amne_for_tabell_losare(losare_per_analys.get(a_id, ""))
                        roller = _PRIMAR_KARTROLL.get(la_amne or "")
                        if roller is None or roll not in roller:
                            continue
                        kand_samlad.append(la)
                    bas_s = [la for la in kand_samlad if la.get("typ") == "bas"]
                    for la in bas_s or kand_samlad:
                        a_id = str(la["analys"])
                        la_amne = (
                            amne_for_tabell_losare(losare_per_analys.get(a_id, ""))
                            or amne_for_korning(k)
                        )
                        _lagg_till_raster_karta(k, res, losare_per_analys, la, la_amne)
                    ut.extend(
                        self._vsc_fasad_kartor(
                            mapp=mapp,
                            amne=amne,
                            k=k,
                            res=res,
                            sedda_id=sedda_id,
                        )
                    )
                continue

            # Läget idag (inga jämförelser): rendera nulägeskartor för ämnets primära resultatraster
            # så att nulägesrapporter alltid har kartfigurer enligt t.ex. SK-12 / SO-15.
            kandidatlager = []
            for la in res.get("lager", []):
                a_id = la.get("analys")
                if a_id not in losare_per_analys or la.get("typ") == "skillnad":
                    continue
                la_amne = (
                    amne_for_tabell_losare(losare_per_analys.get(str(a_id), ""))
                    if amne == "samlad"
                    else amne
                )
                roller = _PRIMAR_KARTROLL.get(la_amne or "")
                if roller is None or la.get("roll") not in roller:
                    continue
                kandidatlager.append(la)
            baslager = [la for la in kandidatlager if la.get("typ") == "bas"]
            valda_lager = baslager or kandidatlager
            for la in valda_lager:
                analys = str(la["analys"])
                la_amne = (
                    amne_for_tabell_losare(losare_per_analys.get(analys, ""))
                    if amne == "samlad"
                    else amne
                ) or amne_for_korning(k)
                _lagg_till_raster_karta(k, res, losare_per_analys, la, la_amne)
            ut.extend(
                self._vsc_fasad_kartor(
                    mapp=mapp,
                    amne=amne,
                    k=k,
                    res=res,
                    sedda_id=sedda_id,
                )
            )
        if skyfall_troskel_m is not None and (amne == "skyfall" or (amne == "samlad" and skyfall_korningar)):
            ut.extend(
                self._troskelkartor(
                    rapport_id,
                    skyfall_korningar if amne == "samlad" else korningar,
                    float(skyfall_troskel_m),
                    sedda_id=sedda_id,
                )
            )
        har_jfr = any(bool(k.get("jamforelser")) for k in korningar)
        if amne == "samlad" or not har_jfr:
            ut.extend(
                self._projekt_analys_kartor(
                    mapp=mapp,
                    amne=amne,
                    korningar=korningar,
                    projekt=projekt,
                    sedda_id=sedda_id,
                )
            )
        return [self._med_kartdata(rapport_id, k) for k in ut]

    def _vsc_fasad_kartor(
        self,
        *,
        mapp: Path,
        amne: str,
        k: Mapping[str, Any],
        res: Mapping[str, Any],
        sedda_id: set[str],
    ) -> list[Karta]:
        """Renderar VSC-fasadpunkter (`vsc.csv`) via `self.tjanst.karta` för 100 % spårbarhet."""
        del res
        if amne not in ("samlad", "dagsljus"):
            return []
        fragor = getattr(self.tjanst, "fragor", None)
        if fragor is None or not hasattr(fragor, "korning_eller_none"):
            return []
        k_obj = fragor.korning_eller_none(str(k["korning_id"]))
        if k_obj is None:
            return []

        ut: list[Karta] = []
        vsc_analyser = [
            a
            for a in k.get("analyser", [])
            if str(a.get("losare", "")).startswith("dagsljus.vsc")
        ]
        for a in vsc_analyser:
            analys_id = str(a["analys"])
            for scen in tuple(a.get("scenarier") or ()):
                scen_s = str(scen)
                rubrik = kartrubrik_text(
                    "dagsljus", "bas", scen_s, scen_s, scen_s, roll="vsc_fasad"
                )
                typ_k = "bas" if scen_s in ("fore", "nulage") else "scenario"
                try:
                    png, meta = self.tjanst.karta(
                        str(k["korning_id"]),
                        analys_id,
                        typ=typ_k,
                        scenario=scen_s,
                        roll="vsc_fasad",
                        max_px=KART_PX,
                        rubrik=rubrik,
                    )
                except FlodenFel:
                    continue
                kart_id = f"{analys_id}_vsc_fasad_{scen_s}.{typ_k}"
                if kart_id in sedda_id:
                    kart_id = f"{analys_id}_vsc_fasad_{scen_s}_{k['korning_id']}.{typ_k}"
                sedda_id.add(kart_id)
                fil = f"kartor/{kart_id}.png"
                (mapp / f"{kart_id}.png").write_bytes(png)
                j_meta = {
                    "namn": kart_id,
                    "analys": analys_id,
                    "utdata": "vsc_fasad",
                    "fore": scen_s,
                    "efter": scen_s,
                }
                ut.append(
                    Karta(
                        kart_id=kart_id,
                        korning_id=str(k["korning_id"]),
                        jamforelse="",
                        analys=analys_id,
                        lager_id=str(meta["lager_id"]),
                        typ=typ_k,
                        scenario=scen_s,
                        fil=fil,
                        png_sha256=str(meta["png_sha256"]),
                        bildtext=bildtext_lagrad(
                            "dagsljus",
                            typ_k,
                            j_meta,
                            meta,
                            str(a.get("losare", "dagsljus.vsc_fasad")),
                            str(k["korning_id"]),
                            roll="vsc_fasad",
                        ),
                        meta={
                            key: meta[key]
                            for key in (
                                "norr",
                                "skalstock_m",
                                "enhet",
                                "skala",
                                "cellstorlek_m",
                                "metodstatus",
                                "roll",
                                "figurstil",
                                "kodversion",
                                "rubrik",
                            )
                            if key in meta
                        },
                    )
                )
        return ut

    def _projekt_analys_kartor(
        self,
        *,
        mapp: Path,
        amne: str,
        korningar: Sequence[Mapping[str, Any]],
        projekt: str | None,
        sedda_id: set[str],
    ) -> list[Karta]:
        """Renderar projektets sparade UTCI-, GYF- och Luft-skisskartor via `self.tjanst.karta`."""
        if amne not in ("samlad", "dagsljus", "ekologi", "luft") or not korningar:
            return []
        pm: Path | None = None
        for k in korningar:
            pm = self._hitta_projektmapp_for_korning(str(k["korning_id"]), projekt)
            if pm is not None:
                break
        if pm is None:
            return []

        from webb.analys_lagring import las_sparad_gyf, las_sparad_luft_skiss, las_sparad_utci
        from webb.gyf_utci import luft_skiss_vektorlager

        ut: list[Karta] = []
        ref_kid = str(korningar[0]["korning_id"])

        def _lagg_till_special(
            *,
            la_amne: str,
            roll: str,
            analys_namn: str,
            scen_s: str,
            losare_namn: str,
        ) -> None:
            typ_k = "bas" if scen_s in ("fore", "nulage") else "scenario"
            rubrik = kartrubrik_text(la_amne, "bas", scen_s, scen_s, scen_s, roll=roll)
            try:
                png, meta = self.tjanst.karta(
                    ref_kid,
                    analys_namn,
                    typ=typ_k,
                    scenario=scen_s,
                    roll=roll,
                    max_px=KART_PX,
                    rubrik=rubrik,
                )
            except FlodenFel:
                return
            kart_id = f"{analys_namn}_{scen_s}.{typ_k}"
            if kart_id in sedda_id:
                kart_id = f"{analys_namn}_{scen_s}_{len(ut)}.{typ_k}"
            sedda_id.add(kart_id)
            fil = f"kartor/{kart_id}.png"
            (mapp / f"{kart_id}.png").write_bytes(png)
            j_meta = {
                "namn": kart_id,
                "analys": analys_namn,
                "utdata": roll,
                "fore": scen_s,
                "efter": scen_s,
            }
            ut.append(
                Karta(
                    kart_id=kart_id,
                    korning_id=ref_kid,
                    jamforelse="",
                    analys=analys_namn,
                    lager_id=str(meta["lager_id"]),
                    typ=typ_k,
                    scenario=scen_s,
                    fil=fil,
                    png_sha256=str(meta["png_sha256"]),
                    bildtext=bildtext_lagrad(
                        la_amne,
                        typ_k,
                        j_meta,
                        meta,
                        losare_namn,
                        ref_kid,
                        roll=roll,
                    ),
                    meta={
                        key: meta[key]
                        for key in (
                            "norr",
                            "skalstock_m",
                            "enhet",
                            "skala",
                            "cellstorlek_m",
                            "metodstatus",
                            "roll",
                            "figurstil",
                            "kodversion",
                            "rubrik",
                        )
                        if key in meta
                    },
                )
            )

        # 1. UTCI (`utci_c.tif`)
        if amne in ("samlad", "dagsljus"):
            sparad_u = las_sparad_utci(pm)
            utci_scen = str(sparad_u.get("scenario") or "nulage") if sparad_u else "nulage"
            utci_tif = pm / "analys_resultat" / "utci" / utci_scen / "utci_c.tif"
            if not utci_tif.is_file():
                for cand in sorted((pm / "analys_resultat" / "utci").glob("*/utci_c.tif")):
                    utci_tif = cand
                    utci_scen = cand.parent.name
                    break
            if utci_tif.is_file():
                _lagg_till_special(
                    la_amne="dagsljus",
                    roll="utci_c",
                    analys_namn="utci_c",
                    scen_s=utci_scen,
                    losare_namn="mikroklimat.utci",
                )

        # 2. GYF (`ekologi_gyf`)
        if amne in ("samlad", "ekologi"):
            sparad_g = las_sparad_gyf(pm)
            if sparad_g is not None:
                _lagg_till_special(
                    la_amne="ekologi",
                    roll="gyf",
                    analys_namn="gyf",
                    scen_s=str(sparad_g.get("scenario") or "nulage"),
                    losare_namn="ekologi.gyf",
                )

        # 3. Luft-skiss (`luft_skiss`)
        if amne in ("samlad", "luft"):
            sparad_l = las_sparad_luft_skiss(pm)
            if sparad_l is not None:
                vektor = sparad_l.get("vektorlager") or luft_skiss_vektorlager(sparad_l)
                if isinstance(vektor, Mapping) and vektor.get("features"):
                    _lagg_till_special(
                        la_amne="luft",
                        roll="luft_skiss",
                        analys_namn="luft_skiss",
                        scen_s=str(sparad_l.get("scenario") or "nulage"),
                        losare_namn="luft.skiss",
                    )

        return ut

    def skapa(
        self,
        *,
        projekt: str,
        amne: str | None = None,
        amnen: Sequence[str] | None = None,
        korningar: Sequence[str],
        niva: int = 1,
        titel: str | None = None,
        fragor: Sequence[str] | None = None,
        villkor: Sequence[str] | None = None,
        mottagare: Sequence[Mapping[str, Any]] = (),
        ai_stod: bool = True,
        modell: str | None = None,
        ansvarig_utredare: str | None = None,
        av: str | None = None,
        installningar: Mapping[str, Any] | None = None,
        bestallning: Bestallning | str | None = None,
    ) -> Rapport:
        """Skapar rapporten. `installningar` (se `rapport.installningar.NYCKLAR`) läggs ovanpå
        förvalen och `[rapport]` i config.local.toml.

        `bestallning` (K30, objekt eller id) styr ämne, frågor, scenario och ingress; då anges
        varken `amne` eller `fragor` (de kommer ur beställningen)."""
        from buller.losare_k21 import RAPPORT_SPARRAD
        from rapport.bestallning import AMNE_TILL_RAPPORTAMNE
        from rapport.samlad import (
            KORBARA_AMNEN,
            RAPPORTAMNEN,
            amne_for_korning,
            ar_buller_amne,
            buller_avvisningsmeddelande,
            korning_amnen,
        )

        best: Bestallning | None = None
        if bestallning is not None:
            try:
                best = (
                    self.bestallningar.las(bestallning)
                    if isinstance(bestallning, str)
                    else bestallning
                )
            except BestallningFel as exc:
                raise RapportFel(str(exc)) from exc
            if best.skede != "skiss":
                raise RapportFel(
                    "Beställningen gäller skedet 'planunderlag' (nivå 2: bedömning mot "
                    "bedömningsgrunder, granskning och signering). Det kommer i R3; än finns "
                    "bara skissunderlag (skede 'skiss')."
                )
            if best.projekt != projekt:
                raise RapportFel(
                    f"Beställningen gäller projektet '{best.projekt}', inte '{projekt}'."
                )
            best_domaner = {
                AMNE_TILL_RAPPORTAMNE[a]
                for a in best.amnen
                if a in AMNE_TILL_RAPPORTAMNE
            }
            if RAPPORT_SPARRAD and amnen is not None and any(ar_buller_amne(a) for a in amnen):
                raise RapportFel(
                    f"Ämnet 'buller' har ingen skissrapport: {buller_avvisningsmeddelande()}"
                )
            req_amnen = [a for a in amnen if a != "samlad"] if amnen is not None else None
            req_domaner = (
                {AMNE_TILL_RAPPORTAMNE.get(a, a) for a in req_amnen}
                if req_amnen
                else set()
            )
            if amne is not None:
                if amne == "samlad":
                    if req_domaner:
                        if req_domaner != best_domaner:
                            raise RapportFel(
                                f"Beställningen gäller ämnena {', '.join(sorted(best_domaner))}, "
                                f"inte {', '.join(sorted(req_domaner))}."
                            )
                    elif best.rapportamne != "samlad" and best.rapportamne not in KORBARA_AMNEN:
                        raise RapportFel(
                            f"Beställningen gäller ämnet '{best.rapportamne}', inte '{amne}'."
                        )
                elif amne != best.rapportamne or (req_domaner and req_domaner != best_domaner):
                    raise RapportFel(
                        f"Beställningen gäller ämnet '{best.rapportamne}', inte '{amne}'."
                    )
            elif req_domaner and req_domaner != best_domaner:
                raise RapportFel(
                    f"Beställningen gäller ämnena {', '.join(sorted(best_domaner))}, "
                    f"inte {', '.join(sorted(req_domaner))}."
                )
            if fragor:
                raise RapportFel(
                    "Frågorna kommer ur beställningen; ange inte fragor när bestallning anges."
                )
            if amne is None:
                amne = best.rapportamne
            fragor = list(best.urval)
            amnen = req_amnen or list(best.amnen)
        elif amnen is not None:
            if RAPPORT_SPARRAD and any(ar_buller_amne(a) for a in amnen):
                raise RapportFel(
                    f"Ämnet 'buller' har ingen skissrapport: {buller_avvisningsmeddelande()}"
                )
            amnen = [a for a in amnen if a != "samlad"] or None
        if amne is None:
            raise RapportFel("Ange ämne (amne) eller en beställning (bestallning).")
        if niva != 1:
            raise RapportFel(
                "Bara nivå 1 (skissunderlag) finns i R1. Nivå 2 (publicerbart planunderlag med "
                "metodnotis och ansvarig utredare) kommer i R3."
            )
        if RAPPORT_SPARRAD and (ar_buller_amne(amne) or (amnen and any(ar_buller_amne(a) for a in amnen))):
            raise RapportFel(
                f"Ämnet 'buller' har ingen skissrapport: {buller_avvisningsmeddelande()}"
            )
        if amne not in RAPPORTAMNEN:
            raise RapportFel(
                f"Ämnet '{amne}' har ingen skissrapport än. Finns: {', '.join(RAPPORTAMNEN)}."
            )
        if not korningar:
            raise RapportFel("Ange minst en körning (korningar).")
        if not self.tjanst.rot.is_dir():
            raise RapportFel("Flodens rotmapp finns inte.")
        self.tjanst.kravs_rapportprojekt(projekt)
        posts = [
            self._korningspost(
                k,
                amne,
                None if best is None else best.scenario,
                projekt=projekt,
                amnen_filter=amnen,
            )
            for k in dict.fromkeys(korningar)
        ]
        prefix = AMNESPREFIX[amne]
        try:
            if fragor:
                valda: list[Fraga] = [self.katalog.hamta(f) for f in fragor]
            elif amne == "samlad":
                mal_amnen = (
                    tuple(dict.fromkeys("dagsljus" if a == "sol" else a for a in amnen))
                    if amnen
                    else tuple(
                        dict.fromkeys(a for post in posts for a in korning_amnen(post))
                    )
                )
                valda = [
                    f
                    for a_namn in mal_amnen
                    for f in self.katalog.for_amne(a_namn, villkor=villkor)
                ]
            else:
                valda = self.katalog.for_amne(amne, villkor=villkor)
        except FragekatalogFel as exc:
            raise RapportFel(str(exc)) from exc
        for f in valda:
            if f.id[:2] not in prefix:
                raise RapportFel(
                    f"Frågan {f.id} hör inte till ämnet {amne} ({'/'.join(prefix)}-xx)."
                )
        if not valda:
            raise RapportFel("Inga frågor ur katalogen matchar urvalet.")
        underlag_fn = getattr(self.tjanst.app, "korningsunderlag", None)
        for post in posts:
            # Vilket slags underlag körningen är (förslag, egen, demo): står i handlingsrutan (U2, K33 additivt).
            if underlag_fn is not None:
                post["underlag"] = underlag_fn(post["korning_id"])
        mott_lista = [Mottagare.fran_dict(m) for m in mottagare]
        if len({m.namn for m in mott_lista}) != len(mott_lista):
            raise RapportFel("Två mottagare har samma namn.")
        if (
            amne != "luft"
            and posts
            and PROJEKTOMRADE_NAMN not in {m.namn for m in mott_lista}
        ):
            spatial_posts = [p for p in posts if amne_for_korning(p) != "luft"]
            for p_sp in spatial_posts:
                kid0 = str(p_sp["korning_id"])
                proj_poly = self.kalla.projektomrade_polygon(kid0, projekt=projekt)
                if proj_poly is not None:
                    try:
                        res0 = self.kalla._resultat(kid0)  # noqa: SLF001
                    except BelaggFel:
                        res0 = {}
                    if _overlappar_lager(proj_poly, res0):
                        mott_lista.append(Mottagare(PROJEKTOMRADE_NAMN, proj_poly, "projektområdet"))
                        break
        mott = tuple(mott_lista)
        skapad = _nu()
        rid = (
            "r-"
            + sha256_bytes(
                json.dumps([projekt, amne, list(korningar), skapad, os.urandom(8).hex()]).encode()
            )[:12]
        )
        klass = self.policy.klass_for(DataKlass.OPPET, projekt).value
        try:
            inst = tillampa(
                tillampa(RapportInstallningar(), self.lokala_forval, self.resursmapp(rid)),
                installningar,
                self.resursmapp(rid),
                tillatna_rotter=self._tillatna_resursrotter,
            )
        except InstallningsFel as exc:
            raise RapportFel(str(exc)) from exc
        visningsprojekt = self.projektnamn(projekt)
        sparade_amnen = (
            tuple(dict.fromkeys("dagsljus" if a == "sol" else str(a) for a in amnen if a != "samlad"))
            if amne == "samlad" and amnen
            else None
        )
        rapport = Rapport(
            rapport_id=rid,
            niva=niva,
            amne=amne,
            projekt=projekt,
            titel=titel or f"{TITEL[amne]} – {visningsprojekt}",
            skapad=skapad,
            fragor=tuple(f.id for f in valda),
            korningar=tuple(posts),
            mottagare=mott,
            pastaenden=(),
            kartor=tuple(
                self._kartor(
                    rid,
                    amne,
                    posts,
                    skyfall_troskel_m=inst.skyfall_troskel_m,
                    projekt=projekt,
                )
            ),
            metoder=tuple(self._metoder(posts, amne=amne)),
            metodnotis={
                "ai_stod": bool(ai_stod),
                "modeller": [modell] if modell else [],
                "ansvarig_utredare": ansvarig_utredare,
            },
            dataklass=klass,
            handelser=(
                {
                    "tid": skapad,
                    "handelse": "skapad",
                    "av": av,
                    "modell": modell,
                    "detalj": f"{len(valda)} frågor, körningar {', '.join(korningar)}",
                },
            ),
            katalog={
                "fil": "docs/utredningar-stockholm/fragor.json",
                "granskningsdatum": self.katalog.granskningsdatum,
                "fragor": {f.id: f.till_dict() for f in valda},
            },
            installningar=inst,
            bestallning=best,
            amnen=sparade_amnen,
        )
        if best is not None:
            self.bestallningar.spara(best)
        self.arkiv.spara(rapport)
        return rapport

    # ------------------------------------------------------------------ beställning (K30)

    def bestallning_skapa(
        self,
        *,
        syfte: str,
        amnen: Sequence[str],
        projekt: str,
        skede: str = "skiss",
        mottagare_roll: str = "planhandlaggare",
        fragor: Sequence[str] = (),
        villkor: Sequence[str] = (),
        bara_med_underlag: bool = False,
        scenario: Mapping[str, Any] | None = None,
    ) -> Bestallning:
        """Skapar och sparar en beställning (K30). Urvalet av frågor beräknas ur katalogen."""
        self.tjanst.kravs_rapportprojekt(projekt)
        b = skapa_bestallning(
            self.katalog,
            syfte=syfte,
            skede=skede,
            mottagare_roll=mottagare_roll,
            amnen=amnen,
            projekt=projekt,
            fragor=fragor,
            villkor=villkor,
            bara_med_underlag=bara_med_underlag,
            scenario=scenario,
        )
        self.bestallningar.spara(b)
        return b

    def bestallning_hamta(self, bestallning_id: str) -> Bestallning:
        try:
            return self.bestallningar.las(bestallning_id)
        except BestallningFel as exc:
            raise RapportFel(str(exc)) from exc

    def andra_installningar(
        self, rapport_id: str, andringar: Mapping[str, Any], av: str | None = None
    ) -> RapportInstallningar:
        """Ändrar rapportens inställningar. Kontrollen nollställs; händelsen loggas utan sökvägar."""
        r = self.hamta(rapport_id)
        try:
            ny = tillampa(
                r.installningar,
                andringar,
                self.resursmapp(rapport_id),
                tillatna_rotter=self._tillatna_resursrotter,
            )
        except InstallningsFel as exc:
            raise RapportFel(str(exc)) from exc
        if ny == r.installningar:
            return ny
        from rapport.samlad import aktiva_amnen, korning_amnen

        andrade = [k for k, v in ny.till_dict().items() if r.installningar.till_dict()[k] != v]
        nya_kartor = r.kartor
        if "skyfall" in aktiva_amnen(r) and ny.skyfall_troskel_m != r.installningar.skyfall_troskel_m:
            bas_kartor = [k for k in r.kartor if k.typ != "troskel"]
            if ny.skyfall_troskel_m is not None:
                sedda = {k.kart_id for k in bas_kartor}
                sky_korningar = [kp for kp in r.korningar if "skyfall" in korning_amnen(kp)]
                bas_kartor.extend(
                    self._troskelkartor(
                        rapport_id,
                        sky_korningar or r.korningar,
                        float(ny.skyfall_troskel_m),
                        sedda_id=sedda,
                    )
                )
            nya_kartor = tuple(bas_kartor)
        self.arkiv.spara(
            r.med(
                installningar=ny,
                kartor=nya_kartor,
                kontroll=None,
                handelser=(
                    *r.handelser,
                    {
                        "tid": _nu(),
                        "handelse": "installningar_andrade",
                        "av": av,
                        "modell": None,
                        "detalj": ", ".join(andrade),
                    },
                ),
            )
        )
        return ny

    # ------------------------------------------------------------------ påståenden

    def hamta(self, rapport_id: str) -> Rapport:
        return self.arkiv.las(rapport_id)

    def lagg_till_pastaende(
        self,
        rapport_id: str,
        *,
        fraga_id: str,
        status: str,
        text: str,
        belagg: Sequence[str | Mapping[str, Any]] = (),
        fordjupning: str,
        mottagare: str | None = None,
        forutsattning: str | None = None,
        ansvarig_funktion: str | None = None,
        motivering: str | None = None,
        saknat_underlag: Sequence[str] = (),
        forfattare: str = "ai",
        modell: str | None = None,
        av: str | None = None,
    ) -> Pastaende:
        """Lägger till ett påstående. Vägrar (`PastaendeFel`) om ett belägg eller en regel brister."""
        from rapport.skisskontroll import pastaendefel  # cirkulär import undviks

        r = self.hamta(rapport_id)
        if fraga_id not in r.fragor:
            raise PastaendeFel(
                f"Frågan '{fraga_id}' ingår inte i rapporten. Rapportens frågor: "
                + ", ".join(r.fragor)
                + "."
            )
        if forfattare not in FORFATTARE:
            raise PastaendeFel(f"Okänd författare '{forfattare}'.")
        from rapport.samlad import aktiva_amnen, auto_korning_for_belagg

        aktiva = aktiva_amnen(r)
        hamtade = []
        korningar = [k["korning_id"] for k in r.korningar]
        for b in belagg:
            if isinstance(b, str):
                adress, kid = b, None
            else:
                adress, kid = str(b.get("adress", "")), b.get("korning_id")
            if kid is None:
                if len(korningar) == 1:
                    kid = korningar[0]
                else:
                    kid = auto_korning_for_belagg(r, adress)
                    if kid is None:
                        raise PastaendeFel(
                            f"Belägget '{adress}' saknar korning_id och rapporten har flera körningar."
                        )
            if kid not in korningar:
                raise PastaendeFel(f"Körningen '{kid}' ingår inte i rapporten.")
            if adress.startswith("gyf.") and "ekologi" not in aktiva:
                raise PastaendeFel(
                    f"Belägget '{adress}' hör till ämnet ekologi, inte '{r.amne}'."
                )
            if adress.startswith("utci.") and "dagsljus" not in aktiva:
                raise PastaendeFel(
                    f"Belägget '{adress}' hör till ämnet dagsljus, inte '{r.amne}'."
                )
            try:
                hamtade.append(
                    self.kalla.hamta(
                        adress,
                        str(kid),
                        r.mottagare_per_namn,
                        skyfall_troskel_m=r.installningar.skyfall_troskel_m,
                    )
                )
            except BelaggFel as exc:
                raise PastaendeFel(f"Belägget vägras: {exc}") from exc
        if len({b.adress for b in hamtade}) != len(hamtade):
            raise PastaendeFel("Samma belägg är angivet två gånger.")
        pid = f"p-{len(r.pastaenden) + 1:03d}"
        p = Pastaende(
            pastaende_id=pid,
            fraga_id=fraga_id,
            status=status,
            text=text.strip(),
            belagg=tuple(hamtade),
            fordjupning=fordjupning,
            mottagare=mottagare,
            forutsattning=forutsattning,
            ansvarig_funktion=ansvarig_funktion,
            motivering=motivering,
            saknat_underlag=tuple(s.strip() for s in saknat_underlag if s and s.strip()),
            forfattare=forfattare,
            modell=modell,
            tid=_nu(),
        )
        fel = statusfel(p) + textfel(p) + pastaendefel(p, r)
        if fel:
            raise PastaendeFel("Påståendet vägras:\n- " + "\n- ".join(fel))
        try:
            p.fylld_text()
        except PastaendeFel as exc:
            raise PastaendeFel(f"Påståendet vägras: {exc}") from exc
        modeller = list(r.metodnotis.get("modeller", []))
        if modell and modell not in modeller:
            modeller.append(modell)
        ny = r.med(
            pastaenden=(*r.pastaenden, p),
            resonemang=None,  # skrivet för andra påståenden; gäller inte längre
            kontroll=None,
            metodnotis={**r.metodnotis, "modeller": modeller},
            handelser=(
                *r.handelser,
                {
                    "tid": p.tid,
                    "handelse": "pastaende_tillagt",
                    "av": av,
                    "modell": modell,
                    "detalj": f"{pid} {fraga_id} {status}, {len(hamtade)} belägg, "
                    f"indata {hash_av(p.till_dict())[:12]}",
                },
            ),
        )
        self.arkiv.spara(ny)
        return p

    def ta_bort_pastaende(self, rapport_id: str, pastaende_id: str, av: str | None = None) -> None:
        r = self.hamta(rapport_id)
        kvar = tuple(p for p in r.pastaenden if p.pastaende_id != pastaende_id)
        if len(kvar) == len(r.pastaenden):
            raise RapportFel(f"Påståendet '{pastaende_id}' finns inte.")
        self.arkiv.spara(
            r.med(
                pastaenden=kvar,
                resonemang=None,
                kontroll=None,
                handelser=(
                    *r.handelser,
                    {
                        "tid": _nu(),
                        "handelse": "pastaende_borttaget",
                        "av": av,
                        "modell": None,
                        "detalj": pastaende_id,
                    },
                ),
            )
        )

    # ------------------------------------------------------------------ AI-skrivet resonemang

    def skriv_resonemang(
        self,
        rapport_id: str,
        modell: Any,
        *,
        skribent: str,
        granskare: str,
        max_token: int | None = None,
        av: str | None = None,
    ) -> dict[str, Any]:
        """Låter en språkmodell (`rapport.resonemang.Sprakmodell`) skriva den löpande texten i
        kapitlen Sammanfattning, Resultat, Analys och Diskussion ur rapportens påståenden.

        Texten lagras bara om hela kontrollen inför export går igenom med den. Annars behåller
        rapporten de fasta formuleringarna. Svaret säger vad som hände; det innehåller ingen text
        ur modellen och ingen nyckel. Kastar `ResonemangFel` om rapporten inte får skickas ut
        (dataklass, disposition) och `ModellFel` om modellen inte gick att nå alls."""
        from rapport import resonemang as rs
        from rapport.skisskontroll import kontrollera_skissrapport

        r = self.hamta(rapport_id)
        rs.kontrollera_forutsattningar(r)
        klass = self.policy.klass_for(DataKlass.OPPET, r.projekt).value
        if klass != DataKlass.OPPET.value:
            raise rs.ResonemangFel(
                f"Projektets data har dataklassen '{klass}'. Bara underlag i klassen 'oppet' "
                "skickas till en extern språkmodell."
            )
        res = rs.skriv(
            r,
            modell,
            skribent=skribent,
            granskare=granskare,
            max_token=rs.STANDARD_MAX_TOKEN if max_token is None else max_token,
        )
        svar: dict[str, Any] = {
            "leverantor": res.leverantor,
            "skribent": res.skribent,
            "granskare": res.granskare,
            "kapitel": [k for k in rs.KAPITEL if k in res.kapitel],
            "avvisade": dict(res.avvisade),
            "tokens": {"in": res.tokens_in, "ut": res.tokens_ut},
        }
        r = self.hamta(rapport_id)  # rapporten kan ha ändrats under anropen
        if res.pastaenden_sha256 != rs.pastaendehash(r):
            svar.update(status="avvisat", kapitel=[], fel=["Påståendena ändrades under skrivningen."])
            return svar
        ny = r.med(resonemang=res.till_dict() if res.kapitel else None, kontroll=None)
        fel: list[str] = []
        if res.kapitel:
            # Hela kontrollen ska gå igenom med texten. Gör den inte det, men går igenom utan,
            # är det texten som är felet: då behålls de fasta formuleringarna.
            med = kontrollera_skissrapport(ny, self)
            if not med["godkand"]:
                utan = kontrollera_skissrapport(r.med(resonemang=None), self)
                if utan["godkand"]:
                    fel = [str(f) for p in med["punkter"] for f in p["fel"]][:10]
                    ny = r.med(resonemang=None, kontroll=None)
        skrivet = ny.resonemang is not None
        svar["status"] = "skrivet" if skrivet else "avvisat"
        if not skrivet:
            svar["kapitel"] = []
        if fel:
            svar["fel"] = fel
        detalj = (
            f"{res.skribent}, granskad av {res.granskare}; kapitel: "
            f"{', '.join(svar['kapitel']) or 'inga'}; mall i: {', '.join(res.avvisade) or 'inga'}; "
            f"token in {res.tokens_in}, ut {res.tokens_ut}; prompt {res.prompt_sha256[:12]}"
        )
        modeller = list(ny.metodnotis.get("modeller", []))
        if skrivet:
            for mnamn in (res.skribent, res.granskare):
                if mnamn not in modeller:
                    modeller.append(mnamn)
        self.arkiv.spara(
            ny.med(
                metodnotis={**ny.metodnotis, "modeller": modeller},
                handelser=(
                    *ny.handelser,
                    {
                        "tid": _nu(),
                        "handelse": "resonemang_skrivet" if skrivet else "resonemang_avvisat",
                        "av": av,
                        "modell": res.skribent,
                        "detalj": detalj,
                    },
                ),
            )
        )
        return svar

    def ta_bort_resonemang(self, rapport_id: str, av: str | None = None) -> bool:
        """Tar bort det AI-skrivna resonemanget; rapporten följer då de fasta formuleringarna."""
        r = self.hamta(rapport_id)
        if r.resonemang is None:
            return False
        self.arkiv.spara(
            r.med(
                resonemang=None,
                kontroll=None,
                handelser=(
                    *r.handelser,
                    {
                        "tid": _nu(),
                        "handelse": "resonemang_borttaget",
                        "av": av,
                        "modell": None,
                        "detalj": "",
                    },
                ),
            )
        )
        return True

    # ------------------------------------------------------------------ kontroll och export

    def kontrollera(self, rapport_id: str, av: str | None = None) -> dict[str, Any]:
        from rapport.skisskontroll import kontrollera_skissrapport

        r = self.hamta(rapport_id)
        resultat = kontrollera_skissrapport(r, self)
        self.arkiv.spara(
            r.med(
                kontroll=resultat,
                handelser=(
                    *r.handelser,
                    {
                        "tid": resultat["tid"],
                        "handelse": "kontroll",
                        "av": av,
                        "modell": None,
                        "detalj": "godkänd" if resultat["godkand"] else "underkänd",
                    },
                ),
            )
        )
        return resultat

    def exportera(self, rapport_id: str, fmt: str, av: str | None = None) -> Path:
        from rapport.skissexport import ExportStoppad, TypsnittFel, skriv_pdf, skriv_word
        from rapport.skissmall import bygg_dokument

        if fmt not in ("word", "pdf"):
            raise RapportFel("format ska vara 'word' eller 'pdf'.")
        from webb.rapportjobb import ofullstandig_orsak

        # Ett rapportjobb som inte blev klart lämnar en halvfärdig rapport; den exporteras aldrig (3.6).
        orsak = ofullstandig_orsak(self.arkiv.mapp, self.hamta(rapport_id))
        if orsak is not None:
            raise RapportFel(
                f"Rapporten är ofullständig och kan inte exporteras: {orsak}. Skapa en ny rapport."
            )
        resultat = self.kontrollera(rapport_id, av=av)
        r = self.hamta(rapport_id)
        if not resultat["godkand"]:
            raise ExportStoppad(resultat)
        dok = bygg_dokument(r, self, korlogg_rader=self.korloggrader(r), med_resurser=True)
        mapp = self.arkiv.rapportmapp(rapport_id)
        andelse = "docx" if fmt == "word" else "pdf"
        namn = f"export/{rapport_id}.{andelse}"
        ut = mapp / namn
        ut.parent.mkdir(parents=True, exist_ok=True)
        tmp = ut.with_name(ut.name + ".tmp")
        try:
            if fmt == "word":
                skriv_word(dok, tmp, mapp)
            else:
                skriv_pdf(dok, tmp, mapp)
        except TypsnittFel as exc:
            tmp.unlink(missing_ok=True)
            raise RapportFel(str(exc)) from exc
        except ModuleNotFoundError as exc:
            raise RapportFel(
                f"Exporten kräver biblioteket {exc.name}. Installera det med: "
                'pip install -e ".[rapport]"'
            ) from exc
        os.replace(tmp, ut)
        bilaga_namn: str | None = None
        if r.installningar.bilaga_separat:
            from rapport.skissmall import bygg_bilagedokument

            bil_dok = bygg_bilagedokument(
                r, self, korlogg_rader=self.korloggrader(r), med_resurser=True
            )
            bilaga_namn = f"export/{rapport_id}_bilaga.{andelse}"
            bil_ut = mapp / bilaga_namn
            bil_tmp = bil_ut.with_name(bil_ut.name + ".tmp")
            try:
                if fmt == "word":
                    skriv_word(bil_dok, bil_tmp, mapp)
                else:
                    skriv_pdf(bil_dok, bil_tmp, mapp)
            except TypsnittFel as exc:
                bil_tmp.unlink(missing_ok=True)
                raise RapportFel(str(exc)) from exc
            os.replace(bil_tmp, bil_ut)
        post: dict[str, Any] = {
            "format": fmt,
            "fil": namn,
            "sha256": sha256_fil(ut),
            "tid": _nu(),
        }
        if bilaga_namn is not None:
            post["bilaga_fil"] = bilaga_namn
            post["bilaga_sha256"] = sha256_fil(mapp / bilaga_namn)
        typsnitt = [
            {"roll": roll, "familj": res.familj, "sha256": res.sha256}
            for roll, res in r.installningar.resurser().items()
            if roll.startswith("typsnitt")
        ]
        if typsnitt:
            post["typsnitt"] = typsnitt
        r = self.hamta(rapport_id)
        self.arkiv.spara(
            r.med(
                exporter=(*r.exporter, post),
                handelser=(
                    *r.handelser,
                    {
                        "tid": post["tid"],
                        "handelse": f"export_{fmt}",
                        "av": av,
                        "modell": None,
                        "detalj": f"{namn} sha256 {str(post['sha256'])[:12]}"
                        + "".join(
                            f", typsnitt {t['familj']} ({str(t['sha256'])[:12]})" for t in typsnitt
                        ),
                    },
                ),
            )
        )
        return ut

    def korloggrader(self, r: Rapport) -> list[dict[str, Any]]:
        """MCP-körloggens rader som rör rapporten (rapport-id) eller dess körningar."""
        if self.korlogg is None:
            return []
        kids = {k["korning_id"] for k in r.korningar}
        ut = []
        for rad in self.korlogg.las():
            if r.rapport_id in rad.get("rapport_id", []) or kids & set(rad.get("korning_id", [])):
                ut.append(rad)
        return ut

    def _tillgangliga_matvarden(
        self, korning_id: str, analys: str, scenario: str, kandidater: Sequence[str]
    ) -> list[str]:
        """Filtrerar mätvärdesnycklar till sådana som faktiskt finns som tal i körningen."""
        from rapport.belaggskalla import REGN_PARAMETRAR

        try:
            svar = self.tjanst.resultat_sammanfattning(
                korning_id, analys=analys, scenario=scenario, ruta=None, max_rader=500
            )
            rader = [r for t in svar["matvarden"] for r in t["rader"]]
        except Exception:  # noqa: BLE001
            return list(kandidater)
        if not rader:
            return []
        varden = rader[0].get("varden", {})
        par: Mapping[str, Any] = {}
        try:
            par = self.kalla.jobbparametrar(korning_id, analys, scenario)
        except Exception:  # noqa: BLE001
            par = {}

        def _ar_tal(val: Any) -> bool:
            return isinstance(val, int | float) and not isinstance(val, bool)

        har_raster: bool | None = None
        ut: list[str] = []
        for n in kandidater:
            if _ar_tal(varden.get(n)) or (n in REGN_PARAMETRAR and _ar_tal(par.get(n))):
                ut.append(n)
            elif n in SKYFALL_TROSKEL_M:
                if har_raster is None:
                    har_raster = self.kalla.har_max_djup_raster(korning_id, analys, scenario)
                if har_raster:
                    ut.append(n)
        return ut

    def adresser(self, r: Rapport) -> list[str]:
        """Beläggsadresser som går att använda i rapporten (jämförelser, mätvärden, mottagare)."""
        from rapport.samlad import aktiva_amnen

        if r.amne == "dagsljus":
            return self._adresser_dagsljus(r)
        if r.amne == "ekologi":
            return self._adresser_ekologi(r)
        if r.amne == "luft":
            return self._adresser_luft(r)
        if r.amne == "buller":
            return self._adresser_buller(r)
        if r.amne == "samlad":
            aktiva = aktiva_amnen(r)
            ut: list[str] = []
            if "skyfall" in aktiva:
                ut += self._adresser_skyfall(r)
            if "dagsljus" in aktiva:
                ut += self._adresser_dagsljus(r)
            if "ekologi" in aktiva:
                ut += self._adresser_ekologi(r)
            if "luft" in aktiva:
                ut += self._adresser_luft(r)
            if "buller" in aktiva:
                ut += self._adresser_buller(r)
            return list(dict.fromkeys(ut))
        return self._adresser_skyfall(r)

    def _adresser_skyfall(self, r: Rapport) -> list[str]:
        from rapport.belaggskalla import (
            JAMFORELSEMATT,
            MATTKATALOG,
            OMRADESSTATISTIK,
            VATTEN_MATVARDEN,
        )

        ut: list[str] = []
        inst = getattr(r, "installningar", None)
        tr_aktiv = inst is not None and getattr(inst, "skyfall_troskel_m", None) is not None
        for k in r.korningar:
            kid = str(k["korning_id"])
            vatten_analyser = {
                str(a["analys"])
                for a in k["analyser"]
                if str(a.get("losare", "")).startswith("vatten.")
            }
            if r.amne == "samlad" and not vatten_analyser:
                continue
            for j in k["jamforelser"]:
                if r.amne == "samlad" and str(j.get("analys")) not in vatten_analyser:
                    continue
                ut += [f"jamforelse.{j['namn']}.{m}" for m in JAMFORELSEMATT]
            for a in k["analyser"]:
                losare = str(a.get("losare", ""))
                if r.amne == "samlad" and not losare.startswith("vatten."):
                    continue
                katalog_nycklar = [
                    n.removeprefix("matvarde:")
                    for (los, n) in MATTKATALOG
                    if los == losare and n.startswith("matvarde:")
                ]
                kandidater = katalog_nycklar or list(VATTEN_MATVARDEN)
                for s in a["scenarier"]:
                    s_str = str(s)
                    a_str = str(a["analys"])
                    giltiga = self._tillgangliga_matvarden(kid, a_str, s_str, kandidater)
                    ut += [f"matvarde.{a_str}.{s_str}.{n}" for n in giltiga]
                    if losare.startswith("vatten.") and self.kalla.har_max_djup_raster(kid, a_str, s_str):
                        for m in r.mottagare:
                            ut += [
                                f"omrade.{m.namn}.{a_str}.{s_str}.max_djup.{st}"
                                for st in (
                                    "max",
                                    "medel",
                                    "yta_over_troskel_m2",
                                    "antal_byggnader_over_troskel",
                                )
                            ]
                        if tr_aktiv:
                            ut += [
                                f"omrade.{HELA_OMRADET_NAMN}.{a_str}.{s_str}.max_djup.{st}"
                                for st in (
                                    "max",
                                    "yta_over_troskel_m2",
                                    "antal_byggnader_over_troskel",
                                )
                            ]
            for m in r.mottagare:
                for j in k["jamforelser"]:
                    if r.amne == "samlad" and str(j.get("analys")) not in vatten_analyser:
                        continue
                    for s in (j["fore"], j["efter"]):
                        ut += [
                            f"omrade.{m.namn}.{j['analys']}.{s}.{j['utdata']}.{st}"
                            for st in ("max", "medel")
                        ]
                        if j["utdata"] == "max_djup" and self.kalla.har_max_djup_raster(
                            kid, str(j["analys"]), str(s)
                        ):
                            ut += [
                                f"omrade.{m.namn}.{j['analys']}.{s}.max_djup.{st}"
                                for st in ("yta_over_troskel_m2", "antal_byggnader_over_troskel")
                            ]
                    ut += [
                        f"omrade.{m.namn}.skillnad.{j['namn']}.{st}"
                        for st in (*OMRADESSTATISTIK, "max_okning")
                    ]
        return list(dict.fromkeys(ut))

    def _adresser_luft(self, r: Rapport) -> list[str]:
        """Beläggsadresser för luft (`luft.mkn`, `luft.halt`, `luft.vindkomfort` och `luft_skiss`)."""
        from rapport.belaggskalla import LUFT_HALT_MATT, LUFT_VIND_MATT
        from rapport.luftbelagg import LUFT_ADRESSMATT, LUFT_LOSARE

        halt_mv = [n.removeprefix("matvarde:") for (_l, n) in LUFT_HALT_MATT if n.startswith("matvarde:")]
        vind_mv = [n.removeprefix("matvarde:") for (_l, n) in LUFT_VIND_MATT if n.startswith("matvarde:")]
        ut: list[str] = []
        for k in r.korningar:
            for a in k["analyser"]:
                los = str(a["losare"])
                if los == LUFT_LOSARE:
                    for s in a["scenarier"]:
                        ut += [f"matvarde.{a['analys']}.{s}.{m}" for m in LUFT_ADRESSMATT]
                elif los == "luft.halt":
                    for s in a["scenarier"]:
                        ut += [f"matvarde.{a['analys']}.{s}.{m}" for m in halt_mv]
                elif los == "luft.vindkomfort":
                    for s in a["scenarier"]:
                        ut += [f"matvarde.{a['analys']}.{s}.{m}" for m in vind_mv]
        if r.korningar:
            pm = self._hitta_projektmapp_for_korning(str(r.korningar[0]["korning_id"]), r.projekt)
            if pm is not None:
                from webb.analys_lagring import las_sparad_luft_skiss

                if las_sparad_luft_skiss(pm) is not None:
                    ut += [
                        f"luft_skiss.standard.{m}"
                        for m in (
                            "no2_arsmedel_ug_m3",
                            "pm10_arsmedel_ug_m3",
                            "pm10_dygn_90_4_ug_m3",
                            "antal_segment",
                        )
                    ]
        return list(dict.fromkeys(ut))

    def _adresser_buller(self, r: Rapport) -> list[str]:
        """Beläggsadresser för buller (`buller.nord2000`, orienterande skissläge)."""
        from rapport.belaggskalla import BULLER_MATT, JAMFORELSEMATT

        mv = [n.removeprefix("matvarde:") for (_l, n) in BULLER_MATT if n.startswith("matvarde:")]
        ut: list[str] = []
        for k in r.korningar:
            buller_analyser = {
                str(a["analys"]) for a in k["analyser"] if str(a.get("losare", "")).startswith("buller.")
            }
            for j in k["jamforelser"]:
                if str(j.get("analys")) not in buller_analyser:
                    continue
                ut += [f"jamforelse.{j['namn']}.{m}" for m in JAMFORELSEMATT]
            for a in k["analyser"]:
                if not str(a.get("losare", "")).startswith("buller."):
                    continue
                for s in a["scenarier"]:
                    ut += [f"matvarde.{a['analys']}.{s}.{m}" for m in mv]
                    ut += [
                        f"omrade.hela_omradet.{a['analys']}.{s}.ekvivalent_ljudniva.{st}"
                        for st in ("max", "medel", "median")
                    ]
                    for m in r.mottagare:
                        ut += [
                            f"omrade.{m.namn}.{a['analys']}.{s}.ekvivalent_ljudniva.{st}"
                            for st in ("max", "medel", "median")
                        ]
        return list(dict.fromkeys(ut))

    def _adresser_ekologi(self, r: Rapport) -> list[str]:
        """Beläggsadresser för ekologi (se `rapport.ekologibelagg`, `rapport.gyf_utci_belagg` och `belaggskalla.EKOLOGI_MATT`)."""
        from rapport.belaggskalla import EKOLOGI_MATT
        from rapport.ekologibelagg import DELTAMATT, NATVERKSPARAMETRAR, skrivbord_adresser
        from rapport.gyf_utci_belagg import gyf_adresser

        mv = [n.removeprefix("matvarde:") for (_l, n) in EKOLOGI_MATT if n.startswith("matvarde:")]
        ut: list[str] = []
        for k in r.korningar:
            for a in k["analyser"]:
                if a["losare"] != "ekologi.konnektivitet":
                    continue
                for s in a["scenarier"]:
                    ut += [f"matvarde.{a['analys']}.{s}.{m}" for m in mv]
                    ut += [f"ekonatverk.{a['analys']}.{s}.{p}" for p in NATVERKSPARAMETRAR]
                for j in k["jamforelser"]:
                    if j["analys"] == a["analys"]:
                        ut += [
                            f"ekojamforelse.{a['analys']}.{j['fore']}.{j['efter']}.{m}" for m in DELTAMATT
                        ]
            with contextlib.suppress(BelaggFel):
                kmapp = self.kalla.utmapp(str(k["korning_id"]))
                ut += gyf_adresser(kmapp)
                ut += skrivbord_adresser(kmapp)
        return list(dict.fromkeys(ut))

    def _adresser_dagsljus(self, r: Rapport) -> list[str]:
        """Beläggsadresser för dagsljus och sol (se `rapport.fasadbelagg`, `rapport.gyf_utci_belagg` och `belaggskalla`)."""
        from rapport.fasadbelagg import JAMFORMATT, PARAMETRAR, PUNKTMATT
        from rapport.gyf_utci_belagg import utci_adresser

        ut: list[str] = []
        for k in r.korningar:
            for a in k["analyser"]:
                if a["losare"] == "dagsljus.soltimmar_mark":
                    for s in a["scenarier"]:
                        ut += [
                            f"omrade.hela_omradet.{a['analys']}.{s}.soltimmar.{st}"
                            for st in ("min", "medel", "median", "max", "yta_m2")
                        ]
                        for m in r.mottagare:
                            ut += [
                                f"omrade.{m.namn}.{a['analys']}.{s}.soltimmar.{st}"
                                for st in ("medel", "max", "min")
                            ]
                if a["losare"] == "dagsljus.vsc_fasad":
                    ut += [f"fasad.{a['analys']}.{p}" for p in PARAMETRAR]
                    for s in a["scenarier"]:
                        ut += [f"fasad.{a['analys']}.{s}.{m}" for m in PUNKTMATT]
            for j in k["jamforelser"]:
                ut += [
                    f"jamforelse.{j['namn']}.{m}"
                    for m in (
                        "max_okning", "max_minskning", "yta_okning_m2", "yta_minskning_m2",
                        "yta_minskning_over_<X>h_m2 (X heltal, t.ex. 1 eller 2)",
                    )
                ]  # fmt: skip
                for a in k["analyser"]:
                    if a["losare"] == "dagsljus.vsc_fasad":
                        ut += [
                            f"fasadjamforelse.{a['analys']}.{j['fore']}.{j['efter']}.{m}"
                            for m in JAMFORMATT
                        ]
                for m in r.mottagare:
                    ut += [
                        f"omrade.{m.namn}.skillnad.{j['namn']}.{st}"
                        for st in ("medel", "min", "yta_minskning_m2")
                    ]
            with contextlib.suppress(BelaggFel):
                ut += utci_adresser(self.kalla.utmapp(str(k["korning_id"])))
        return list(dict.fromkeys(ut))

    def lista(self, projekt: str | None = None) -> list[dict[str, Any]]:
        return [sammanfattning(r, self.arkiv) for r in self.arkiv.lista(projekt)]

    def planerarfigurer(self, r: Rapport, *, skriv_filer: bool = True) -> PlanerarFigurer:
        """Deterministiska planerarfigurer: berikade kartor, detaljzoom, tvärsektion och lågpunkter.

        Rör aldrig K33-fältet ``r.kartor`` (bevarar 100 % bakåtkompatibilitet och ``9/9``-kontroll).
        Returnerar tom ``PlanerarFigurer`` om körningens raster saknas (t.ex. i rena mocktester).
        """
        from rapport.figurer import (
            figurstil_for_lager,
            rendera_kartfigur,
            rendera_skyfall_troskelkarta,
            rita_sektionsfigur,
            rita_skuggmask_klockslag,
            rita_vaningsmatris_vsc,
        )
        from rapport.sprak import scenarionamn
        from testsvit.k1_io import GeoTransformInfo

        if not r.korningar:
            return PlanerarFigurer()
        fragor = getattr(self.tjanst, "fragor", None)
        if fragor is None or not hasattr(fragor, "lager_raster"):
            return PlanerarFigurer()

        kartmapp = self.arkiv.rapportmapp(r.rapport_id) / "kartor"
        if skriv_filer:
            kartmapp.mkdir(parents=True, exist_ok=True)

        # Identifiera par (bas + scenario) per jämförelse så de får bottenlegend för sida-vid-sida!
        par_kart_ids: set[str] = set()
        for kp in r.korningar:
            for j in kp.get("jamforelser", []):
                bas_k = next(
                    (
                        k
                        for k in r.kartor
                        if k.typ == "bas"
                        and k.korning_id == kp["korning_id"]
                        and k.analys == j["analys"]
                        and k.scenario == j["fore"]
                        and (not k.meta.get("roll") or k.meta.get("roll") == j["utdata"])
                    ),
                    None,
                )
                efter_k = next(
                    (
                        k
                        for k in r.kartor
                        if k.typ == "scenario"
                        and k.korning_id == kp["korning_id"]
                        and k.jamforelse == j["namn"]
                    ),
                    None,
                )
                if bas_k is not None and efter_k is not None:
                    par_kart_ids.add(bas_k.kart_id)
                    par_kart_ids.add(efter_k.kart_id)

        # För skyfall: deterministiska tröskelytor + lågpunkter P1–P3 + markhöjd + schaktflagga
        trosklar_fore: SkyfallsTroskelytor | None = None
        trosklar_efter: SkyfallsTroskelytor | None = None
        troskel_analys = ""
        lagpunkter: list[Lagpunkt] = []
        projekt_har_avgransning = False
        projekt_yta_okning_m2: float | None = None
        projekt_max_okning_m: float | None = None
        projekt_yta_minskning_m2: float | None = None
        projekt_cellstorlek_m = 1.0
        from rapport.samlad import aktiva_amnen, amne_for_karta, korning_for_amne

        aktiva = aktiva_amnen(r)
        skyfall_aktiv = "skyfall" in aktiva
        vald_troskel_m: float | None = r.installningar.skyfall_troskel_m if skyfall_aktiv else None
        vald_troskel_fore: TroskelMatning | None = None
        vald_troskel_efter: TroskelMatning | None = None
        schakt_artefakt: SchaktArtefakt | None = None
        schakt_inom_projekt = False
        projekt_max_djup_utan_schakt_m: float | None = None
        kontext_cache: dict[tuple[str, str], dict[str, Any]] = {}
        proj_m_glob = r.mottagare_per_namn.get(PROJEKTOMRADE_NAMN)

        def _kontext(kid: str, scen: str, la: Mapping[str, Any], h: int, b: int) -> dict[str, Any]:
            nyckel = (kid, scen)
            if nyckel in kontext_cache:
                return kontext_cache[nyckel]
            rutor = _k1_rutor_for(fragor, kid, scen)
            terrang = _las_terrang_mosaik(rutor, la, h, b)
            baskarta = _las_baskarta_linjer(rutor)
            floden = _las_flodesvagar(fragor, kid, scen) if skyfall_aktiv else []
            poly = _projektpolygon_ring(fragor, kid)
            if poly is None and proj_m_glob is not None:
                poly = list(proj_m_glob.polygon)
            ut_k = {
                "terrang": terrang,
                "baskarta": baskarta,
                "floden": floden,
                "projektpolygon": poly,
            }
            kontext_cache[nyckel] = ut_k
            return ut_k

        # Beräkna skyfalls-trösklar, projektpåverkan, schaktflagga & lågpunkter ur första skyfallskörningen
        if skyfall_aktiv:
            kp0 = korning_for_amne(r, "skyfall") or r.korningar[0]
            kid0 = str(kp0["korning_id"])
            proj_poly = (
                proj_m_glob.polygon
                if proj_m_glob is not None
                else self.kalla.projektomrade_polygon(kid0, projekt=r.projekt)
            )
            projekt_har_avgransning = proj_poly is not None or self.kalla.har_avgransning(kid0)
            an0 = next(
                (a for a in kp0.get("analyser", []) if str(a.get("losare", "")).startswith("vatten.")),
                None,
            )
            if an0 is not None:
                troskel_analys = str(an0["analys"])
                jf0 = next(
                    (
                        j
                        for j in kp0.get("jamforelser", [])
                        if j.get("analys") == troskel_analys and j.get("utdata") == "max_djup"
                    ),
                    None,
                )
                fore_s = str(jf0["fore"]) if jf0 is not None else (
                    str(an0["scenarier"][0]) if an0.get("scenarier") else None
                )
                efter_s = str(jf0["efter"]) if jf0 is not None else None
                if fore_s:
                    trosklar_fore = self.kalla.skyfall_trosklar(
                        kid0, troskel_analys, fore_s, polygon=proj_poly
                    )
                    if vald_troskel_m is not None:
                        vald_troskel_fore = self.kalla.skyfall_troskel_matning(
                            kid0,
                            troskel_analys,
                            fore_s,
                            vald_troskel_m,
                            polygon=proj_poly,
                            anvand_projektmask=True,
                        )
                if efter_s:
                    trosklar_efter = self.kalla.skyfall_trosklar(
                        kid0, troskel_analys, efter_s, polygon=proj_poly
                    )
                    if vald_troskel_m is not None:
                        vald_troskel_efter = self.kalla.skyfall_troskel_matning(
                            kid0,
                            troskel_analys,
                            efter_s,
                            vald_troskel_m,
                            polygon=proj_poly,
                            anvand_projektmask=True,
                        )
                if jf0 is not None and proj_poly is not None:
                    mott_eff: dict[str, Mottagare] = {
                        **r.mottagare_per_namn,
                        PROJEKTOMRADE_NAMN: Mottagare(
                            PROJEKTOMRADE_NAMN,
                            tuple((float(p[0]), float(p[1])) for p in proj_poly),
                            "projektområdet",
                        ),
                    }
                    with contextlib.suppress(BelaggFel):
                        b_ok = self.kalla.hamta(
                            f"omrade.{PROJEKTOMRADE_NAMN}.skillnad.{jf0['namn']}.yta_okning_m2",
                            kid0,
                            mott_eff,
                        )
                        projekt_yta_okning_m2 = float(b_ok.varde)
                        if b_ok.upplosning > 0.0:
                            projekt_cellstorlek_m = math.sqrt(float(b_ok.upplosning))
                    with contextlib.suppress(BelaggFel):
                        b_max = self.kalla.hamta(
                            f"omrade.{PROJEKTOMRADE_NAMN}.skillnad.{jf0['namn']}.max_okning",
                            kid0,
                            mott_eff,
                        )
                        projekt_max_okning_m = float(b_max.varde)
                    with contextlib.suppress(BelaggFel):
                        b_min = self.kalla.hamta(
                            f"omrade.{PROJEKTOMRADE_NAMN}.skillnad.{jf0['namn']}.yta_minskning_m2",
                            kid0,
                            mott_eff,
                        )
                        projekt_yta_minskning_m2 = float(b_min.varde)
                prim_s = efter_s or fore_s
                if prim_s:
                    pack = self.kalla._max_djup_data(  # noqa: SLF001
                        kid0, troskel_analys, prim_s, polygon=proj_poly
                    )
                    if pack is not None:
                        ras_p, tak_p, pm_p, geo_p, la_p, _, _ = pack
                        ktx_p = _kontext(kid0, prim_s, la_p, ras_p.shape[0], ras_p.shape[1])
                        vatten_mask_p: NDArray[np.bool_] | None = None
                        if hasattr(self.tjanst, "_vatten_mask_for_lager"):
                            try:
                                vm_p = self.tjanst._vatten_mask_for_lager(  # noqa: SLF001
                                    kid0, la_p, (ras_p.shape[0], ras_p.shape[1])
                                )
                                if vm_p is not None:
                                    vatten_mask_p = np.asarray(vm_p, dtype=bool)
                            except Exception as exc:  # noqa: BLE001
                                _LOGG.warning(
                                    "Kunde inte hämta vatten-/recipientmask för P1–P3/schakt (%s): %s",
                                    kid0,
                                    exc,
                                )
                        lagpunkter = self.kalla.skyfall_lagpunkter(
                            kid0,
                            troskel_analys,
                            prim_s,
                            mark_z=ktx_p["terrang"],
                            vatten_mask=vatten_mask_p,
                            polygon=proj_poly,
                        )
                        terrang_p = ktx_p["terrang"]
                        if terrang_p is not None:
                            schakt_hela = detektera_schakt_artefakt(
                                ras_p,
                                terrang_p,
                                geo_p,
                                tak_mask=tak_p,
                                vatten_mask=vatten_mask_p,
                                projekt_mask=None,
                            )
                            schakt_inom_p = (
                                detektera_schakt_artefakt(
                                    ras_p,
                                    terrang_p,
                                    geo_p,
                                    tak_mask=tak_p,
                                    vatten_mask=vatten_mask_p,
                                    projekt_mask=pm_p,
                                )
                                if pm_p is not None
                                else schakt_hela
                            )
                            if schakt_inom_p is not None:
                                schakt_artefakt = schakt_inom_p
                                schakt_inom_projekt = True
                                giltig_ej = (
                                    np.isfinite(ras_p)
                                    & np.isfinite(terrang_p)
                                    & (terrang_p >= SCHAKT_MARKHOJD_GRANS_M)
                                )
                                if tak_p is not None:
                                    giltig_ej &= ~tak_p
                                if vatten_mask_p is not None:
                                    giltig_ej &= ~vatten_mask_p
                                if pm_p is not None:
                                    giltig_ej &= pm_p
                                projekt_max_djup_utan_schakt_m = (
                                    float(np.max(ras_p[giltig_ej]))
                                    if bool(np.any(giltig_ej))
                                    else 0.0
                                )
                            elif schakt_hela is not None:
                                schakt_artefakt = schakt_hela
                                schakt_inom_projekt = False

        markorer_dict = [
            {"id": lp.id, "e_m": lp.e_m, "n_m": lp.n_m, "djup_m": lp.djup_m} for lp in lagpunkter
        ]

        kart_filer: dict[str, str] = {}
        detaljkartor: list[ExtraFigur] = []
        sektioner: list[ExtraFigur] = []
        gjorda_detalj: set[tuple[str, str]] = set()
        gjorda_sektion: set[str] = set()

        def _rendera_och_spara(
            *,
            filnamn: str,
            raster_sub: NDArray[np.float64],
            tak_sub: NDArray[np.bool_] | None,
            vatten_sub: NDArray[np.bool_] | None,
            mark_sub: NDArray[np.float64] | None,
            osaker_sub: NDArray[np.uint8] | None = None,
            geo: GeoTransformInfo,
            la: Mapping[str, Any],
            titel: str,
            undertitel: str,
            byggnader: Sequence[Mapping[str, Any]] | None,
            baskarta: Sequence[Sequence[Sequence[float]]],
            flodesvagar: Sequence[Sequence[Sequence[float]]],
            projektpolygon: Sequence[Sequence[float]] | None,
            markorer: Sequence[Mapping[str, Any]] | None,
            skiss: bool,
            run_hash: str,
            karta_max_px: int,
            legend_placering: str,
            troskel_m: float | None = None,
        ) -> tuple[str, str]:
            anm = (
                "SKISS: metoden är inte klassad för formell kravprövning. Deterministisk fysikberäkning."
                if skiss
                else "Deterministisk fysikberäkning."
            )
            if troskel_m is not None:
                duk = rendera_skyfall_troskelkarta(
                    raster_sub,
                    float(troskel_m),
                    titel=titel,
                    undertitel=undertitel,
                    metodstatus="Skissunderlag" if skiss else "Rapportmetod",
                    geo=geo,
                    byggnad_mask=tak_sub,
                    vatten_mask=(
                        vatten_sub
                        if (vatten_sub is not None and bool(np.any(vatten_sub)))
                        else None
                    ),
                    osaker_data_mask=(
                        osaker_sub
                        if (osaker_sub is not None and bool(np.any(osaker_sub > 0)))
                        else None
                    ),
                    byggnader_3011=byggnader,
                    projektpolygon_3011=projektpolygon,
                    baskarta_linjer_3011=baskarta or None,
                    markhojd_m=mark_sub,
                    flodesvagar_3011=flodesvagar or None,
                    markorer_3011=markorer or None,
                    run_hash=run_hash,
                    anmarkning=anm,
                    kalla="Floden",
                    karta_max_px=karta_max_px,
                    legend_placering="botten" if legend_placering == "botten" else "sida",
                )
            else:
                stil = figurstil_for_lager(la)
                duk = rendera_kartfigur(
                    raster_sub,
                    stil,
                    titel=titel,
                    undertitel=undertitel,
                    metodstatus="Skissunderlag" if skiss else "Rapportmetod",
                    geo=geo,
                    byggnad_mask=tak_sub,
                    vatten_mask=(
                        vatten_sub
                        if (vatten_sub is not None and bool(np.any(vatten_sub)))
                        else None
                    ),
                    osaker_data_mask=(
                        osaker_sub
                        if (osaker_sub is not None and bool(np.any(osaker_sub > 0)))
                        else None
                    ),
                    byggnader_3011=byggnader,
                    projektpolygon_3011=projektpolygon,
                    baskarta_linjer_3011=baskarta or None,
                    markhojd_m=mark_sub,
                    flodesvagar_3011=flodesvagar or None,
                    markorer_3011=markorer or None,
                    run_hash=run_hash,
                    anmarkning=anm,
                    kalla="Floden",
                    karta_max_px=karta_max_px,
                    legend_placering="botten" if legend_placering == "botten" else "sida",
                )
            buf = io.BytesIO()
            duk.save(buf, format="PNG", optimize=True)
            png_bytes = buf.getvalue()
            sha = sha256_bytes(png_bytes)
            rel_fil = f"kartor/{filnamn}"
            if skriv_filer:
                _skriv_bytes_om_andrad(kartmapp / filnamn, png_bytes)
            return rel_fil, sha

        for k in r.kartor:
            try:
                res = self.kalla._resultat(k.korning_id)  # noqa: SLF001
                data = fragor.lager_raster(k.korning_id, k.lager_id)
            except Exception:  # noqa: BLE001
                if (self.arkiv.rapportmapp(r.rapport_id) / k.fil).is_file():
                    kart_filer[k.kart_id] = k.fil
                continue
            la = data["lager"]
            raster = np.asarray(data["raster"], dtype=np.float64)
            tak = None if data.get("tak") is None else np.asarray(data["tak"], dtype=bool)
            osak_raw = data.get("osaker_data")
            osak = None if osak_raw is None else np.asarray(osak_raw, dtype=np.uint8)
            h, b = raster.shape
            sc_kontext = str(la.get("efter") if la.get("typ") == "skillnad" else la.get("scenario") or k.scenario)
            ktx = _kontext(k.korning_id, sc_kontext, la, h, b)
            byggnader = None
            if res.get("byggnader"):
                byggnader = res["byggnader"]["scenarier"].get(sc_kontext)
            k_amne = amne_for_karta(r, k)
            vatten_mask: NDArray[np.bool_] | None = None
            if hasattr(self.tjanst, "_vatten_mask_for_lager"):
                try:
                    vm = self.tjanst._vatten_mask_for_lager(k.korning_id, la, (h, b))  # noqa: SLF001
                    if vm is not None:
                        vatten_mask = np.asarray(vm, dtype=bool)
                except Exception as exc:  # noqa: BLE001
                    _LOGG.warning(
                        "Kunde inte hämta vatten-/recipientmask för kartvy (%s): %s",
                        k.korning_id,
                        exc,
                    )

            utsnitt = k.meta.get("utsnitt") or k.meta.get("kartutsnitt")
            r_sub, t_sub, v_sub, m_sub, geo_sub = _beskar_lager(
                raster, tak, vatten_mask, ktx["terrang"], la, utsnitt
            )
            o_sub = _beskar_osaker_data(osak, (h, b), la, utsnitt)
            skiss = str(k.meta.get("metodstatus") or "skiss") != "rapport"
            kp_post = next((x for x in r.korningar if x["korning_id"] == k.korning_id), {})
            run_hash = str(kp_post.get("manifest_sha256") or "")
            ar_par = k.kart_id in par_kart_ids
            vis_titel = str(k.meta.get("rubrik") or k.kart_id)
            if r.installningar.sbk:
                undertitel = (
                    f"{self.projektnamn(r.projekt)} · SWEREF 99 18 00"
                    if not ar_ra_uuid(self.projektnamn(r.projekt))
                    else "SWEREF 99 18 00 · RH 2000"
                )
            else:
                undertitel = f"Körning {k.korning_id} · EPSG:3011"

            troskel_k = float(k.meta["troskel_m"]) if k.typ == "troskel" and k.meta.get("troskel_m") is not None else None
            rel_fil, _sha = _rendera_och_spara(
                filnamn=f"{k.kart_id}_plan.png",
                raster_sub=r_sub,
                tak_sub=t_sub,
                vatten_sub=v_sub,
                mark_sub=m_sub,
                osaker_sub=o_sub,
                geo=geo_sub,
                la=la,
                titel=vis_titel,
                undertitel=undertitel,
                byggnader=byggnader,
                baskarta=ktx["baskarta"],
                flodesvagar=ktx["floden"] if (k_amne == "skyfall" and k.typ != "skillnad") else [],
                projektpolygon=ktx["projektpolygon"],
                markorer=markorer_dict if k_amne == "skyfall" else None,
                skiss=skiss,
                run_hash=run_hash,
                karta_max_px=520 if ar_par else 680,
                legend_placering="botten" if ar_par else "sida",
                troskel_m=troskel_k,
            )
            kart_filer[k.kart_id] = rel_fil

            # Automatisk inzoomad detaljkarta runt förslagsbyggnader / projektpolygon (+40 m)
            detalj_nyckel = (k.korning_id, k.analys)
            skall_detalj = (
                detalj_nyckel not in gjorda_detalj
                and k_amne in ("skyfall", "dagsljus")
                and (k.typ == "scenario" or (k.typ == "bas" and not kp_post.get("jamforelser")))
            )
            if skall_detalj:
                det_box = _detalj_utsnitt(
                    la=la,
                    byggnader=byggnader,
                    projektpolygon=ktx["projektpolygon"],
                    mottagare=r.mottagare,
                    oversikt_utsnitt=utsnitt,
                )
                if det_box is not None:
                    gjorda_detalj.add(detalj_nyckel)
                    dr, dt, dv, dm, dgeo = _beskar_lager(
                        raster, tak, vatten_mask, ktx["terrang"], la, det_box
                    )
                    do_sub = _beskar_osaker_data(osak, (h, b), la, det_box)
                    det_rubrik = (
                        f"Detaljkarta: största vattendjup {scenarionamn(sc_kontext)} förslaget"
                        if k_amne == "skyfall" and k.typ == "scenario"
                        else (
                            "Detaljkarta: största vattendjup (läget idag)"
                            if k_amne == "skyfall"
                            else f"Detaljkarta: soltimmar ({scenarionamn(sc_kontext)})"
                        )
                    )
                    det_fil, det_sha = _rendera_och_spara(
                        filnamn=f"detalj_{k.kart_id}.png",
                        raster_sub=dr,
                        tak_sub=dt,
                        vatten_sub=dv,
                        mark_sub=dm,
                        osaker_sub=do_sub,
                        geo=dgeo,
                        la=la,
                        titel=det_rubrik,
                        undertitel="Inzoomning runt förslag och närområde (+40 m kontext)",
                        byggnader=byggnader,
                        baskarta=ktx["baskarta"],
                        flodesvagar=ktx["floden"] if k_amne == "skyfall" else [],
                        projektpolygon=ktx["projektpolygon"],
                        markorer=markorer_dict if k_amne == "skyfall" else None,
                        skiss=skiss,
                        run_hash=run_hash,
                        karta_max_px=720,
                        legend_placering="sida",
                    )
                    det_text = (
                        "Inzoomad detaljkarta kring förslagsbyggnader och projektområde "
                        "(+40 m omgivande kontext) med vägkanter, höjdkurvor, byggnader och "
                        "markerade lågpunkter. Norr uppåt; skalstock i kartan."
                        if k_amne == "skyfall"
                        else "Inzoomad detaljkarta kring förslagsbyggnader och gårdsrum "
                        "(+40 m omgivande kontext). Norr uppåt; skalstock i kartan."
                    )
                    detaljkartor.append(
                        ExtraFigur(
                            fil=det_fil,
                            bildtext=det_text,
                            rubrik=det_rubrik,
                            typ="detalj",
                            sha256=det_sha,
                        )
                    )

            # Automatisk tvärsektion genom djupaste lågpunkt (P1) / nya byggnaden för skyfall
            if (
                k_amne == "skyfall"
                and k.analys not in gjorda_sektion
                and ktx["terrang"] is not None
                and (k.typ == "scenario" or (k.typ == "bas" and not kp_post.get("jamforelser")))
                and (lagpunkter or any(b.get("status") in ("ny", "andrad") for b in (byggnader or ())))
            ):
                gjorda_sektion.add(k.analys)
                fore_raster: NDArray[np.float64] | None = None
                efter_raster: NDArray[np.float64] | None = None
                jf_match = next(
                    (j for j in kp_post.get("jamforelser", []) if j.get("namn") == k.jamforelse),
                    None,
                )
                if jf_match is not None:
                    efter_raster = raster
                    with contextlib.suppress(Exception):
                        f_data = fragor.lager_raster(
                            k.korning_id, f"{k.analys}.{jf_match['fore']}.max_djup"
                        )
                        if np.asarray(f_data["raster"]).shape == raster.shape:
                            fore_raster = np.asarray(f_data["raster"], dtype=np.float64)
                else:
                    fore_raster = raster

                sek_data = _sampla_tvarsektion(
                    terrang=ktx["terrang"],
                    la=la,
                    djup_fore=fore_raster,
                    djup_efter=efter_raster,
                    tak=tak,
                    byggnader=byggnader,
                    lagpunkter=lagpunkter,
                )
                if sek_data is not None:
                    sek_img = rita_sektionsfigur(
                        sek_data["avstand_m"],
                        sek_data["mark_m"],
                        vatten_fore_m=sek_data["vatten_fore_m"],
                        vatten_efter_m=sek_data["vatten_efter_m"],
                        byggnad_mask=sek_data["byggnad_mask"],
                        byggnad_hojd_rh2000_m=sek_data["byggnad_hojd_m"],
                        byggnad_ny_mask=sek_data["byggnad_ny_mask"],
                        titel="Tvärsektion genom djupaste lågpunkt och bebyggelse",
                        undertitel=sek_data["undertitel"],
                        metodstatus="Skissunderlag" if skiss else "Rapportmetod",
                        markor_avstand_m=sek_data["p1_avstand_m"],
                        markor_etikett=sek_data["p1_id"],
                        run_hash=run_hash,
                        kalla="Floden",
                    )
                    buf_s = io.BytesIO()
                    sek_img.save(buf_s, format="PNG", optimize=True)
                    sek_bytes = buf_s.getvalue()
                    sek_sha = sha256_bytes(sek_bytes)
                    sek_namn = f"sektion_{k.analys}.png"
                    if skriv_filer:
                        _skriv_bytes_om_andrad(kartmapp / sek_namn, sek_bytes)
                    sektioner.append(
                        ExtraFigur(
                            fil=f"kartor/{sek_namn}",
                            bildtext=(
                                "Höjd- och vattensektion i RH 2000 genom den djupaste lågpunkten "
                                "och angränsande bebyggelse. Marklinje ur markmodellen, vattenyta "
                                "före och efter förslaget samt byggnadsblock."
                            ),
                            rubrik="Tvärsektion genom djupaste lågpunkt och bebyggelse",
                            typ="sektion",
                            sha256=sek_sha,
                        )
                    )

        dagsljusfigurer: list[ExtraFigur] = []
        utsatta_byggnader: tuple[ByggnadExponering, ...] = ()
        if "dagsljus" in aktiva:
            kp_dl = korning_for_amne(r, "dagsljus") or (
                r.korningar[0] if r.amne == "dagsljus" else None
            )
            if kp_dl is not None:
                kid_dl = str(kp_dl["korning_id"])
                run_hash_dl = str(kp_dl.get("manifest_sha256") or "")
                utmapp_dl: Path | None = None
                with contextlib.suppress(BelaggFel):
                    utmapp_dl = self.kalla.utmapp(kid_dl)
                res_dl: Mapping[str, Any] = {}
                with contextlib.suppress(BelaggFel):
                    res_dl = self.kalla._resultat(kid_dl)  # noqa: SLF001

                def _spara_dl_bild(
                    im: Any, filnamn: str, rubrik_f: str, bildtext_f: str, typ_f: str
                ) -> None:
                    buf_dl = io.BytesIO()
                    im.save(buf_dl, format="PNG", optimize=True)
                    png_dl = buf_dl.getvalue()
                    if skriv_filer:
                        _skriv_bytes_om_andrad(kartmapp / filnamn, png_dl)
                    dagsljusfigurer.append(
                        ExtraFigur(
                            fil=f"kartor/{filnamn}",
                            bildtext=bildtext_f,
                            rubrik=rubrik_f,
                            typ=typ_f,
                            sha256=sha256_bytes(png_dl),
                        )
                    )

                vsc_an = next(
                    (
                        a
                        for a in kp_dl.get("analyser", [])
                        if str(a.get("losare", "")).startswith("dagsljus.vsc")
                    ),
                    None,
                )
                scen_dl = ""
                if kp_dl.get("jamforelser"):
                    scen_dl = str(kp_dl["jamforelser"][0].get("efter") or "")
                if not scen_dl and vsc_an is not None and vsc_an.get("scenarier"):
                    scen_dl = str(vsc_an["scenarier"][0])

                if utmapp_dl is not None and vsc_an is not None and scen_dl:
                    vsc_analys = str(vsc_an["analys"])
                    vsc_filer = sorted((utmapp_dl / vsc_analys / scen_dl).glob("*/vsc.csv"))
                    if not vsc_filer and (utmapp_dl / vsc_analys / scen_dl / "vsc.csv").is_file():
                        vsc_filer = [utmapp_dl / vsc_analys / scen_dl / "vsc.csv"]
                    if not vsc_filer and vsc_an.get("scenarier"):
                        scen_dl = str(vsc_an["scenarier"][0])
                        vsc_filer = sorted((utmapp_dl / vsc_analys / scen_dl).glob("*/vsc.csv"))

                    if vsc_filer:
                        with contextlib.suppress(Exception):
                            fv_dl = las_fasadvarden(utmapp_dl, vsc_analys, scen_dl)
                            utsatta_byggnader = topp_utsatta_byggnader(fv_dl, limit=10)

                        plan_pkt: dict[tuple[float, float], dict[str, Any]] = {}
                        matris_agg: dict[tuple[int, str], list[float]] = {}
                        kand_f: list[tuple[float, float, float, int]] = []
                        for vf in vsc_filer:
                            with vf.open("r", encoding="utf-8", newline="") as fh_v:
                                for rad_v in csv.DictReader(fh_v):
                                    if rad_v.get("status", "ok") != "ok":
                                        continue
                                    txt_v = (rad_v.get("vsc_procent") or "").strip()
                                    if not txt_v:
                                        continue
                                    try:
                                        ex = float(rad_v["x_m"])
                                        ny = float(rad_v["y_m"])
                                        vsc_v = float(txt_v)
                                    except (KeyError, TypeError, ValueError):
                                        continue
                                    if not (math.isfinite(ex) and math.isfinite(ny) and math.isfinite(vsc_v)):
                                        continue
                                    vn_raw = (rad_v.get("vaning") or "").strip()
                                    if vn_raw.isdigit() and int(vn_raw) >= 1:
                                        vn = int(vn_raw)
                                    else:
                                        sv_v = str(rad_v.get("fasad_id", "")).rsplit(":", 1)[-1]
                                        vn = int(sv_v) if sv_v.isdigit() and int(sv_v) >= 1 else 1
                                    vst = (rad_v.get("vaderstreck") or "").strip() or "Alla"
                                    matris_agg.setdefault((vn, vst), []).append(vsc_v)
                                    pos_nyckel = (round(ex, 2), round(ny, 2))
                                    bef = plan_pkt.get(pos_nyckel)
                                    if bef is None or vsc_v < float(bef["varde"]):
                                        plan_pkt[pos_nyckel] = {
                                            "e_m": ex,
                                            "n_m": ny,
                                            "varde": vsc_v,
                                        }
                                    kand_f.append((vsc_v, ex, ny, vn))

                        if plan_pkt:
                            punkter_plan = list(plan_pkt.values())
                            kand_f.sort(key=lambda item: (item[0], item[3], item[1], item[2]))
                            valda_f: list[dict[str, Any]] = []
                            for _vsc_v, ex, ny, _vn in kand_f:
                                if any(
                                    math.hypot(ex - float(m_f["e_m"]), ny - float(m_f["n_m"])) < 6.0
                                    for m_f in valda_f
                                ):
                                    continue
                                valda_f.append(
                                    {"id": f"F{len(valda_f) + 1}", "e_m": ex, "n_m": ny}
                                )
                                if len(valda_f) >= 5:
                                    break

                            geo_f: GeoTransformInfo | None = None
                            h_f, b_f = 64, 64
                            tak_f: NDArray[np.bool_] | None = None
                            vm_f: NDArray[np.bool_] | None = None
                            mark_f: NDArray[np.float64] | None = None
                            baskarta_f: Sequence[Sequence[Sequence[float]]] = ()
                            poly_f: Sequence[Sequence[float]] | None = None
                            bygg_f: Sequence[Mapping[str, Any]] | None = None
                            if res_dl.get("byggnader"):
                                bygg_f = res_dl["byggnader"].get("scenarier", {}).get(scen_dl)
                            ref_la = next(
                                (
                                    la
                                    for la in res_dl.get("lager", [])
                                    if la.get("typ") != "skillnad"
                                    and (la.get("scenario") == scen_dl or not scen_dl)
                                ),
                                next(
                                    (
                                        la
                                        for la in res_dl.get("lager", [])
                                        if la.get("typ") != "skillnad"
                                    ),
                                    None,
                                ),
                            )
                            if ref_la is not None:
                                with contextlib.suppress(Exception):
                                    ref_d = fragor.lager_raster(kid_dl, str(ref_la["id"]))
                                    ref_ras = np.asarray(ref_d["raster"], dtype=np.float64)
                                    h_f, b_f = ref_ras.shape
                                    utb_f = ref_la["utbredning"]
                                    cell_f = float(ref_la["pixelstorlek_m"])
                                    geo_f = GeoTransformInfo(
                                        bredd=b_f,
                                        hojd=h_f,
                                        x_min=float(utb_f["x_min"]),
                                        y_max=float(utb_f["y_max"]),
                                        pixelstorlek_x=cell_f,
                                        pixelstorlek_y=cell_f,
                                        epsg=3011,
                                        dtype="float32",
                                    )
                                    if ref_d.get("tak") is not None:
                                        tak_f = np.asarray(ref_d["tak"], dtype=bool)
                                    if hasattr(self.tjanst, "_vatten_mask_for_lager"):
                                        vm_raw = self.tjanst._vatten_mask_for_lager(  # noqa: SLF001
                                            kid_dl, ref_la, (h_f, b_f)
                                        )
                                        if vm_raw is not None:
                                            vm_f = np.asarray(vm_raw, dtype=bool)
                                    ktx_f = _kontext(kid_dl, scen_dl, ref_la, h_f, b_f)
                                    mark_f = ktx_f["terrang"]
                                    baskarta_f = ktx_f["baskarta"]
                                    poly_f = ktx_f["projektpolygon"]

                            if geo_f is None:
                                xs_f = [float(p["e_m"]) for p in punkter_plan]
                                ys_f = [float(p["n_m"]) for p in punkter_plan]
                                pad_f = 25.0
                                x0_f, x1_f = min(xs_f) - pad_f, max(xs_f) + pad_f
                                y0_f, y1_f = min(ys_f) - pad_f, max(ys_f) + pad_f
                                cell_g = max(1.0, max(x1_f - x0_f, y1_f - y0_f) / 120.0)
                                b_f = max(24, int(math.ceil((x1_f - x0_f) / cell_g)))
                                h_f = max(24, int(math.ceil((y1_f - y0_f) / cell_g)))
                                geo_f = GeoTransformInfo(
                                    bredd=b_f,
                                    hojd=h_f,
                                    x_min=float(x0_f),
                                    y_max=float(y1_f),
                                    pixelstorlek_x=float(cell_g),
                                    pixelstorlek_y=float(cell_g),
                                    epsg=3011,
                                    dtype="float32",
                                )

                            rub_plan = f"Fasad-VSC per våning i BRE 209-klasser ({scenarionamn(scen_dl)})"
                            duk_plan = rendera_kartfigur(
                                np.full((h_f, b_f), np.nan, dtype=np.float64),
                                "dagsljus_vsc_bre",
                                titel=rub_plan,
                                undertitel="Värsta vånings-VSC per fasadpunkt · röda markörer F1–F5 visar lägst VSC",
                                metodstatus="Skissunderlag",
                                geo=geo_f,
                                byggnad_mask=tak_f,
                                vatten_mask=(
                                    vm_f if (vm_f is not None and bool(np.any(vm_f))) else None
                                ),
                                byggnader_3011=bygg_f,
                                projektpolygon_3011=poly_f,
                                baskarta_linjer_3011=baskarta_f or None,
                                markhojd_m=mark_f,
                                punkter_3011=punkter_plan,
                                markorer_3011=valda_f or None,
                                run_hash=run_hash_dl,
                                anmarkning="SKISS: BRE 209-klasser på K11-fasadpunkter (inga verkliga fönster).",
                                kalla="Floden",
                                karta_max_px=680,
                            )
                            _spara_dl_bild(
                                duk_plan,
                                f"vsc_fasad_bre_{scen_dl}.png",
                                rub_plan,
                                (
                                    f"Planvy över vertikal himmelskomponent (VSC) på fasader ({scenarionamn(scen_dl)}) "
                                    "klassad enligt BRE 209:s fyra nivåer. Markörerna F1–F5 pekar ut de mest skymda fasadpunkterna."
                                ),
                                "dagsljus_fasad",
                            )

                        if matris_agg:
                            kol_ordning = [
                                vst
                                for vst in ("N", "NÖ", "Ö", "SÖ", "S", "SV", "V", "NV", "Alla")
                                if any(k_m[1] == vst for k_m in matris_agg)
                            ]
                            van_lista = sorted({k_m[0] for k_m in matris_agg})
                            matris_rader = [
                                {
                                    "vaning": vn,
                                    "kolumn": vst,
                                    "vsc": sum(vals_m) / len(vals_m),
                                }
                                for (vn, vst), vals_m in matris_agg.items()
                                if vals_m
                            ]
                            rub_mat = f"Fasad-VSC per våning och väderstreck ({scenarionamn(scen_dl)})"
                            duk_mat = rita_vaningsmatris_vsc(
                                matris_rader,
                                kolumner=kol_ordning,
                                vaningar=van_lista,
                                titel=rub_mat,
                                undertitel="Medel-VSC (%) per våningsplan och fasadriktning i BRE 209-klasser",
                                metodstatus="Skissunderlag",
                                run_hash=run_hash_dl,
                                kalla="Floden",
                            )
                            _spara_dl_bild(
                                duk_mat,
                                f"vsc_vaningsmatris_{scen_dl}.png",
                                rub_mat,
                                (
                                    f"Våningsmatris för vertikal himmelskomponent (VSC, %) per våningsplan och "
                                    f"väderstreck ({scenarionamn(scen_dl)}), färgad enligt BRE 209:s fyra nivåer."
                                ),
                                "dagsljus_vaning",
                            )

                skugga_an = next(
                    (
                        a
                        for a in kp_dl.get("analyser", [])
                        if str(a.get("losare", "")) == "dagsljus.skuggmask_vid_klockslag"
                    ),
                    None,
                )
                if utmapp_dl is not None and skugga_an is not None:
                    sk_analys = str(skugga_an["analys"])
                    scen_sk = scen_dl or (
                        str(skugga_an["scenarier"][0]) if skugga_an.get("scenarier") else ""
                    )
                    sk_filer = sorted((utmapp_dl / sk_analys / scen_sk).glob("*/skuggmask.npy"))
                    if not sk_filer and skugga_an.get("scenarier"):
                        scen_sk = str(skugga_an["scenarier"][0])
                        sk_filer = sorted((utmapp_dl / sk_analys / scen_sk).glob("*/skuggmask.npy"))
                    if sk_filer:
                        with contextlib.suppress(Exception):
                            meta_sk0 = json.loads(
                                (sk_filer[0].parent / "skuggmask.json").read_text(encoding="utf-8")
                            )
                            cell_sk = float(meta_sk0["cellstorlek_m"])
                            klock_sk = [float(t) for t in meta_sk0["klockslag"]]
                            datum_sk = str(meta_sk0.get("datum") or "")
                            if len(sk_filer) == 1:
                                mask_sk = np.load(sk_filer[0])
                                geo_sk = GeoTransformInfo(
                                    bredd=int(mask_sk.shape[2]),
                                    hojd=int(mask_sk.shape[1]),
                                    x_min=float(meta_sk0["x_min_m"]),
                                    y_max=float(meta_sk0["y_max_m"]),
                                    pixelstorlek_x=cell_sk,
                                    pixelstorlek_y=cell_sk,
                                    epsg=3011,
                                    dtype="uint8",
                                )
                            else:
                                sk_delar = []
                                for sf in sk_filer:
                                    m_del = np.load(sf)
                                    j_del = json.loads(
                                        (sf.parent / "skuggmask.json").read_text(encoding="utf-8")
                                    )
                                    sk_delar.append((m_del, j_del))
                                x0_g = min(float(j_d["x_min_m"]) for _, j_d in sk_delar)
                                y1_g = max(float(j_d["y_max_m"]) for _, j_d in sk_delar)
                                x1_g = max(
                                    float(j_d["x_min_m"]) + m_d.shape[2] * cell_sk
                                    for m_d, j_d in sk_delar
                                )
                                y0_g = min(
                                    float(j_d["y_max_m"]) - m_d.shape[1] * cell_sk
                                    for m_d, j_d in sk_delar
                                )
                                bw_g = max(1, int(round((x1_g - x0_g) / cell_sk)))
                                bh_g = max(1, int(round((y1_g - y0_g) / cell_sk)))
                                mask_sk = np.full(
                                    (len(klock_sk), bh_g, bw_g), 255, dtype=np.uint8
                                )
                                for m_d, j_d in sk_delar:
                                    c_off = int(round((float(j_d["x_min_m"]) - x0_g) / cell_sk))
                                    r_off = int(round((y1_g - float(j_d["y_max_m"])) / cell_sk))
                                    mh_d, mw_d = m_d.shape[1], m_d.shape[2]
                                    gilt_d = m_d != 255
                                    slice_ut = mask_sk[
                                        : m_d.shape[0], r_off : r_off + mh_d, c_off : c_off + mw_d
                                    ]
                                    slice_ut[gilt_d] = m_d[gilt_d]
                                geo_sk = GeoTransformInfo(
                                    bredd=bw_g,
                                    hojd=bh_g,
                                    x_min=x0_g,
                                    y_max=y1_g,
                                    pixelstorlek_x=cell_sk,
                                    pixelstorlek_y=cell_sk,
                                    epsg=3011,
                                    dtype="uint8",
                                )
                            bygg_sk = (
                                res_dl["byggnader"].get("scenarier", {}).get(scen_sk)
                                if res_dl.get("byggnader")
                                else None
                            )
                            rub_sk = f"Klockslagsskuggor på mark ({scenarionamn(scen_sk)})"
                            duk_sk = rita_skuggmask_klockslag(
                                mask_sk,
                                klock_sk,
                                datum=datum_sk,
                                geo=geo_sk,
                                byggnader_3011=bygg_sk,
                                titel=rub_sk,
                                metodstatus="Skissunderlag",
                                run_hash=run_hash_dl,
                                kalla="Floden",
                            )
                            _spara_dl_bild(
                                duk_sk,
                                f"skuggmask_klockslag_{scen_sk}.png",
                                rub_sk,
                                (
                                    f"Ögonblickliga skuggmasker på marken ({scenarionamn(scen_sk)}) vid "
                                    "angivna klockslag (solbelyst mark jämfört med skuggad mark)."
                                ),
                                "dagsljus_skugga",
                            )

        return PlanerarFigurer(
            kart_filer=kart_filer,
            detaljkartor=tuple(detaljkartor),
            sektioner=tuple(sektioner),
            lagpunkter=tuple(lagpunkter),
            trosklar_fore=trosklar_fore,
            trosklar_efter=trosklar_efter,
            troskel_analys=troskel_analys,
            projekt_har_avgransning=projekt_har_avgransning,
            projekt_yta_okning_m2=projekt_yta_okning_m2,
            projekt_max_okning_m=projekt_max_okning_m,
            projekt_yta_minskning_m2=projekt_yta_minskning_m2,
            projekt_cellstorlek_m=projekt_cellstorlek_m,
            vald_troskel_m=vald_troskel_m,
            vald_troskel_fore=vald_troskel_fore,
            vald_troskel_efter=vald_troskel_efter,
            schakt_artefakt=schakt_artefakt,
            schakt_inom_projekt=schakt_inom_projekt,
            projekt_max_djup_utan_schakt_m=projekt_max_djup_utan_schakt_m,
            dagsljusfigurer=tuple(dagsljusfigurer),
            utsatta_byggnader=utsatta_byggnader,
        )


def _overlappar_lager(poly: Sequence[tuple[float, float]], res: Mapping[str, Any]) -> bool:
    """Sant om polygonens utsträckning överlappar minst ett rasterlager i körningen."""
    lager = res.get("lager") or []
    if not lager or len(poly) < 3:
        return False
    px0 = min(p[0] for p in poly)
    px1 = max(p[0] for p in poly)
    py0 = min(p[1] for p in poly)
    py1 = max(p[1] for p in poly)
    for la in lager:
        u = la.get("utbredning")
        if not isinstance(u, Mapping):
            continue
        if (
            px1 > float(u["x_min"])
            and px0 < float(u["x_max"])
            and py1 > float(u["y_min"])
            and py0 < float(u["y_max"])
        ):
            return True
    return False


def _nulagesrubrik(amne: str) -> str:
    """Kartrubrik i bilden för nulägeskartor (läget idag utan jämförelse mot förslag)."""
    return {
        "skyfall": "Största vattendjup – läget idag",
        "dagsljus": "Soltimmar på marken – läget idag",
        "ekologi": "Strömtäthet (flaskhalsar) – läget idag",
    }.get(amne, f"{TITEL.get(amne, amne)} – läget idag")


def kartutsnitt(res: Mapping[str, Any], j: Mapping[str, Any]) -> list[float] | None:
    """Samma utsnitt för före, efter och skillnad: där något syns, med marginal (minst 120 m).

    Kvadratiskt kring de synliga cellerna i alla tre lagren, inom lagrets utbredning."""
    lager = [
        la
        for la in res["lager"]
        if la["analys"] == j["analys"]
        and la["roll"] == j["utdata"]
        and (
            la["id"] == f"skillnad.{j['namn']}"
            or (la["typ"] != "skillnad" and la["scenario"] in (j["fore"], j["efter"]))
        )
    ]
    syn = [la.get("synlig_utbredning") for la in lager if la.get("synlig_utbredning")]
    if not syn:
        return None
    x0 = min(float(u["x_min"]) for u in syn)
    x1 = max(float(u["x_max"]) for u in syn)
    y0 = min(float(u["y_min"]) for u in syn)
    y1 = max(float(u["y_max"]) for u in syn)
    sida = max(120.0, 1.4 * max(x1 - x0, y1 - y0))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    u = lager[0]["utbredning"]
    sida = min(sida, float(u["x_max"]) - float(u["x_min"]), float(u["y_max"]) - float(u["y_min"]))
    ex0 = min(max(cx - sida / 2, float(u["x_min"])), float(u["x_max"]) - sida)
    ny0 = min(max(cy - sida / 2, float(u["y_min"])), float(u["y_max"]) - sida)
    return [round(ex0), round(ny0), round(ex0 + sida), round(ny0 + sida)]


def _rapportmapp_for(tjanst: FlodenTjanst) -> Path:
    app_mapp = getattr(tjanst.app, "rapportmapp", None)
    if app_mapp is not None:
        return Path(app_mapp)
    return tjanst.rot / STANDARD_RAPPORTMAPP


def _regnantagande(r: Mapping[str, Any]) -> str:
    """Formaterar ett regnantagande ur körningen utan att någonsin skriva 'None'."""
    delar: list[str] = []
    rapport = r.get("rapport")
    kalla = r.get("kalla")
    tabell = r.get("tabell")
    if rapport or kalla:
        namn = str(rapport or kalla)
        if tabell:
            namn += f" ({tabell})"
        delar.append(namn)
        if r.get("aterkomsttid_ar") is not None:
            delar.append(f"återkomsttid {_sv(r['aterkomsttid_ar'])} år")
        if r.get("varaktighet_min") is not None:
            delar.append(f"varaktighet {_sv(r['varaktighet_min'])} min")
        if r.get("regntyp"):
            delar.append(f"{r['regntyp']}regn")
        if r.get("klimatfaktor") is not None:
            delar.append(f"klimatfaktor {_sv(r['klimatfaktor'])} (uttrycklig parameter)")
        if r.get("regn_mm") is not None:
            delar.append(f"{_sv(round(float(r['regn_mm']), 1))} mm")
    else:
        if r.get("regn_mm") is not None:
            delar.append(f"angiven regnmängd {_sv(round(float(r['regn_mm']), 1))} mm")
        else:
            delar.append("angivet regn")
        if r.get("varaktighet_min") is not None:
            delar.append(f"varaktighet {_sv(r['varaktighet_min'])} min")
        if r.get("regntyp"):
            delar.append(f"{r['regntyp']}regn")
        if r.get("klimatfaktor") is not None:
            delar.append(f"klimatfaktor {_sv(r['klimatfaktor'])} (uttrycklig parameter)")
    return "Regn: " + ", ".join(delar) + "."


def _skalfelsantagande(koordinater: Mapping[str, Any] | None) -> str | None:
    """Deterministisk skalfelsnot när kommunen publicerar i annat EPSG än internt EPSG:3011."""
    if not isinstance(koordinater, Mapping):
        return None
    pub = koordinater.get("publicering_epsg")
    if pub is None:
        return None
    try:
        pub_int = int(pub)
        intern_int = int(koordinater.get("intern_epsg", 3011))
    except (TypeError, ValueError):
        return None
    if pub_int == intern_int:
        return None
    langd = koordinater.get("skalfel_langd_procent")
    yta = koordinater.get("skalfel_yta_procent")
    if (
        isinstance(langd, int | float)
        and not isinstance(langd, bool)
        and isinstance(yta, int | float)
        and not isinstance(yta, bool)
    ):
        langd_s = f"{float(langd):.2f}".replace(".", ",")
        yta_s = f"{float(yta):.2f}".replace(".", ",")
        return (
            f"Koordinatsystem och skalfel: kommunen publicerar i EPSG:{pub_int}, "
            f"Floden räknar i EPSG:{intern_int} (SWEREF 99 18 00). "
            f"Projektionens skalfel i området är {langd_s} % för längder och {yta_s} % för ytor."
        )
    return (
        f"Koordinatsystem: kommunen publicerar i EPSG:{pub_int}, "
        f"Floden räknar i EPSG:{intern_int} (SWEREF 99 18 00)."
    )


def _antaganden(
    res: Mapping[str, Any],
    analyser: Iterable[str],
    *,
    koordinater: Mapping[str, Any] | None = None,
) -> list[str]:
    """Antaganden som Floden själv har skrivit (regn, takvatten, avtappning; för dagsljus datum,
    tidssteg och avgränsningar ur lösarnas parametrar) för analyserna."""
    valda = set(analyser)
    ut: list[str] = []
    for a in res.get("antaganden", {}).get("analyser", []):
        if a.get("analys") in valda and str(a.get("losare", "")).startswith("dagsljus."):
            ut.append(_dagsljusantagande(a))
    for r in res.get("antaganden", {}).get("regn", []):
        if r.get("analys") in valda:
            ut.append(_regnantagande(r))
    for v in res.get("antaganden", {}).get("vatten", []):
        if v.get("analys") in valda:
            for nyckel in ("takvatten_text", "avtappning_text"):
                if v.get(nyckel):
                    ut.append(str(v[nyckel]) + ".")
    koord = koordinater or res.get("koordinater") or res.get("antaganden", {}).get("koordinater")
    skalnot = _skalfelsantagande(koord)
    if skalnot:
        ut.append(skalnot)
    return list(dict.fromkeys(ut))


def _dagsljusantagande(a: Mapping[str, Any]) -> str:
    """Dagsljuslösarens parametrar som en mening (Floden skriver, ur K0-manifestets parametrar)."""
    from rapport.sprak import datum_text

    p = a.get("parametrar", {})
    losare = str(a["losare"])
    delar: list[str] = []
    if losare == "dagsljus.soltimmar_mark":
        datum = [str(d) for d in (p.get("datum") or []) if str(d).strip()]
        datum_del = (
            " för " + ", ".join(datum_text(d, True) for d in datum)
            if datum
            else ""
        )
        detaljer: list[str] = []
        if p.get("steg_min") is not None:
            detaljer.append(f"tidssteg {_sv(p.get('steg_min'))} min")
        if p.get("azimutriktningar") is not None:
            detaljer.append(f"{_sv(p.get('azimutriktningar'))} riktningar")
        parentes = f" ({', '.join(detaljer)})" if detaljer else ""
        delar.append(f"Soltimmar på mark{datum_del}{parentes}")
    elif losare == "dagsljus.vsc_fasad":
        delar.append(
            "Vertikal himmelskomponent (VSC) vid fasadpunkter, mulen CIE-himmel, en punkt var "
            f"{_sv(p.get('fasad_steg_m'))} m längs fasaden och var {_sv(p.get('vaningshojd_m'))} m "
            f"i höjd, {_sv(p.get('hojd_over_golv_m'))} m över golv"
        )
    else:
        delar.append(f"{losare}")
    delar.append(
        f"cellstorlek {_sv(p.get('cellstorlek_m'))} m, påverkansradie ur högsta hinder "
        f"{_sv(p.get('hojd_max_m'))} m och lägsta solhöjd {_sv(p.get('h_min_grader'))} grader, "
        f"vegetation {'med' if p.get('vegetation') else 'utan'}"
    )
    return "; ".join(delar) + "."


def _skriv_bytes_om_andrad(mal: Path, data: bytes) -> None:
    if mal.is_file() and mal.read_bytes() == data:
        return
    mal.parent.mkdir(parents=True, exist_ok=True)
    tmp = mal.with_name(mal.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, mal)


def _k1_rutor_for(fragor: Any, korning_id: str, scenario: str) -> list[Path]:
    """K1-rutornas kataloger för (korning_id, scenario) via FragaTjanst."""
    if not (
        hasattr(fragor, "_hamta")
        and hasattr(fragor, "_sammanstallning")
        and hasattr(fragor, "_scenariorutor")
    ):
        return []
    try:
        k_obj = fragor._hamta(korning_id)  # noqa: SLF001
        s_dok = fragor._sammanstallning(k_obj)  # noqa: SLF001
        rutor_map, _varn = fragor._scenariorutor(k_obj, s_dok)  # noqa: SLF001
        if not rutor_map:
            return []
        sc_map = rutor_map.get(scenario) or next(iter(rutor_map.values()), {})
        return [Path(p) for p in sc_map.values() if Path(p).is_dir()]
    except Exception:  # noqa: BLE001
        return []


def _las_terrang_mosaik(
    rutor: Sequence[Path], la: Mapping[str, Any], h: int, b: int
) -> NDArray[np.float64] | None:
    """Läser bar markhöjd (``terrang.tif``, annars ``mark.tif``) på lagrets exakta rutnät."""
    from testsvit.k1_io import las_geotiff

    if not rutor:
        return None
    u = la["utbredning"]
    ox = float(u["x_min"])
    oy = float(u["y_max"])
    px = float(la["pixelstorlek_m"])
    ut = np.full((h, b), np.nan, dtype=np.float64)
    hittad = False
    for rmapp in rutor:
        fil = rmapp / "terrang.tif"
        if not fil.is_file():
            fil = rmapp / "mark.tif"
        if not fil.is_file():
            continue
        try:
            arr, geo = las_geotiff(fil)
        except Exception:  # noqa: BLE001
            continue
        z = np.asarray(arr, dtype=np.float64)
        th, tb = z.shape
        if (
            abs(geo.pixelstorlek_x - px) < 1e-6
            and abs(geo.pixelstorlek_y - px) < 1e-6
        ):
            c0 = int(round((geo.x_min - ox) / px))
            r0 = int(round((oy - geo.y_max) / px))
            rs, re_ = max(0, r0), min(h, r0 + th)
            cs, ce = max(0, c0), min(b, c0 + tb)
            if rs < re_ and cs < ce:
                sub = z[rs - r0 : re_ - r0, cs - c0 : ce - c0]
                ok = np.isfinite(sub)
                ut[rs:re_, cs:ce] = np.where(ok, sub, ut[rs:re_, cs:ce])
                hittad = hittad or bool(np.any(ok))
        else:
            # Allmän omsampling till lagrets cellcentra
            c_min = max(0, int(math.floor((geo.x_min - ox) / px)))
            c_max = min(b, int(math.ceil((geo.x_max - ox) / px)))
            r_min = max(0, int(math.floor((oy - geo.y_max) / px)))
            r_max = min(h, int(math.ceil((oy - geo.y_min) / px)))
            if c_min < c_max and r_min < r_max:
                es = ox + (np.arange(c_min, c_max, dtype=np.float64) + 0.5) * px
                ns = oy - (np.arange(r_min, r_max, dtype=np.float64) + 0.5) * px
                tc = np.clip(np.floor((es - geo.x_min) / geo.pixelstorlek_x).astype(int), 0, tb - 1)
                tr = np.clip(np.floor((geo.y_max - ns) / geo.pixelstorlek_y).astype(int), 0, th - 1)
                sub = z[np.ix_(tr, tc)]
                ok = np.isfinite(sub)
                ut[r_min:r_max, c_min:c_max] = np.where(ok, sub, ut[r_min:r_max, c_min:c_max])
                hittad = hittad or bool(np.any(ok))
    return ut if hittad else None


def _avkoda_gpkg_geom(blob: bytes) -> list[list[tuple[float, float]]]:
    """Avkodar linjer ur en OGC GeoPackage-geometriblob (LineString/MultiLineString/Polygon)."""
    if not blob or len(blob) < 8 or blob[:2] != b"GP":
        return []
    flags = blob[3]
    env_ind = (flags >> 1) & 0x07
    env_bytes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}.get(env_ind, 0)
    wkb_start = 8 + env_bytes
    if wkb_start >= len(blob):
        return []
    try:
        from shapely import wkb

        geom = wkb.loads(blob[wkb_start:])
    except Exception:  # noqa: BLE001
        return []
    ut: list[list[tuple[float, float]]] = []
    gtyp = getattr(geom, "geom_type", "")
    if gtyp == "LineString":
        pts = [(float(c[0]), float(c[1])) for c in geom.coords]
        if len(pts) >= 2:
            ut.append(pts)
    elif gtyp == "MultiLineString":
        for ls in geom.geoms:
            pts = [(float(c[0]), float(c[1])) for c in ls.coords]
            if len(pts) >= 2:
                ut.append(pts)
    elif gtyp == "Polygon":
        pts = [(float(c[0]), float(c[1])) for c in geom.exterior.coords]
        if len(pts) >= 2:
            ut.append(pts)
    return ut


def _las_baskarta_linjer(rutor: Sequence[Path]) -> list[list[tuple[float, float]]]:
    """Läser vägkanter/kantstenar ur ``brytlinjer.gpkg`` och ev. ``gator.gpkg`` i K1-rutorna."""
    ut: list[list[tuple[float, float]]] = []
    for rmapp in rutor:
        for filnamn in ("brytlinjer.gpkg", "gator.gpkg"):
            gpkg = rmapp / filnamn
            if not gpkg.is_file():
                continue
            try:
                conn = sqlite3.connect(f"file:{gpkg}?mode=ro", uri=True)
                try:
                    tabeller = [
                        str(r[0])
                        for r in conn.execute(
                            "SELECT table_name FROM gpkg_contents WHERE data_type = 'features'"
                        ).fetchall()
                    ]
                    for tab in tabeller:
                        if not re.fullmatch(r"[A-Za-z0-9_]+", tab):
                            continue
                        geom_kol = conn.execute(
                            "SELECT column_name FROM gpkg_geometry_columns WHERE table_name = ?",
                            (tab,),
                        ).fetchone()
                        if not geom_kol:
                            continue
                        gkol = str(geom_kol[0])
                        if not re.fullmatch(r"[A-Za-z0-9_]+", gkol):
                            continue
                        for (blob,) in conn.execute(
                            f'SELECT "{gkol}" FROM "{tab}" WHERE "{gkol}" IS NOT NULL LIMIT 3000'  # noqa: S608
                        ).fetchall():
                            if isinstance(blob, bytes | bytearray):
                                ut.extend(_avkoda_gpkg_geom(bytes(blob)))
                finally:
                    conn.close()
            except (sqlite3.Error, OSError, struct.error):
                continue
    return ut


def _las_flodesvagar(fragor: Any, korning_id: str, scenario: str) -> list[list[tuple[float, float]]]:
    """Läser deterministiska flödesvägar (GeoJSON) ur FragaTjanst om tillgängligt."""
    if not hasattr(fragor, "vektor"):
        return []
    try:
        fc = fragor.vektor(korning_id, scenario, "flodesvagar", min_yta_m2=100.0)
    except Exception:  # noqa: BLE001
        return []
    feats = fc.get("features", []) if isinstance(fc, Mapping) else []
    feats = sorted(
        feats,
        key=lambda f: -float((f.get("properties") or {}).get("uppstroms_yta_m2") or 0.0),
    )[:120]
    ut: list[list[tuple[float, float]]] = []
    for f in feats:
        geom = f.get("geometry") or {}
        gtyp = geom.get("type")
        coords = geom.get("coordinates") or []
        if gtyp == "LineString" and len(coords) >= 2:
            ut.append([(float(p[0]), float(p[1])) for p in coords])
        elif gtyp == "MultiLineString":
            for ls in coords:
                if len(ls) >= 2:
                    ut.append([(float(p[0]), float(p[1])) for p in ls])
    return ut


def _projektpolygon_ring(fragor: Any, korning_id: str) -> list[tuple[float, float]] | None:
    if not hasattr(fragor, "projekt_avgransning"):
        return None
    try:
        avgr = fragor.projekt_avgransning(korning_id)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(avgr, Mapping):
        return None
    gj = avgr.get("polygon_3011") or {}
    coords = gj.get("coordinates") if isinstance(gj, Mapping) else None
    if not coords:
        return None
    ring = coords[0] if gj.get("type") == "Polygon" else (coords[0][0] if gj.get("type") == "MultiPolygon" else None)
    if not ring or len(ring) < 3:
        return None
    return [(float(p[0]), float(p[1])) for p in ring]


def _sammanfatta_osaker_data_i_korning(
    utmapp: Path,
    fragor: Any,
    korning_id: str,
    res: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Sammanfattar förekomst av osäker höjddata (`osaker_data.tif` / härlett `osaker_data`-lager).

    Returnerar `None` när inga celler har klass 1 eller 2; annars dict med cellantal, andel och
    en tydlig svensk osäkerhetsnotis till rapportens antaganden och sammanfattning.
    """
    from testsvit.k1_io import las_geotiff

    saknar_k2 = 0
    paverkad_k1 = 0
    totalt = 0
    tifs = sorted(utmapp.rglob("osaker_data.tif")) if utmapp.is_dir() else []
    for fil in tifs:
        try:
            arr, _ = las_geotiff(fil)
        except Exception:  # noqa: BLE001
            continue
        u8 = np.where(np.isfinite(arr), np.clip(np.rint(arr), 0, 2), 0).astype(np.uint8)
        saknar_k2 += int(np.count_nonzero(u8 >= 2))
        paverkad_k1 += int(np.count_nonzero(u8 == 1))
        totalt += int(u8.size)

    if saknar_k2 == 0 and paverkad_k1 == 0 and fragor is not None and hasattr(fragor, "lager_raster"):
        for la in res.get("lager", ()):
            if not isinstance(la, Mapping) or la.get("roll") != "osaker_data":
                continue
            try:
                d = fragor.lager_raster(korning_id, str(la["id"]))
            except Exception:  # noqa: BLE001
                continue
            arr = np.asarray(d["raster"])
            u8 = np.where(np.isfinite(arr), np.clip(np.rint(arr), 0, 2), 0).astype(np.uint8)
            k2 = int(np.count_nonzero(u8 >= 2))
            k1 = int(np.count_nonzero(u8 == 1))
            if k2 > 0 or k1 > 0:
                saknar_k2 += k2
                paverkad_k1 += k1
                totalt += int(u8.size)

    osaker_tot = saknar_k2 + paverkad_k1
    if osaker_tot == 0:
        return None
    andel_pct = round(100.0 * osaker_tot / max(1, totalt), 2)
    delar: list[str] = []
    if saknar_k2 > 0:
        delar.append(
            f"{saknar_k2} celler saknar höjddata (klass 2, markerat med rött streckat raster; "
            "inga höjder har gissats)"
        )
    if paverkad_k1 > 0:
        delar.append(
            f"{paverkad_k1} celler ligger inom påverkansradie från höjdlucka (klass 1, "
            "ljusrött raster)"
        )
    notis = (
        f"Osäker höjddata (osaker_data, {andel_pct:.1f} % av analyserade celler): "
        + " och ".join(delar)
        + ". Resultat i dessa delar ska kontrolleras mot kompletterande höjddata."
    )
    return {
        "har_osaker_data": True,
        "saknar_hojd_celler": saknar_k2,
        "paverkad_av_lucka_celler": paverkad_k1,
        "totalt_celler": totalt,
        "osaker_andel_pct": andel_pct,
        "notis": notis,
    }


def _beskar_osaker_data(
    osak: NDArray[np.uint8] | None,
    form: tuple[int, int],
    la: Mapping[str, Any],
    utsnitt: Sequence[float] | None,
) -> NDArray[np.uint8] | None:
    """Beskär och nedsamplar `osaker_data`-mask exakt som `_beskar_lager`."""
    if osak is None or osak.shape != form:
        return None
    u = la["utbredning"]
    px = float(la["pixelstorlek_m"])
    ox_m, oy_m = float(u["x_min"]), float(u["y_max"])
    hojd_c, bredd_c = form
    c0, c1, r0, r1 = 0, bredd_c, 0, hojd_c
    if utsnitt is not None and len(utsnitt) == 4:
        x0, y0, x1, y1 = (float(v) for v in utsnitt)
        c0 = max(0, int(math.floor((x0 - ox_m) / px)))
        c1 = min(bredd_c, int(math.ceil((x1 - ox_m) / px)))
        r0 = max(0, int(math.floor((oy_m - y1) / px)))
        r1 = min(hojd_c, int(math.ceil((oy_m - y0) / px)))
        if c1 <= c0 or r1 <= r0:
            c0, c1, r0, r1 = 0, bredd_c, 0, hojd_c
    sub = osak[r0:r1, c0:c1]
    faktor = max(1, math.ceil(max(sub.shape) / 1400))
    if faktor > 1:
        sub = sub[::faktor, ::faktor]
    return sub if bool(np.any(sub > 0)) else None


def _beskar_lager(
    raster: NDArray[np.float64],
    tak: NDArray[np.bool_] | None,
    vatten: NDArray[np.bool_] | None,
    mark: NDArray[np.float64] | None,
    la: Mapping[str, Any],
    utsnitt: Sequence[float] | None,
) -> tuple[
    NDArray[np.float64],
    NDArray[np.bool_] | None,
    NDArray[np.bool_] | None,
    NDArray[np.float64] | None,
    Any,
]:
    """Beskär raster och hjälpmasker exakt till ``utsnitt`` med nedsampling vid mycket stora raster."""
    from testsvit.k1_io import GeoTransformInfo

    u = la["utbredning"]
    px = float(la["pixelstorlek_m"])
    ox_m, oy_m = float(u["x_min"]), float(u["y_max"])
    hojd_c, bredd_c = raster.shape
    c0, c1, r0, r1 = 0, bredd_c, 0, hojd_c
    if utsnitt is not None and len(utsnitt) == 4:
        x0, y0, x1, y1 = (float(v) for v in utsnitt)
        c0 = max(0, int(math.floor((x0 - ox_m) / px)))
        c1 = min(bredd_c, int(math.ceil((x1 - ox_m) / px)))
        r0 = max(0, int(math.floor((oy_m - y1) / px)))
        r1 = min(hojd_c, int(math.ceil((oy_m - y0) / px)))
        if c1 <= c0 or r1 <= r0:
            c0, c1, r0, r1 = 0, bredd_c, 0, hojd_c

    sub = raster[r0:r1, c0:c1]
    tak_sub = None if tak is None else tak[r0:r1, c0:c1]
    vat_sub = None if vatten is None else vatten[r0:r1, c0:c1]
    mark_sub = None if mark is None else mark[r0:r1, c0:c1]

    faktor = max(1, math.ceil(max(sub.shape) / 1400))
    if faktor > 1:
        sub = sub[::faktor, ::faktor]
        tak_sub = None if tak_sub is None else tak_sub[::faktor, ::faktor]
        vat_sub = None if vat_sub is None else vat_sub[::faktor, ::faktor]
        mark_sub = None if mark_sub is None else mark_sub[::faktor, ::faktor]
    px_bild = px * faktor
    h_c, b_c = sub.shape
    geo = GeoTransformInfo(
        bredd=int(b_c),
        hojd=int(h_c),
        x_min=ox_m + c0 * px,
        y_max=oy_m - r0 * px,
        pixelstorlek_x=px_bild,
        pixelstorlek_y=px_bild,
        epsg=3011,
        dtype="float32",
    )
    return sub, tak_sub, vat_sub, mark_sub, geo


def _detalj_utsnitt(
    *,
    la: Mapping[str, Any],
    byggnader: Sequence[Mapping[str, Any]] | None,
    projektpolygon: Sequence[Sequence[float]] | None,
    mottagare: Sequence[Mottagare],
    oversikt_utsnitt: Sequence[float] | None,
) -> tuple[float, float, float, float] | None:
    """Tät beskärning (+40 m kontext) runt förslagsbyggnader eller projektpolygon när mindre än översikten."""
    u = la["utbredning"]
    rx0, ry0, rx1, ry1 = (float(u[k]) for k in ("x_min", "y_min", "x_max", "y_max"))
    if oversikt_utsnitt is not None and len(oversikt_utsnitt) == 4:
        ox0, oy0, ox1, oy1 = (float(v) for v in oversikt_utsnitt)
    else:
        ox0, oy0, ox1, oy1 = rx0, ry0, rx1, ry1
    ow, oh = max(ox1 - ox0, 1.0), max(oy1 - oy0, 1.0)

    pts: list[tuple[float, float]] = []
    if byggnader:
        for b in byggnader:
            if b.get("status") in ("ny", "andrad"):
                pts.extend((float(p[0]), float(p[1])) for p in b.get("ring", ()))
    if not pts and projektpolygon:
        pts.extend((float(p[0]), float(p[1])) for p in projektpolygon)
    if not pts and mottagare:
        for m in mottagare:
            pts.extend((float(p[0]), float(p[1])) for p in m.polygon)
    if not pts:
        return None

    fx0 = min(p[0] for p in pts) - 40.0
    fx1 = max(p[0] for p in pts) + 40.0
    fy0 = min(p[1] for p in pts) - 40.0
    fy1 = max(p[1] for p in pts) + 40.0

    # Kvadratisk / balanserad detaljruta, minst 80 m sida, inom rastrets utbredning.
    sida = max(80.0, fx1 - fx0, fy1 - fy0)
    cx, cy = (fx0 + fx1) / 2.0, (fy0 + fy1) / 2.0
    max_sida = min(rx1 - rx0, ry1 - ry0)
    sida = min(sida, max_sida)
    dx0 = min(max(cx - sida / 2.0, rx0), rx1 - sida)
    dy0 = min(max(cy - sida / 2.0, ry0), ry1 - sida)
    dx1, dy1 = dx0 + sida, dy0 + sida

    if (dx1 - dx0) >= 0.85 * ow and (dy1 - dy0) >= 0.85 * oh:
        return None
    return (dx0, dy0, dx1, dy1)


def _sampla_tvarsektion(
    *,
    terrang: NDArray[np.float64],
    la: Mapping[str, Any],
    djup_fore: NDArray[np.float64] | None,
    djup_efter: NDArray[np.float64] | None,
    tak: NDArray[np.bool_] | None,
    byggnader: Sequence[Mapping[str, Any]] | None,
    lagpunkter: Sequence[Lagpunkt],
) -> dict[str, Any] | None:
    """Samplar en 1D-tvärsektion (RH 2000) genom djupaste lågpunkt och ev. ny byggnad."""
    from shapely.geometry import Point, Polygon

    u = la["utbredning"]
    ox, oy = float(u["x_min"]), float(u["y_max"])
    rx0, ry0, rx1, ry1 = (float(u[k]) for k in ("x_min", "y_min", "x_max", "y_max"))
    px = float(la["pixelstorlek_m"])
    h, b = terrang.shape

    ny_centra: list[tuple[float, float]] = []
    poly_poster: list[tuple[Polygon, float, bool]] = []
    for bp in byggnader or ():
        ring = bp.get("ring") or ()
        if len(ring) < 3:
            continue
        poly = Polygon([(float(p[0]), float(p[1])) for p in ring])
        if not poly.is_valid or poly.is_empty:
            continue
        ar_ny = bp.get("status") in ("ny", "andrad")
        tak_rh = float(bp.get("takhojd_rh2000") or 0.0)
        poly_poster.append((poly, tak_rh, ar_ny))
        if ar_ny:
            c = poly.centroid
            ny_centra.append((float(c.x), float(c.y)))

    p1 = lagpunkter[0] if lagpunkter else None
    p1_id = p1.id if p1 is not None else "P1"
    if p1 is not None and ny_centra:
        nc = min(ny_centra, key=lambda c: math.hypot(c[0] - p1.e_m, c[1] - p1.n_m))
        d_m = math.hypot(nc[0] - p1.e_m, nc[1] - p1.n_m)
        if 4.0 <= d_m <= 110.0:
            ux, uy = (nc[0] - p1.e_m) / d_m, (nc[1] - p1.n_m) / d_m
            e0, n0 = p1.e_m - ux * 30.0, p1.n_m - uy * 30.0
            e1, n1 = nc[0] + ux * 30.0, nc[1] + uy * 30.0
            undertitel = f"Sektion genom lågpunkt {p1.id} och nytt förslag (SWEREF 99 18 00)"
        else:
            e0, n0 = p1.e_m - 45.0, p1.n_m
            e1, n1 = p1.e_m + 45.0, p1.n_m
            undertitel = f"Väst–östlig sektion genom lågpunkt {p1.id} (SWEREF 99 18 00)"
    elif p1 is not None:
        e0, n0 = p1.e_m - 45.0, p1.n_m
        e1, n1 = p1.e_m + 45.0, p1.n_m
        undertitel = f"Väst–östlig sektion genom lågpunkt {p1.id} (SWEREF 99 18 00)"
    elif ny_centra:
        cx, cy = ny_centra[0]
        e0, n0 = cx - 45.0, cy
        e1, n1 = cx + 45.0, cy
        undertitel = "Väst–östlig sektion genom nytt förslag (SWEREF 99 18 00)"
    else:
        return None

    # Klipp sektionens ändpunkter mot rastrets utbredning.
    e0 = max(rx0 + px, min(rx1 - px, e0))
    e1 = max(rx0 + px, min(rx1 - px, e1))
    n0 = max(ry0 + px, min(ry1 - px, n0))
    n1 = max(ry0 + px, min(ry1 - px, n1))
    langd = math.hypot(e1 - e0, n1 - n0)
    if langd < 10.0:
        return None

    n_steg = 140
    t_arr = np.linspace(0.0, 1.0, n_steg, dtype=np.float64)
    es = e0 + (e1 - e0) * t_arr
    ns = n0 + (n1 - n0) * t_arr
    avst = t_arr * langd

    cs = np.clip(np.floor((es - ox) / px).astype(int), 0, b - 1)
    rs = np.clip(np.floor((oy - ns) / px).astype(int), 0, h - 1)
    mark_s = terrang[rs, cs].astype(np.float64)
    if int(np.count_nonzero(np.isfinite(mark_s))) < 4:
        return None

    bmask = np.zeros(n_steg, dtype=bool)
    bny = np.zeros(n_steg, dtype=bool)
    bhojd = np.full(n_steg, np.nan, dtype=np.float64)
    if tak is not None:
        bmask |= tak[rs, cs]
    if poly_poster:
        for i in range(n_steg):
            pt = Point(float(es[i]), float(ns[i]))
            for poly, tak_rh, ar_ny in poly_poster:
                if poly.contains(pt):
                    bmask[i] = True
                    if ar_ny:
                        bny[i] = True
                    if tak_rh > 0.0:
                        bhojd[i] = tak_rh
                    break

    vf_s: NDArray[np.float64] | None = None
    if djup_fore is not None:
        vf_s = np.where(bmask, 0.0, np.nan_to_num(djup_fore[rs, cs], nan=0.0))
    ve_s: NDArray[np.float64] | None = None
    if djup_efter is not None:
        ve_s = np.where(bmask, 0.0, np.nan_to_num(djup_efter[rs, cs], nan=0.0))

    p1_avst: float | None = None
    if p1 is not None:
        dx, dy = e1 - e0, n1 - n0
        proj = ((p1.e_m - e0) * dx + (p1.n_m - n0) * dy) / max(langd * langd, 1e-9)
        if 0.0 <= proj <= 1.0:
            p1_avst = proj * langd

    return {
        "avstand_m": avst,
        "mark_m": mark_s,
        "vatten_fore_m": vf_s,
        "vatten_efter_m": ve_s,
        "byggnad_mask": bmask if bool(np.any(bmask)) else None,
        "byggnad_hojd_m": bhojd if bool(np.any(np.isfinite(bhojd))) else None,
        "byggnad_ny_mask": bny if bool(np.any(bny)) else None,
        "p1_avstand_m": p1_avst,
        "p1_id": p1_id,
        "undertitel": undertitel,
    }


def _sv(v: Any) -> str:
    try:
        return f"{float(v):g}".replace(".", ",")
    except (TypeError, ValueError):
        return str(v)


__all__ = [
    "AMNEN_NIVA1",
    "KONTRAKT_K33",
    "STANDARD_RAPPORTMAPP",
    "TOMVARDE_TEXT",
    "ExtraFigur",
    "Karta",
    "Mottagare",
    "PlanerarFigurer",
    "Rapport",
    "RapportArkiv",
    "RapportFel",
    "RapportTjanst",
    "ar_ra_uuid",
    "metodnotis_text",
    "sammanfattning",
]
