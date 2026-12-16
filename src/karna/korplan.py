"""Planering och körning av utredningsfrågor (T20).

Varje analys × scenario blir ett eller flera jobb:
- globala lösare (`paverkansradie_m` = None): ett jobb över hela scenariot,
- rutvisa lösare: ett jobb per ruta, vars nyckel bara beror på rutor inom radien.

Nyckeln är sha256 av kanonisk JSON över lösarens namn och version, de validerade
parametrarna, extra indata (sha256), berörda rutors innehållshash och nycklarna för de
jobb man beror på. Samma nyckel betyder samma resultat, så ett jobb med en nyckel som
redan finns i cachen körs inte igen.
"""

from __future__ import annotations

import contextlib
import functools
import json
import math
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from gemensamt.hash import sha256_fil
from gemensamt.manifest import FilPost, RunManifest, skapa_manifest
from karna.analyslosare import (
    Analyslosare,
    BeroendeResultat,
    LosarFel,
    LosarKontext,
    LosarUtdata,
    hamta_losare,
)
from karna.hashning import kanonisk_json
from karna.hashning import nyckel_for as kanonisk_hash
from karna.resultatcache import ResultatCache
from karna.rutscenario import Ruta, RutScenario, materialisera_scenario
from karna.utredning import Analys, KorbarFraga

KONTRAKT_SAMMANSTALLNING = "K20/v1-sammanstallning"

# Deterministiska resursmodeller för förhandsgranskning (A9).
_BAS_RAM_MB = 260.0
"""Barnprocessens minne vid start, efter importerna och innan data läses (åtgärdsplan 2.2, K3).
Uppmätt 2026-12-04/05: 204–206 MB efter importerna (225 MB i topp för `vatten_a1_uppfyllnad`)
lokalt med Python 3.13, 282 MB i CI (GitHub Actions) och 239 MB i genomlysningen (K3). Talet
ligger mellan dem; testet kräver minst 85 % av det uppmätta. Tidigare 24 MB."""
MAX_TILLATEN_KARNA_NAN_ANDEL = 0.50
_STANDARD_NAN_TROSKEL_ANDEL = MAX_TILLATEN_KARNA_NAN_ANDEL
_MAX_EKOLOGI_FLACK_RASTER_CELLER = 2_000_000
_STANDARD_EKOLOGI_MAX_CELLER = 250_000
_STANDARD_EKOLOGI_MAX_FLACKAR = 40
_LOSARENS_MAX_FLACKAR = 120
"""= `ekologi_losare.STANDARD_MAX_FLACKAR`: då följer fläckgränsen området (åtgärdsplan 3.2)."""
_ADAPTIV_KRETS_MAL_CELLER = 30_000


# ---------------------------------------------------------------- kalibrering (etapp 4.1)
# Alla konstanter för förhandsgranskningens skattning av tid och minne står här, på ett ställe.
# Uppmätta i `bench/forhandsgranskning` (matning.json, matning_luft.json; träffbilden i
# README.md där) och `bench/tillrinning` (vatten.dynamik) på en molnmaskin med 2 kärnor
# (Python 3.13). Kontrollerade på servern 2026-12-08 och 2026-12-11 (matning-server.json,
# matning_luft-server.json, traffbild-server.json; README.md, "Provkörningar på servern"):
# luft är bara mätt på grova rutnät (500 m, dx 16/12/8 m) och förblir omätt i projektstorlek.


@dataclass(frozen=True)
class Kalibrering:
    """Skattningens konstanter för en lösarfamilj (etapp 4.1).

    `tid_s = TIDSFAKTOR_SERVER * SAKERHETSMARGINAL_TID * marginal_tid * (tid_bas_s +
    tid_per_enhet_s * arbete + tid_s_per_mcell * celler / 1e6)`, där `arbete` mäts i `enhet`;
    `ram_mb = marginal_ram * (_BAS_RAM_MB + ram_mb_per_mcell * celler / 1e6 + ...)` (dagsljus
    lägger till horisontkuben, se `_dagsljus_skattning`).

    `marginal_tid`/`marginal_ram` täcker lösarens egen uppmätta spridning (andra världar och
    maskiner, se bench/forhandsgranskning/README.md): skattningen ska inte ligga under något
    uppmätt fall. `kalibrerad`/`kalibrerad_ram` falskt betyder att tiden/minnet inte är mätt: då
    gäller den vida gråzonen (`OSAKERHET_OMATT`). `matt_max_celler` är största uppmätta fall; över
    det redovisas skattningen som en extrapolation (men bedöms som kalibrerad)."""

    tid_bas_s: float
    tid_per_enhet_s: float
    enhet: str
    ram_mb_per_mcell: float
    matt_max_celler: int
    kalibrerad: bool
    kalla: str
    tid_s_per_mcell: float = 0.0
    ram_mb_per_mcell_k1: float = 0.0
    """Dagsljus: minne per miljon K1-celler (1 m) som läses in till mosaiken, utöver
    `ram_mb_per_mcell` per mosaikcell (skiljer sig när cellstorlek_m är större än K1)."""
    marginal_tid: float = 1.0
    marginal_ram: float = 1.0
    kalibrerad_ram: bool | None = None
    """Minnet mätt (None: som `kalibrerad`)."""
    ram_byte_per_enhet: float = 0.0
    """Minne per lösarspecifik enhet (sammanhängande sol och skuggmask: per solläge × målcell)."""

    @property
    def ram_kalibrerad(self) -> bool:
        return self.kalibrerad if self.kalibrerad_ram is None else self.kalibrerad_ram


TIDSFAKTOR_SERVER = 1.0
"""Serverns väggtid per kärna relativt mätmaskinens CPU-tid. Mätt på servern 2026-12-08 (image
4c4778e, en kärna, 3 GB; `bench/forhandsgranskning/matning-server.json`). Kvoten väggtid på
servern / CPU-tid på mätmaskinen per lösare: sol 1,16 (500 m), 0,95 (1 000 m); sol 2 m 1,49 (500
m), 0,95 (1 000 m), 1,02 (1 874 m); SVF 1,04 (500 m), 0,93 (1 000 m); sol 10–14 0,89 (1 874 m);
VSC (vsc_fasad) 2,42 / 1,59 / 1,15 (500 / 1 000 / 1 874 m); förberäknad horisont (sol_varm) 2,00
(500 m) och 1,77 (1 000 m); skyfall statisk 2,40 / 1,84 / 1,61; ekologi 2,33 / 1,92 / 1,14; sol 1
874 m saknar mätmaskinvärde (ingen kvot). Fall under 10 s har högre kvot av barnprocessens fasta
start (2,4–2,8 s på servern).

AVVIKELSE FRÅN README:s regel ("största kvoten, ca 1,9"): faktorn är 1,0, inte 1,9. Motivering för
1,0: full skattning (med marginaler) ligger på eller över serverns väggtid för alla fall på 10 s
eller mer; kvoterna över 1 gäller antingen små fall (fast start, 2,4–2,8 s) eller lösare vars egen
`marginal_tid` redan täcker dem. En global 1,9 skulle nästan dubbla de långa dagsljusjobbens
skattning (som redan ligger över) och neka jobb som ryms. Skyfalls högre kvot tas av
`marginal_tid` i `KALIBRERING["vatten.statisk_fyllning"]`."""

SAKERHETSMARGINAL_TID = 1.1
"""Säkerhetsmarginal på all tid: spridningen mellan körningar på samma maskin (sänkt från 1,25 när
servern mättes, åtgärdsplan etapp 4). Före servermätningen täckte 1,25 att samma kod gav 24 % längre
CPU-tid på granskarens maskin än på mätmaskinen (sol 500 m: 19,9 mot 16,1 s)."""

VARNINGSBAND = 0.8
"""Kalibrerad skattning: över gränsen nekas, mellan 0,8 × gränsen och gränsen varnas (körningen
kan komma att avbrytas), under det godkänns utan varning."""

MIN_BEDOMBAR_TIDSGRANS_S = 10.0
"""Under 10 s (samma golv som den mjuka gränsen i `kor_utredning`) bedöms bara jobbets egen tid,
inte barnprocessens fasta start (1–2 s): så korta gränser är konstgjorda (tester av vakten,
`FLODEN_TIDSFAKTOR`), och då ska jobbet nå barnprocessen och vakten."""

OSAKERHET_OMATT = 3.0
"""Omätt tid eller minne (lösaren inte mätt): nekas först över 3 × gränsen, varnas över
gränsen / 3 (vid gråzon)."""

KALIBRERING: dict[str, Kalibrering] = {
    "vatten.statisk_fyllning": Kalibrering(
        tid_bas_s=1.0,
        tid_per_enhet_s=4.6e-6,
        enhet="cell",
        ram_mb_per_mcell=180.0,
        matt_max_celler=23_755_876,
        kalibrerad=True,
        kalla="bench/forhandsgranskning (0,25–3,5 M) och bench/tillrinning (3,5–23,8 M)",
        marginal_tid=1.2,
    ),
    "vatten.dynamik": Kalibrering(
        tid_bas_s=1.0,
        tid_per_enhet_s=7.0e-6,
        enhet="cell",
        ram_mb_per_mcell=145.0,
        matt_max_celler=23_755_876,
        kalibrerad=True,
        kalla="bench/tillrinning (3,5–23,8 M) och bench/forhandsgranskning (0,25–3,5 M)",
        marginal_tid=1.05,
        marginal_ram=1.06,
    ),
    "vatten.2d": Kalibrering(
        tid_bas_s=0.0,
        tid_per_enhet_s=1.8e-4,
        enhet="cell × varaktighet (h) / dx (m), gammal konstant",
        ram_mb_per_mcell=280.0 * 1e6 / 2**20,
        matt_max_celler=0,
        kalibrerad=False,
        kalla="okalibrerad (A9)",
    ),
    "dagsljus.horisontpass": Kalibrering(
        tid_bas_s=2.0,
        tid_s_per_mcell=0.1,
        tid_per_enhet_s=2.2e-9,
        enhet="cellsteg (+ målcell × riktning)",
        ram_mb_per_mcell=50.0,
        ram_mb_per_mcell_k1=25.0,
        matt_max_celler=3_511_876,
        kalibrerad=True,
        kalla="bench/forhandsgranskning sol, sol_2m, svf (0,06–3,5 M målceller; 2-termsmodell)",
        marginal_tid=1.15,
        marginal_ram=1.05,
    ),
    "dagsljus.forberaknad_horisont": Kalibrering(
        tid_bas_s=2.0,
        tid_per_enhet_s=1.5e-8,
        enhet="målcell × riktning (inläsning av förberäknad horisont)",
        ram_mb_per_mcell=50.0,
        ram_mb_per_mcell_k1=25.0,
        matt_max_celler=1_000_000,
        kalibrerad=True,
        kalla="bench/forhandsgranskning sol_varm (0,25–1 M)",
        marginal_tid=1.1,
    ),
    "dagsljus.vsc_fasad": Kalibrering(
        tid_bas_s=1.5,
        tid_per_enhet_s=3.3e-6,
        enhet="mosaikcell",
        ram_mb_per_mcell=65.0,
        matt_max_celler=3_511_876,
        kalibrerad=True,
        kalla="bench/forhandsgranskning vsc (0,25–3,5 M)",
        marginal_tid=1.6,
        marginal_ram=1.15,
    ),
    "ekologi.konnektivitet": Kalibrering(
        tid_bas_s=1.5,
        tid_per_enhet_s=1.6e-3,
        enhet="fläckpar (+ K1-celler, tid_s_per_mcell)",
        ram_mb_per_mcell=65.0,
        matt_max_celler=3_511_876,
        kalibrerad=True,
        kalla="bench/forhandsgranskning ekologi (5–150 fläckar, K1 0,25–3,5 M)",
        tid_s_per_mcell=1.0,
        marginal_tid=1.1,
        marginal_ram=1.02,
    ),
    "dagsljus.solsynlighet": Kalibrering(
        tid_bas_s=2.0,
        tid_s_per_mcell=0.1,
        tid_per_enhet_s=2.2e-9,
        enhet="cellsteg (+ målcell × riktning, som horisontpasset); minnet: solläge × målcell",
        ram_mb_per_mcell=50.0,
        ram_mb_per_mcell_k1=25.0,
        matt_max_celler=1_000_000,
        kalibrerad=True,
        kalla="bench/forhandsgranskning sol_sammanhangande och skuggmask (0,25–1 M); tiden som "
        "horisontpasset",
        ram_byte_per_enhet=0.4,
        marginal_tid=1.15,
        marginal_ram=1.05,
    ),
    "dagsljus.soltimmar_fasad": Kalibrering(
        tid_bas_s=1.5,
        tid_per_enhet_s=3.3e-6,
        enhet="mosaikcell (VSC:s form, inte uppmätt för solfasad)",
        ram_mb_per_mcell=65.0,
        matt_max_celler=0,
        kalibrerad=False,
        kalla="omätt; granskaren mätte 2,9 gånger längre tid än VSC-formen (demovärlden 500 m)",
    ),
    "luft": Kalibrering(
        tid_bas_s=2.0,
        tid_per_enhet_s=2.9e-7,
        enhet="3D-cell × LBM-steg × riktning",
        ram_mb_per_mcell=0.0,
        matt_max_celler=57_879,
        kalibrerad=False,
        kalla=(
            "bench/forhandsgranskning/matning_luft-server.json "
            "(dx=16/12/8 m, 1 riktning; omätt i projektstorlek)"
        ),
    ),
    "buller": Kalibrering(
        tid_bas_s=0.0,
        tid_per_enhet_s=8.0e-5,
        enhet="cell, gammal konstant",
        ram_mb_per_mcell=220.0 * 1e6 / 2**20,
        matt_max_celler=0,
        kalibrerad=False,
        kalla="okalibrerad (A9)",
    ),
    "ovrigt": Kalibrering(
        tid_bas_s=0.0,
        tid_per_enhet_s=1.0e-5,
        enhet="cell, gammal konstant",
        ram_mb_per_mcell=96.0 * 1e6 / 2**20,
        matt_max_celler=0,
        kalibrerad=False,
        kalla="okalibrerad (A9)",
    ),
}


class TidsgransFel(TimeoutError):
    """Körningen nådde sin tidsgräns; tidigare slutförda jobb ligger säkert i `ResultatCache`."""

    def __init__(
        self,
        meddelande: str,
        *,
        sparade_jobb: int,
        totalt_jobb: int,
        forfluten_s: float,
        tidsgrans_s: float,
        avbrutet_jobb: str | None = None,
    ) -> None:
        super().__init__(meddelande)
        self.sparade_jobb = int(sparade_jobb)
        self.totalt_jobb = int(totalt_jobb)
        self.forfluten_s = float(forfluten_s)
        self.tidsgrans_s = float(tidsgrans_s)
        self.avbrutet_jobb = avbrutet_jobb


@dataclass(frozen=True)
class ForhandsgranskningGranser:
    """Gränser för förhandsgranskning av en `Plan` före körning (A9)."""

    ram_grans_mb: float | None = None
    tid_grans_s: float | None = None
    max_ekologi_flackar: int | None = None
    kontrollera_indata_nan: bool = True


@dataclass(frozen=True)
class JobbForhandsgranskning:
    """Deterministisk resurs- och kvalitetsbedömning för ett enskilt planerat jobb."""

    etikett: str
    analys_id: str
    losare: str
    scenario_id: str
    ruta_id: str | None
    i_cache: bool
    uppskattat_celler: int
    uppskattad_ram_mb: float
    uppskattad_tid_s: float
    ekologi_flackar: int | None = None
    rekommenderad_cellstorlek_m: float | None = None
    nan_celler: int = 0
    hinder: tuple[str, ...] = ()
    atgarder: tuple[str, ...] = ()
    varningar: tuple[str, ...] = ()
    skattning_osaker: tuple[str, ...] = ()
    """Varför skattningen är osäker (tomt: kalibrerad och inom det uppmätta området, 4.1)."""

    def till_dict(self) -> dict[str, Any]:
        return {
            "jobb": self.etikett,
            "analys_id": self.analys_id,
            "losare": self.losare,
            "scenario_id": self.scenario_id,
            "ruta_id": self.ruta_id,
            "i_cache": self.i_cache,
            "uppskattat_celler": self.uppskattat_celler,
            "uppskattad_ram_mb": self.uppskattad_ram_mb,
            "uppskattad_tid_s": self.uppskattad_tid_s,
            "ekologi_flackar": self.ekologi_flackar,
            "rekommenderad_cellstorlek_m": self.rekommenderad_cellstorlek_m,
            "nan_celler": self.nan_celler,
            "hinder": list(self.hinder),
            "atgarder": list(self.atgarder),
            "varningar": list(self.varningar),
            "skattning_osaker": list(self.skattning_osaker),
        }


@dataclass(frozen=True)
class ForhandsgranskningResultat:
    """Samlad förhandsgranskning av en `Plan` (A9)."""

    godkand: bool
    jobb: tuple[JobbForhandsgranskning, ...]
    hinder: tuple[str, ...]
    atgarder: tuple[str, ...]
    total_uppskattad_tid_s: float
    max_uppskattad_ram_mb: float
    ram_grans_mb: float | None = None
    tid_grans_s: float | None = None
    max_ekologi_flackar: int | None = None
    varningar: tuple[str, ...] = ()

    def till_dict(self) -> dict[str, Any]:
        return {
            "godkand": self.godkand,
            "hinder": list(self.hinder),
            "atgarder": list(self.atgarder),
            "varningar": list(self.varningar),
            "total_uppskattad_tid_s": self.total_uppskattad_tid_s,
            "max_uppskattad_ram_mb": self.max_uppskattad_ram_mb,
            "ram_grans_mb": self.ram_grans_mb,
            "tid_grans_s": self.tid_grans_s,
            "max_ekologi_flackar": self.max_ekologi_flackar,
            "jobb": [j.till_dict() for j in self.jobb],
        }


class ForhandsgranskningFel(LosarFel):
    """Körplanen nekades i förväg av `forhandsgranska` (A9)."""

    def __init__(self, resultat: ForhandsgranskningResultat) -> None:
        self.resultat = resultat
        hinder_text = "; ".join(resultat.hinder) or "Körplanen överskrider serverns gränser."
        if resultat.atgarder:
            atgard_text = " ".join(resultat.atgarder)
            meddelande = (
                f"Körningen nekades i förväg: {hinder_text} Rekommenderad åtgärd: {atgard_text}"
            )
        else:
            meddelande = f"Körningen nekades i förväg: {hinder_text}"
        super().__init__(meddelande)


def _skriv_text_atomiskt(mal: Path, text: str) -> Path:
    """Skriver UTF-8-text atomiskt via tempfil i samma katalog + `os.replace`.

    Samtida läsare (t.ex. `floden_mcp.oppenhet` som söker efter `run.json`) ser aldrig en
    tom eller halvt skriven fil, och vid fel städas tempfilen alltid bort.
    """
    mal.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_namn = tempfile.mkstemp(prefix=f".{mal.name}.", suffix=".tmp", dir=str(mal.parent))
    tmp_path = Path(tmp_namn)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, mal)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return mal


def _skriv_manifest_atomiskt(manifest: RunManifest, mal: Path) -> Path:
    """Skriver ett validerat `RunManifest` atomiskt till `mal`."""
    innehall = json.dumps(manifest.till_dict(), indent=2, ensure_ascii=False) + "\n"
    return _skriv_text_atomiskt(mal, innehall)


def _kopiera_atomiskt(kalla: Path, mal: Path) -> Path:
    """Kopierar en fil atomiskt via tempfil i `mal.parent` + `os.replace`."""
    mal.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_namn = tempfile.mkstemp(prefix=f".{mal.name}.", suffix=".tmp", dir=str(mal.parent))
    tmp_path = Path(tmp_namn)
    try:
        os.close(fd)
        shutil.copy2(kalla, tmp_path)
        os.replace(tmp_path, mal)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return mal


@dataclass
class Jobb:
    """Ett planerat jobb. `ruta` är None för globala jobb."""

    analys: Analys
    losare: Analyslosare
    scenario: RutScenario
    parametrar: dict[str, Any]
    radie_m: float | None
    ruta: Ruta | None
    grannar: tuple[Ruta, ...]
    beroende_nycklar: dict[str, list[tuple[str, str]]]
    nyckel_objekt: dict[str, Any]
    nyckel: str
    i_cache: bool = False
    kortid_s: float | None = None
    utdata: dict[str, Any] = field(default_factory=dict)
    rutor: tuple[Ruta, ...] = ()

    @property
    def etikett(self) -> str:
        del_ruta = f"/{self.ruta.ruta_id}" if self.ruta is not None else ""
        return f"{self.analys.id}/{self.scenario.id}{del_ruta}"


@dataclass
class Plan:
    """Alla jobb för en fråga, i körordning."""

    fraga: KorbarFraga
    scenarier: dict[str, RutScenario]
    jobb: list[Jobb]

    def jobb_for(self, analys_id: str, scenario_id: str) -> list[Jobb]:
        return [
            j for j in self.jobb if j.analys.id == analys_id and j.scenario.id == scenario_id
        ]

    def sammanfattning(self) -> dict[str, int]:
        traffar = sum(1 for j in self.jobb if j.i_cache)
        return {"jobb": len(self.jobb), "i_cache": traffar, "att_kora": len(self.jobb) - traffar}


def _indata_hashar(analys: Analys, losare: Analyslosare) -> dict[str, str]:
    saknas = sorted(set(losare.indataroller) - set(analys.indata))
    if saknas:
        raise LosarFel(f"Analys '{analys.id}' ({losare.namn}) saknar indata för rollerna {saknas}.")
    okanda = sorted(
        set(analys.indata) - set(losare.indataroller) - set(losare.valfria_indataroller)
    )
    if okanda:
        raise LosarFel(
            f"Analys '{analys.id}': {losare.namn} känner inte till indataroller {okanda}."
        )
    ut: dict[str, str] = {}
    for roll, fil in sorted(analys.indata.items()):
        if not fil.is_file():
            raise LosarFel(f"Analys '{analys.id}': indata '{roll}' finns inte: {fil}")
        ut[roll] = sha256_fil(fil)
    return ut


def _inom_fokus(ruta: Ruta, fokus: tuple[float, float, float, float] | None) -> bool:
    """Sant om rutans mittpunkt ligger inom analysens `fokus` (alltid sant utan fokus)."""
    if fokus is None:
        return True
    x0, y0, x1, y1 = fokus
    mx, my = (ruta.x_min + ruta.x_max) / 2.0, (ruta.y_min + ruta.y_max) / 2.0
    return x0 <= mx <= x1 and y0 <= my <= y1


def _overlappar_fokus(ruta: Ruta, fokus: tuple[float, float, float, float]) -> bool:
    """Sant om rutan har positivt ytöverlapp med analysens `fokus`."""
    x0, y0, x1, y1 = fokus
    return ruta.x_max > x0 and ruta.x_min < x1 and ruta.y_max > y0 and ruta.y_min < y1


def _uppstroms_meta_hash(parametrar: Mapping[str, Any]) -> str | None:
    """SHA-256 av K52-förberäkningens `meta.json` för K21-cache-invalidering (None om ej satt)."""
    raw = parametrar.get("uppstroms_forberakning")
    if not raw:
        return None
    meta_fil = Path(str(raw)) / "meta.json"
    return sha256_fil(meta_fil) if meta_fil.is_file() else "saknad"


def planera(fraga: KorbarFraga, cache: ResultatCache) -> Plan:
    """Materialiserar scenarier och räknar fram alla jobbnycklar utan att köra lösarna."""
    scenarier = {sid: materialisera_scenario(spec, cache) for sid, spec in fraga.scenarier.items()}
    jobb: list[Jobb] = []
    # (analys, scenario) -> lista av (ruta_id eller "*", nyckel)
    nycklar: dict[tuple[str, str], list[tuple[str, str]]] = {}
    radier: dict[str, float | None] = {}

    for analys in fraga.analysordning():
        losare = hamta_losare(analys.losare)
        # Lösaren får exakt det som hashas (t.ex. 3.0 blir 3), så samma nyckel alltid
        # betyder samma indata till lösaren.
        parametrar = json.loads(kanonisk_json(losare.validera_parametrar(analys.parametrar)))
        radie = losare.paverkansradie_m(parametrar)
        if radie is not None and (radie < 0.0 or radie != radie):
            raise LosarFel(f"{losare.namn}: påverkansradien måste vara >= 0, fick {radie}.")
        radier[analys.id] = radie
        indata = _indata_hashar(analys, losare)

        for sid in analys.scenarier:
            scen = scenarier[sid]
            enheter: list[tuple[Ruta | None, tuple[Ruta, ...], tuple[Ruta, ...]]]
            if radie is None:
                if analys.fokus is None:
                    globala_rutor = scen.rutor
                else:
                    globala_rutor = tuple(
                        r for r in scen.rutor if _overlappar_fokus(r, analys.fokus)
                    )
                    if not globala_rutor:
                        raise LosarFel(
                            f"Analys '{analys.id}' ({losare.namn}): fokus "
                            f"{list(analys.fokus)} överlappar ingen K1-ruta i scenariot '{sid}'."
                        )
                enheter = [(None, (), globala_rutor)]
            else:
                enheter = [
                    (r, gr := scen.grannar(r, radie), (r, *gr))
                    for r in scen.rutor
                    if _inom_fokus(r, analys.fokus)
                ]

            for ruta, grannar, rutor in enheter:
                rut_ids = {r.ruta_id for r in rutor}
                ber: dict[str, list[tuple[str, str]]] = {}
                for b in analys.beror_pa:
                    alla = nycklar[(b, sid)]
                    if radier[b] is None or ruta is None:
                        ber[b] = list(alla)
                    else:
                        ber[b] = [(rid, n) for rid, n in alla if rid in rut_ids]
                upp_hash = _uppstroms_meta_hash(parametrar)
                objekt = {
                    "slag": "jobb",
                    "losare": losare.namn,
                    "version": losare.version,
                    "parametrar": parametrar,
                    "indata": indata,
                    "radie_m": radie,
                    "ruta": None if ruta is None else ruta.ruta_id,
                    "rutor": sorted([r.ruta_id, r.hash] for r in rutor),
                    "beroenden": {k: sorted(v) for k, v in sorted(ber.items())},
                    **({"uppstroms_meta_sha256": upp_hash} if upp_hash is not None else {}),
                    **(
                        {"fokus": [float(c) for c in analys.fokus]}
                        if (
                            radie is None
                            and analys.fokus is not None
                            and (
                                losare.namn == "vatten.2d"
                                or (
                                    len(rutor) > 1
                                    and losare.namn in ("vatten.statisk_fyllning", "vatten.dynamik")
                                )
                            )
                        )
                        else {}
                    ),
                }
                nyckel = kanonisk_hash(objekt)
                j = Jobb(
                    analys=analys,
                    losare=losare,
                    scenario=scen,
                    parametrar=parametrar,
                    radie_m=radie,
                    ruta=ruta,
                    grannar=grannar,
                    beroende_nycklar=ber,
                    nyckel_objekt=objekt,
                    nyckel=nyckel,
                    i_cache=cache.finns("jobb", nyckel),
                    rutor=rutor,
                )
                jobb.append(j)
                nycklar.setdefault((analys.id, sid), []).append(
                    ("*" if ruta is None else ruta.ruta_id, nyckel)
                )
    return Plan(fraga=fraga, scenarier=scenarier, jobb=jobb)


def _beroende_resultat(j: Jobb, cache: ResultatCache, plan: Plan) -> dict[str, BeroendeResultat]:
    ut: dict[str, BeroendeResultat] = {}
    for b, lista in j.beroende_nycklar.items():
        b_losare = plan.fraga.analys(b).losare
        if len(lista) == 1 and lista[0][0] == "*":
            ut[b] = BeroendeResultat(
                analys_id=b, losare=b_losare, mapp=cache.jobbmapp(lista[0][1]) / "utdata"
            )
        else:
            ut[b] = BeroendeResultat(
                analys_id=b,
                losare=b_losare,
                per_ruta={rid: cache.jobbmapp(n) / "utdata" for rid, n in lista},
            )
    return ut


def _skriv_jobb_atomiskt_i_cache(j: Jobb, cache: ResultatCache, plan: Plan) -> None:
    """Kör ett jobb och committar dess utdata + `run.json` atomiskt till `ResultatCache` direkt."""

    def skrivare(tmp: Path) -> dict[str, Any]:
        utmapp = tmp / "utdata"
        utmapp.mkdir()
        # Jobb ser bara rutorna i nyckeln, så att en lösare inte kan läsa en ruta
        # vars ändring inte syns i nyckeln (både rutvisa jobb och globala jobb med fokus).
        synliga_rutor = j.rutor or (
            j.scenario.rutor if j.ruta is None else (j.ruta, *j.grannar)
        )
        synligt = replace(j.scenario, rutor=synliga_rutor)
        kontext = LosarKontext(
            utmapp=utmapp,
            scenario=synligt,
            parametrar=dict(j.parametrar),
            indata=dict(j.analys.indata),
            beroenden=_beroende_resultat(j, cache, plan),
            ruta=j.ruta,
            grannar=j.grannar,
            fokus=j.analys.fokus,
        )
        t0 = time.perf_counter()
        resultat = j.losare.kor(kontext)
        kortid = time.perf_counter() - t0
        if not isinstance(resultat, LosarUtdata):
            raise LosarFel(f"{j.losare.namn} returnerade inte LosarUtdata.")
        saknas = sorted(set(j.losare.utdataroller) - set(resultat.filer))
        if saknas:
            raise LosarFel(f"{j.losare.namn} lämnade inte utdataroller {saknas} ({j.etikett}).")
        poster: list[FilPost] = []
        filer: dict[str, dict[str, str]] = {}
        for roll, namn in sorted(resultat.filer.items()):
            fil = utmapp / namn
            if not fil.is_file():
                raise LosarFel(f"{j.losare.namn}: utdata '{roll}' finns inte: {namn}")
            sha = sha256_fil(fil)
            poster.append(FilPost(roll=roll, fil=namn, sha256=sha))
            filer[roll] = {"fil": namn, "sha256": sha}
        matvarden = json.loads(kanonisk_json(dict(resultat.matvarden)))
        _skriv_text_atomiskt(
            tmp / "nyckel.json",
            json.dumps(j.nyckel_objekt, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        )
        _skriv_text_atomiskt(
            tmp / "utdata.json",
            json.dumps(
                {"filer": filer, "matvarden": matvarden, "varningar": list(resultat.varningar)},
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
        )
        manifest = skapa_manifest(
            modul=f"karna:{j.losare.namn}",
            indata=[
                FilPost(roll=f"ruta:{rid}", fil=rid, sha256=h)
                for rid, h in j.nyckel_objekt["rutor"]
            ]
            + [
                FilPost(roll=f"indata:{roll}", fil=str(j.analys.indata[roll]), sha256=h)
                for roll, h in j.nyckel_objekt["indata"].items()
            ],
            parametrar={
                "losare_version": j.losare.version,
                "nyckel": j.nyckel,
                **j.parametrar,
            },
            utdata=poster,
            matvarden={**matvarden, "kortid_s": round(kortid, 6)},
            varningar=list(resultat.varningar),
        )
        _skriv_manifest_atomiskt(manifest, tmp / "run.json")
        return {"kortid_s": kortid}

    t0 = time.perf_counter()
    jobbmapp = cache.skapa("jobb", j.nyckel, skrivare)
    if not (jobbmapp / ".klar").is_file() or not (jobbmapp / "run.json").is_file():
        raise LosarFel(f"Jobbet {j.etikett} kunde inte sparas komplett i resultatcachen.")
    j.kortid_s = time.perf_counter() - t0


def _kor_jobb(j: Jobb, cache: ResultatCache, plan: Plan) -> None:
    _skriv_jobb_atomiskt_i_cache(j, cache, plan)


@dataclass(frozen=True)
class _RutaMeta:
    pixelstorlek_m: float
    bredd: int
    hojd: int
    nan_mark: int
    totalt_mark: int
    nan_terrang: int
    totalt_terrang: int
    over_troskel_recept: bool
    recept_nan_andel: float | None = None


def _validera_grans_positiv(varde: float | None, namn: str) -> float | None:
    if varde is None:
        return None
    if isinstance(varde, bool) or not isinstance(varde, int | float):
        raise LosarFel(f"{namn} måste vara ett tal, fick {varde!r}.")
    tal = float(varde)
    if not math.isfinite(tal) or tal <= 0.0:
        raise LosarFel(f"{namn} måste vara ett ändligt tal > 0, fick {varde!r}.")
    return tal


def _las_raster_nan(fil: Path) -> tuple[float, int, int, int, int]:
    """Returnerar `(pixelstorlek_m, bredd, hojd, nan_celler, totalt_celler)` för en GeoTIFF."""
    import rasterio

    with rasterio.open(fil) as ds:
        px = abs(float(ds.transform.a)) or 1.0
        bredd = int(ds.width)
        hojd = int(ds.height)
        totalt = bredd * hojd
        if totalt <= 0:
            return px, bredd, hojd, 0, 0
        arr = ds.read(1)
        nan_antal = int(arr.size - np.count_nonzero(np.isfinite(arr)))
        return px, bredd, hojd, nan_antal, totalt


def _las_ruta_meta(mapp: Path, memo: dict[Path, _RutaMeta]) -> _RutaMeta:
    nyckel = mapp.resolve()
    if nyckel in memo:
        return memo[nyckel]
    px, bredd, hojd, nan_m, tot_m = 1.0, 1, 1, 0, 0
    mark = mapp / "mark.tif"
    if mark.is_file():
        with contextlib.suppress(Exception):
            px, bredd, hojd, nan_m, tot_m = _las_raster_nan(mark)
    nan_t, tot_t = 0, 0
    terrang = mapp / "terrang.tif"
    if terrang.is_file():
        with contextlib.suppress(Exception):
            _, _, _, nan_t, tot_t = _las_raster_nan(terrang)
    over_troskel = False
    recept_nan_andel: float | None = None
    recept_fil = mapp / "recept.json"
    if recept_fil.is_file():
        try:
            rec = json.loads(recept_fil.read_text(encoding="utf-8"))
            if isinstance(rec, Mapping):
                over_troskel = bool(rec.get("over_troskel"))
                raw_andel = rec.get("nan_efter_andel")
                if isinstance(raw_andel, int | float) and not isinstance(raw_andel, bool):
                    recept_nan_andel = float(raw_andel)
                hk = rec.get("hojdmodell_kvalitet")
                if isinstance(hk, Mapping):
                    if bool(hk.get("hog_nan_flagga")):
                        over_troskel = True
                    hk_andel = hk.get("max_nan_andel")
                    if (
                        recept_nan_andel is None
                        and isinstance(hk_andel, int | float)
                        and not isinstance(hk_andel, bool)
                    ):
                        recept_nan_andel = float(hk_andel)
        except (OSError, ValueError):
            pass
    meta = _RutaMeta(
        pixelstorlek_m=px,
        bredd=bredd,
        hojd=hojd,
        nan_mark=nan_m,
        totalt_mark=tot_m,
        nan_terrang=nan_t,
        totalt_terrang=tot_t,
        over_troskel_recept=over_troskel,
        recept_nan_andel=recept_nan_andel,
    )
    memo[nyckel] = meta
    return meta


def _manifest_over_troskel_rutor(
    j: Jobb, synliga_rutor: tuple[Ruta, ...]
) -> dict[str, float | None]:
    """Hittar rutor i jobbet som markerats `over_troskel` i indata `geografi` (+ ev. NaN-andel)."""
    geo_fil = j.analys.indata.get("geografi")
    if geo_fil is None or not geo_fil.is_file():
        return {}
    try:
        manifest = json.loads(geo_fil.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(manifest, Mapping):
        return {}
    forb = manifest.get("forberakningar")
    hk = forb.get("hojdmodell_kvalitet") if isinstance(forb, Mapping) else None
    if not isinstance(hk, Mapping):
        return {}
    rutor_set = {r.ruta_id for r in synliga_rutor}
    flagga_rutor: dict[str, float | None] = {}
    for list_nyckel in ("rutor", "luckor"):
        poster = hk.get(list_nyckel)
        if isinstance(poster, list):
            for post in poster:
                if isinstance(post, Mapping) and bool(post.get("over_troskel")):
                    rid_s = str(post.get("ruta", ""))
                    if rid_s and (not rutor_set or rid_s in rutor_set):
                        andel_raw = post.get("nan_efter_andel")
                        andel_val = (
                            float(andel_raw)
                            if isinstance(andel_raw, int | float)
                            and not isinstance(andel_raw, bool)
                            else None
                        )
                        flagga_rutor[rid_s] = andel_val
    raw_over = hk.get("rutor_over_troskel")
    if isinstance(raw_over, list):
        for rid in raw_over:
            rid_s = str(rid)
            if (not rutor_set or rid_s in rutor_set) and rid_s not in flagga_rutor:
                flagga_rutor[rid_s] = None
    return flagga_rutor


def _ekologi_detaljer(
    j: Jobb,
    synliga_rutor: tuple[Ruta, ...],
    *,
    max_ekologi_flackar: int | None,
) -> tuple[int, float, int | None, float | None, list[str], list[str]]:
    """Beräknar cellantal, uppskattat fläckantal och rekommenderad cellstorlek för ekologi."""
    p = j.parametrar
    x0 = min(r.x_min for r in synliga_rutor)
    y0 = min(r.y_min for r in synliga_rutor)
    x1 = max(r.x_max for r in synliga_rutor)
    y1 = max(r.y_max for r in synliga_rutor)

    cell_angiven = p.get("cellstorlek_m")
    cell_m = float(cell_angiven) if cell_angiven is not None else 10.0
    max_celler = int(p.get("max_celler") or _STANDARD_EKOLOGI_MAX_CELLER)
    effektiv_max_flackar = (
        int(max_ekologi_flackar)
        if max_ekologi_flackar is not None
        else int(p.get("max_flackar") or _STANDARD_EKOLOGI_MAX_FLACKAR)
    )
    celler = max(1, math.ceil((x1 - x0) / cell_m)) * max(1, math.ceil((y1 - y0) / cell_m))
    flackar: int | None = None

    try:
        from ekologi import (
            STANDARD_ARTPROFILER,
            extrahera_habitatflackar,
            hamta_natverk,
            till_artprofil,
        )

        natverk_id = p.get("natverk")
        if natverk_id is not None:
            nv = hamta_natverk(str(natverk_id))
            geo_fil = j.analys.indata.get("geografi")
            nmd_fil = j.analys.indata.get("nmd")
            lager = None
            if geo_fil is not None and geo_fil.is_file():
                from geografi.markunderlag import las_markunderlag

                troskel = max(
                    (s_.troskel_m for s_ in nv.scenarier if s_.troskel_m is not None),
                    default=0.0,
                )
                geo_mark = las_markunderlag(geo_fil, (x0, y0, x1, y1), troskel)
                lager = geo_mark.nmd
            elif nmd_fil is not None and nmd_fil.is_file():
                from data_inlasning.nmd import las_nmd

                lager = las_nmd(nmd_fil)
            if lager is not None:
                eff_cell = float(cell_angiven) if cell_angiven is not None else float(lager.cell_m)
                cell_m = eff_cell
                celler = max(
                    1, int(round(lager.klasser.shape[0] * lager.cell_m / eff_cell))
                ) * max(1, int(round(lager.klasser.shape[1] * lager.cell_m / eff_cell)))
                if cell_angiven is None and celler > max_celler:
                    faktor = max(2, math.ceil(math.sqrt(celler / max_celler)))
                    while True:
                        cand_cell = float(lager.cell_m) * faktor
                        cand_ny = max(
                            1, int(round(lager.klasser.shape[0] * lager.cell_m / cand_cell))
                        )
                        cand_nx = max(
                            1, int(round(lager.klasser.shape[1] * lager.cell_m / cand_cell))
                        )
                        if cand_ny * cand_nx <= max_celler:
                            cell_m = cand_cell
                            celler = cand_ny * cand_nx
                            break
                        faktor += 1
                if celler <= _MAX_EKOLOGI_FLACK_RASTER_CELLER:
                    from data_inlasning.nmd import NMD_BYGGNAD, NmdLager, lagg_hus_som_nmd51
                    from ekologi.natverk import rensa_rivna_hus_i_nmd
                    from karna.ekologi_losare import _omsampla, las_markslagskonfig
                    from karna.geometri.mosaik import bygg_ytmosaik

                    klasser_eff = (
                        _omsampla(lager, cell_m)
                        if abs(cell_m - float(lager.cell_m)) > 1e-9
                        else lager.klasser
                    )
                    klasskoder = p.get("biotop_klasskoder")
                    biotop = isinstance(klasskoder, Mapping)
                    hus_kod = (
                        klasskoder.get("byggnad")
                        if isinstance(klasskoder, Mapping)
                        else NMD_BYGGNAD
                    )
                    if hus_kod is not None:
                        try:
                            konfig = las_markslagskonfig()
                            mos = bygg_ytmosaik(
                                [r.mapp for r in synliga_rutor], cell_m, omsampling="max"
                            )
                            slag, _ = konfig.oversatt(mos.markslag, None)
                            hus_mask = slag == 2
                            klasser_eff, _ = lagg_hus_som_nmd51(
                                NmdLager(klasser_eff, lager.x_min_m, lager.y_max_m, cell_m),
                                hus_mask,
                                mos.x_min_m,
                                mos.y_max_m,
                                cell_m,
                                int(hus_kod),
                            )
                            if not biotop:
                                klasser_eff, _ = rensa_rivna_hus_i_nmd(
                                    klasser_eff,
                                    lager.x_min_m,
                                    lager.y_max_m,
                                    cell_m,
                                    mos.markslag,
                                    mos.x_min_m,
                                    mos.y_max_m,
                                    cell_m,
                                    hus_kod=int(hus_kod),
                                )
                        except Exception:  # noqa: BLE001 - faller tillbaka om syntetisk K1-mosaik saknas
                            pass
                    profil = till_artprofil(
                        nv,
                        nv.scenario().scenario_id,
                        klasskoder=dict(klasskoder) if isinstance(klasskoder, Mapping) else None,
                    )
                    hab = extrahera_habitatflackar(
                        klasser_eff,
                        profil,
                        cell_m=cell_m,
                        x_min_m=lager.x_min_m,
                        y_max_m=lager.y_max_m,
                    )
                    flackar = len(hab.flackar)
        elif (
            p.get("artprofil") in STANDARD_ARTPROFILER
            and celler <= _MAX_EKOLOGI_FLACK_RASTER_CELLER
        ):
            from karna.ekologi_losare import las_markslagskonfig
            from karna.geometri.mosaik import bygg_ytmosaik

            profil = STANDARD_ARTPROFILER[str(p["artprofil"])]
            konfig = las_markslagskonfig()
            mos = bygg_ytmosaik(
                [r.mapp for r in synliga_rutor],
                cell_m,
                omsampling="max",
                vegetation=False,
                tillat_saknad_vegetation=True,
            )
            slag, _ = konfig.oversatt(mos.markslag, None)
            hab = extrahera_habitatflackar(
                slag,
                profil,
                cell_m=cell_m,
                x_min_m=mos.x_min_m,
                y_max_m=mos.y_max_m,
            )
            flackar = len(hab.flackar)
            celler = int(slag.size)
    except Exception:  # noqa: BLE001 - förhandsgranskning faller aldrig på valfri fläckuppskattning
        pass

    rek_cell: float | None = None
    hinder: list[str] = []
    atgarder: list[str] = []

    if celler > max_celler:
        faktor = max(2, math.ceil(math.sqrt(celler / max_celler)))
        rek_cell = float(cell_m * faktor)
        if cell_angiven is not None:
            hinder.append(
                f"{j.etikett}: {celler} celler vid cellstorlek_m={cell_m:g} m överstiger "
                f"celltaket ({max_celler})."
            )
            atgarder.append(
                f"Öka cellstorlek_m till minst {rek_cell:g} m eller minska fokusområdet."
            )
    if (
        flackar is not None
        and flackar > effektiv_max_flackar
        and max_ekologi_flackar is None
        and p.get("max_flackar") == _LOSARENS_MAX_FLACKAR
    ):
        # Åtgärdsplan 3.2: med lösarens förval följer fläckgränsen området och serverns tidsgräns;
        # lösaren väljer själv cellstorlek (eller nekar med besked). Ingen hinder här.
        from karna.ekologi_losare import antal_ekologiberakningar, ekologi_flackgrans

        try:
            grans = ekologi_flackgrans(celler, antal_ekologiberakningar(p))
        except Exception:  # noqa: BLE001 - förhandsgranskningen faller inte på uppskattningen
            grans = effektiv_max_flackar
        if flackar > grans:
            atgarder.append(
                f"{j.etikett}: {flackar} habitatfläckar ryms inte vid cellstorlek {cell_m:g} m "
                f"(högst {grans}); lösaren väljer en grövre cellstorlek själv eller nekar med "
                "besked."
            )
    elif flackar is not None and flackar > effektiv_max_flackar:
        faktor_f = max(2, math.ceil(math.sqrt(flackar / effektiv_max_flackar)))
        cand = float(cell_m * faktor_f)
        rek_cell = cand if rek_cell is None else max(rek_cell, cand)
        hinder.append(
            f"{j.etikett}: {flackar} habitatfläckar överstiger gränsen ({effektiv_max_flackar})."
        )
        atgarder.append(
            f"Öka cellstorlek_m till minst {rek_cell:g} m (adaptiv cellstorlek), höj max_flackar "
            "eller minska fokusområdet."
        )
    elif rek_cell is None and celler > _ADAPTIV_KRETS_MAL_CELLER:
        faktor_k = max(2, math.ceil(math.sqrt(celler / _ADAPTIV_KRETS_MAL_CELLER)))
        rek_cell = float(cell_m * faktor_k)

    return celler, cell_m, flackar, rek_cell, hinder, atgarder


def _har_forberaknad_horisont(j: Jobb, cell_m: float, az: int) -> bool:
    """Sant om `j` kan återanvända förberäknad `horisont.npz` i stället för horisontpass."""
    if j.ruta is None or j.scenario.lappar:
        return False
    if j.losare.namn not in (
        "dagsljus.soltimmar_mark",
        "dagsljus.svf_mark",
        "dagsljus.horisont",
    ):
        return False
    try:
        from dagsljus.floden_losare import _kandidat_horisont_mappar, _radie_m
        from dagsljus.horisont import (
            HORISONT_META_FIL,
            HORISONT_PROFIL_FIL,
            KONTRAKT_HORISONT_LAGER,
        )

        radie = float(_radie_m(j.parametrar))
        veg = bool(j.parametrar.get("vegetation", False))
        oms = str(j.parametrar.get("omsampling", "medel"))
        ruta_id = j.ruta.ruta_id

        def _matchar(hor_dir: Path, param_meta: Mapping[str, Any], rel_fil: str) -> bool:
            try:
                if (
                    int(param_meta["azimutriktningar"]) != az
                    or abs(float(param_meta["max_avstand_m"]) - radie) > 1e-6
                    or abs(float(param_meta["cellstorlek_m"]) - cell_m) > 1e-9
                    or str(param_meta.get("omsampling", "medel")) != oms
                    or bool(param_meta.get("vegetation", False)) != veg
                ):
                    return False
            except (KeyError, TypeError, ValueError):
                return False
            if not rel_fil or ".." in rel_fil:
                return False
            profil_fil = (hor_dir / rel_fil).resolve()
            return profil_fil.is_relative_to(hor_dir.resolve()) and profil_fil.is_file()

        for hor_dir in _kandidat_horisont_mappar(Path(j.ruta.mapp)):
            meta_fil = hor_dir / HORISONT_META_FIL
            if meta_fil.is_file():
                try:
                    meta = json.loads(meta_fil.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    meta = None
                if isinstance(meta, Mapping) and meta.get("kontrakt") == KONTRAKT_HORISONT_LAGER:
                    rutor_meta = meta.get("rutor")
                    rut_post = rutor_meta.get(ruta_id) if isinstance(rutor_meta, Mapping) else None
                    if (
                        isinstance(rut_post, Mapping)
                        and isinstance(rut_post.get("fil"), str)
                        and _matchar(hor_dir, meta, str(rut_post["fil"]))
                    ):
                        return True
            rut_json_fil = hor_dir / ruta_id / "horisont.json"
            if rut_json_fil.is_file():
                try:
                    rut_json = json.loads(rut_json_fil.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(rut_json, Mapping) and _matchar(
                    hor_dir, rut_json, f"{ruta_id}/{HORISONT_PROFIL_FIL}"
                ):
                    return True
    except Exception:  # noqa: BLE001 - faller säkert tillbaka till full beräkningstid
        return False
    return False


_EKOLOGI_MATT_MAX_FLACKAR = 150
"""Flest uppmätta habitatfläckar (bench/forhandsgranskning); fler ger en osäker skattning."""
_HORISONTLOSARE_MED_KUB = (
    "dagsljus.soltimmar_mark",
    "dagsljus.svf_mark",
    "dagsljus.horisont",
)
"""Lösare som håller horisontkuben (4 byte × riktning × målcell) och läser förberäknad horisont."""
_SOL_TIDSFONSTER_RAD = ((8.0, 16.0), (9.0, 15.0), (10.0, 14.0), (11.0, 13.0))
"""Tidsfönster (lokal medelsoltid, timmar) som förhandsgranskningen prövar i rådet för sol (4.2)."""


def _kal(namn: str) -> Kalibrering:
    return KALIBRERING[namn]


def _tid_s(k: Kalibrering, arbete: float, celler: float = 0.0) -> float:
    return (
        TIDSFAKTOR_SERVER
        * SAKERHETSMARGINAL_TID
        * k.marginal_tid
        * (
            k.tid_bas_s
            + k.tid_per_enhet_s * float(arbete)
            + k.tid_s_per_mcell * float(celler) / 1e6
        )
    )


def _ram_mb(k: Kalibrering, celler: float, extra_bytes: float = 0.0) -> float:
    return k.marginal_ram * (
        _BAS_RAM_MB + k.ram_mb_per_mcell * float(celler) / 1e6 + extra_bytes / 2**20
    )


def _bedom(skattning: float, grans: float | None, kalibrerad: bool) -> str | None:
    """"hinder", "varning" eller None för en skattning mot en gräns (etapp 4.1, granskningen)."""
    if grans is None:
        return None
    if kalibrerad:
        if skattning > grans:
            return "hinder"
        return "varning" if skattning > VARNINGSBAND * grans else None
    if skattning > OSAKERHET_OMATT * grans:
        return "hinder"
    return "varning" if skattning * OSAKERHET_OMATT > grans else None


def _sankgraf_celler(
    box: tuple[float, float, float, float],
    dx: float,
    fokus: tuple[float, float, float, float] | None,
) -> int:
    """Sänkgrafens cellantal räknat som lösaren gör: hela mosaiken, och för flera rutor beskuren
    pixeljusterat till fokus (`karna.inbyggda._beskar_mosaik_till_fokus`: floor/ceil)."""
    x0, y0, x1, y1 = box
    bredd = max(1, round((x1 - x0) / dx))
    hojd = max(1, round((y1 - y0) / dx))
    if fokus is None:
        return bredd * hojd
    fx0, fy0, fx1, fy1 = (float(c) for c in fokus)
    c0 = max(0, int(math.floor((fx0 - x0) / dx)))
    c1 = min(bredd, int(math.ceil((fx1 - x0) / dx)))
    r0 = max(0, int(math.floor((y1 - fy1) / dx)))
    r1 = min(hojd, int(math.ceil((y1 - fy0) / dx)))
    if c1 <= c0 or r1 <= r0:
        return bredd * hojd
    return (c1 - c0) * (r1 - r0)


@dataclass(frozen=True)
class _K1Byggnader:
    standard: int
    max_hojd_m: float | None


def _k1_byggnader(mapp: Path, memo: dict[Path, _K1Byggnader]) -> _K1Byggnader:
    """Antal byggnader med standardhöjd och högsta byggnad i rutans `byggnader.gpkg`, utan att
    läsa geometrierna (för dagsljusets andra horisontpass och luftens domänhöjd)."""
    if mapp in memo:
        return memo[mapp]
    import sqlite3

    ut = _K1Byggnader(0, None)
    fil = mapp / "byggnader.gpkg"
    if fil.is_file():
        try:
            conn = sqlite3.connect(f"file:{fil}?mode=ro", uri=True)
            try:
                rad = conn.execute(
                    "SELECT SUM(CASE WHEN hojdkalla = 'standard' THEN 1 ELSE 0 END), MAX(hojd_m) "
                    "FROM byggnader"
                ).fetchone()
            finally:
                conn.close()
            ut = _K1Byggnader(int(rad[0] or 0), None if rad[1] is None else float(rad[1]))
        except Exception:  # noqa: BLE001 - skattningen faller aldrig på registret
            ut = _K1Byggnader(0, None)
    memo[mapp] = ut
    return ut


@functools.lru_cache(maxsize=4096)
def _stralsteg(az: int, i: int, rmax_celler: float) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
    """Strålens cellföljd (dj, di) för riktning `i` av `az` (samma för alla celler; cachad,
    eftersom många jobb i en plan har samma riktningar och radie)."""
    from dagsljus.horisont import riktningar_rad, stralsekvens

    dj, di, _t = stralsekvens(float(riktningar_rad(az)[i]), rmax_celler)
    return np.asarray(dj, dtype=np.int64), np.asarray(di, dtype=np.int64)


def _cellsteg_per_riktning(
    az: int,
    riktningar: frozenset[int] | range,
    rmax_celler: float,
    form: tuple[int, int],
    fonster: tuple[int, int, int, int],
) -> dict[int, int]:
    """Antal (målcell, strålsteg) som horisontpasset räknar per riktning: för varje steg i
    strålens cellföljd, de målceller vars granne ligger inom mosaiken (samma gränser som
    `dagsljus.horisont.horisont_riktning_ruta`). Tidig avbrytning räknas inte (övre gräns)."""
    ny, nx = form
    r_a, r_b, c_a, c_b = fonster
    ut: dict[int, int] = {}
    for i in riktningar:
        dj, di = _stralsteg(int(az), int(i), float(rmax_celler))
        a0 = np.maximum(r_a, -di)
        a1 = np.minimum(r_b, ny - di)
        q0 = np.maximum(c_a, -dj)
        q1 = np.minimum(c_b, nx - dj)
        ut[int(i)] = int(np.sum(np.clip(a1 - a0, 0, None) * np.clip(q1 - q0, 0, None)))
    return ut


def _sol_riktningar(
    p: Mapping[str, Any], az: int, e_m: float, n_m: float, start_h: float, slut_h: float
) -> frozenset[int]:
    """Riktningarna som solen passerar (samma urval som lösaren gör, `aktiva_riktningar`)."""
    from dagsljus.floden_losare import _solpositioner_per_datum
    from dagsljus.matt import SoltimmarAckumulator
    from dagsljus.solposition import lat_lon_fran_3011

    lat, lon = lat_lon_fran_3011(e_m, n_m)
    datum = [str(d) for d in p.get("datum", ["2026-03-20"])]
    steg_min = float(p.get("steg_min", 10.0))
    per_dag = _solpositioner_per_datum(
        datum,
        lat,
        lon,
        steg_min,
        refraktion=bool(p.get("refraktion", False)),
        start_timme=start_h,
        slut_timme=slut_h,
    )
    sol_h = np.concatenate([h for h, _ in per_dag])
    sol_az = np.concatenate([a for _, a in per_dag])
    if sol_h.size == 0:
        return frozenset()
    ack = SoltimmarAckumulator(int(az), sol_h, sol_az, steg_min / 60.0 / len(datum), (1, 1))
    return frozenset(int(i) for i in ack.aktiva_riktningar())


@dataclass
class _DagsljusSkattning:
    mal_celler: int
    mosaik_celler: int
    ram_mb: float
    tid_s: float
    omatt_tid: list[str]
    """Varför tiden inte är mätt (tom: kalibrerad)."""
    riktningar: int
    cellsteg: int
    forberaknad: bool
    tva_pass: bool
    sol_alternativ: list[tuple[float, float, float, float]] = field(default_factory=list)
    """(start_timme, slut_timme, tid_s, ram_mb) för de tidsfönster som prövats i rådet (4.2)."""
    omatt_ram: list[str] = field(default_factory=list)
    """Varför minnet inte är mätt (tom: kalibrerat)."""
    utanfor: list[str] = field(default_factory=list)
    """Extrapolationer utanför det uppmätta området (upplysning, bedöms som kalibrerade)."""
    tid_bas_s: float = 0.0
    """Den fasta delen av `tid_s` (barnprocessens start och import), en gång per körning."""


def _dagsljus_skattning(
    j: Jobb,
    synliga_rutor: tuple[Ruta, ...],
    box: tuple[float, float, float, float],
    dx_base: float,
    bygg_memo: dict[Path, _K1Byggnader],
) -> _DagsljusSkattning:
    """Tid och toppminne för ett dagsljusjobb ur horisontpassets geometri (etapp 4.1)."""
    p = j.parametrar
    losare = j.losare.namn
    ux0, uy0, ux1, uy1 = box
    cell_m = max(1e-6, float(p.get("cellstorlek_m", max(dx_base, 1.0))))
    az = int(p.get("azimutriktningar", 36))
    omatt_tid: list[str] = []
    omatt_ram: list[str] = []
    utanfor: list[str] = []
    radie_m = float(j.radie_m or 0.0)
    form: tuple[int, int] | None = None
    fonster: tuple[int, int, int, int] | None = None
    if j.ruta is not None:
        try:
            from dagsljus.floden_losare import _mosaik_klippradie_m, _radie_m
            from dagsljus.ruta import _planera_mosaik

            radie_m = float(_radie_m(p))
            _f, _x0, _y1, bredd, hojd, fonster, _pl = _planera_mosaik(
                Path(j.ruta.mapp),
                tuple(Path(g.mapp) for g in j.grannar),
                cell_m,
                radie_m=float(_mosaik_klippradie_m(p)),
            )
            form = (int(hojd), int(bredd))
        except Exception:  # noqa: BLE001 - faller tillbaka på rutornas utbredning
            form = None
    if form is None or fonster is None:
        if j.ruta is not None and j.radie_m is not None:
            mx0, my0 = max(ux0, j.ruta.x_min - j.radie_m), max(uy0, j.ruta.y_min - j.radie_m)
            mx1, my1 = min(ux1, j.ruta.x_max + j.radie_m), min(uy1, j.ruta.y_max + j.radie_m)
            r0 = max(0, round((my1 - j.ruta.y_max) / cell_m))
            c0 = max(0, round((j.ruta.x_min - mx0) / cell_m))
            fonster = (
                r0,
                r0 + max(1, round((j.ruta.y_max - j.ruta.y_min) / cell_m)),
                c0,
                c0 + max(1, round((j.ruta.x_max - j.ruta.x_min) / cell_m)),
            )
        else:
            mx0, my0, mx1, my1 = ux0, uy0, ux1, uy1
            fonster = (
                0,
                max(1, round((my1 - my0) / cell_m)),
                0,
                max(1, round((mx1 - mx0) / cell_m)),
            )
        form = (max(1, round((my1 - my0) / cell_m)), max(1, round((mx1 - mx0) / cell_m)))
    mal = max(1, (fonster[1] - fonster[0]) * (fonster[3] - fonster[2]))
    mosaik = max(1, form[0] * form[1])
    k1_celler = mosaik * (cell_m / max(dx_base, 1e-6)) ** 2
    tva_pass = any(_k1_byggnader(Path(r.mapp), bygg_memo).standard > 0 for r in synliga_rutor)
    pass_faktor = 2 if tva_pass else 1

    ruta_mitt = (
        (0.5 * (j.ruta.x_min + j.ruta.x_max), 0.5 * (j.ruta.y_min + j.ruta.y_max))
        if j.ruta is not None
        else (0.5 * (ux0 + ux1), 0.5 * (uy0 + uy1))
    )
    riktningar: frozenset[int] | range
    sol_losare = losare in ("dagsljus.soltimmar_mark", "dagsljus.soltimmar_sammanhangande")
    if sol_losare:
        try:
            riktningar = _sol_riktningar(
                p,
                az,
                ruta_mitt[0],
                ruta_mitt[1],
                float(p.get("start_timme", 0.0)),
                float(p.get("slut_timme", 24.0)),
            )
        except Exception:  # noqa: BLE001 - alla riktningar som övre gräns
            riktningar = range(az)
            utanfor.append("solens riktningar kunde inte räknas fram (alla räknade)")
    elif losare == "dagsljus.skuggmask_vid_klockslag":
        riktningar = range(min(az, 2 * max(1, len(p.get("klockslag", [0])))))
    else:
        riktningar = range(az)

    kal_pass = _kal("dagsljus.horisontpass")
    forberaknad = losare in _HORISONTLOSARE_MED_KUB and _har_forberaknad_horisont(j, cell_m, az)
    rmax_c = radie_m / cell_m if radie_m > 0 else 0.0
    per_riktning: dict[int, int] = {}
    if losare in ("dagsljus.vsc_fasad", "dagsljus.soltimmar_fasad"):
        kal = _kal(losare)
        tid = _tid_s(kal, mosaik * pass_faktor)
        tid_bas = _tid_s(kal, 0.0)
        ram = _ram_mb(kal, mosaik * pass_faktor)
        cellsteg = 0
        if not kal.kalibrerad:
            omatt_tid.append(f"{losare} är inte uppmätt")
            omatt_ram.append(f"{losare} är inte uppmätt")
        elif mosaik > kal.matt_max_celler:
            utanfor.append(f"{mosaik} mosaikceller, fler än uppmätt ({kal.matt_max_celler})")
    else:
        if rmax_c > 0 and len(riktningar) > 0:
            try:
                per_riktning = _cellsteg_per_riktning(az, riktningar, rmax_c, form, fonster)
            except Exception:  # noqa: BLE001 - övre gräns: hela strålen för varje målcell
                per_riktning = {int(i): int(mal * rmax_c * 1.42) for i in riktningar}
                utanfor.append("strålarnas längd kunde inte räknas fram (hela strålen räknad)")
        cellsteg = sum(per_riktning.values()) * pass_faktor
        kub_bytes = 4.0 * len(riktningar) * mal * pass_faktor
        if forberaknad:
            kal_f = _kal("dagsljus.forberaknad_horisont")
            tid = _tid_s(kal_f, az * mal * pass_faktor)
            tid_bas = _tid_s(kal_f, 0.0)
            # Förberäknad horisont läses in för alla riktningar, inte bara solens (4 byte), och
            # lösaren kontrollerar kuben med `isfinite` (1 byte per värde, tillfälligt). Minnet
            # är kubens kända storlek; bara tiden är osäker utanför det uppmätta området.
            ram = _ram_mb(
                kal_f, mosaik, 5.0 * az * mal * pass_faktor + kal_f.ram_mb_per_mcell_k1 * k1_celler
                * 2**20 / 1e6
            )
            if mal > kal_f.matt_max_celler:
                utanfor.append(
                    f"förberäknad horisont med {mal} målceller, fler än uppmätt "
                    f"({kal_f.matt_max_celler})"
                )
        else:
            tid = _tid_s(kal_pass, cellsteg, mal * len(riktningar) * pass_faktor)
            tid_bas = _tid_s(kal_pass, 0.0)
            k1_bytes = kal_pass.ram_mb_per_mcell_k1 * k1_celler * 2**20 / 1e6
            if losare in _HORISONTLOSARE_MED_KUB:
                ram = _ram_mb(kal_pass, mosaik, kub_bytes + k1_bytes)
            else:
                # Sammanhängande sol och skuggmask: en synlighetsbyte (bool) per solläge och
                # målcell (`SolsynlighetAckumulator`). Tiden är horisontpassets.
                kal_s = _kal("dagsljus.solsynlighet")
                if losare == "dagsljus.skuggmask_vid_klockslag":
                    n_lagen = max(1, len(p.get("klockslag", [9.0, 12.0, 15.0, 18.0])))
                else:
                    n_lagen = len(p.get("datum", ["2026-03-20"])) * max(
                        1, round(1440.0 / float(p.get("steg_min", 10.0)))
                    )
                ram = _ram_mb(
                    kal_s,
                    mosaik,
                    kal_s.ram_byte_per_enhet * n_lagen * mal * pass_faktor + k1_bytes,
                )
                if not kal_s.ram_kalibrerad:
                    omatt_ram.append(f"minnet för {losare} är inte uppmätt")
                elif mal > kal_s.matt_max_celler:
                    utanfor.append(
                        f"minnet: {mal} målceller, fler än uppmätt ({kal_s.matt_max_celler})"
                    )
            if mal > kal_pass.matt_max_celler:
                utanfor.append(f"{mal} målceller, fler än uppmätt ({kal_pass.matt_max_celler})")

    alternativ: list[tuple[float, float, float, float]] = []
    if sol_losare and not forberaknad and per_riktning and rmax_c > 0:
        start0 = float(p.get("start_timme", 0.0))
        slut0 = float(p.get("slut_timme", 24.0))
        for start_h, slut_h in _SOL_TIDSFONSTER_RAD:
            if start_h < start0 or slut_h > slut0 or (start_h, slut_h) == (start0, slut0):
                continue
            try:
                rikt_alt = _sol_riktningar(p, az, ruta_mitt[0], ruta_mitt[1], start_h, slut_h)
                saknas = frozenset(rikt_alt) - set(per_riktning)
                if saknas:
                    per_riktning.update(
                        _cellsteg_per_riktning(az, saknas, rmax_c, form, fonster)
                    )
            except Exception:  # noqa: BLE001 - rådet utelämnas hellre än gissas
                continue
            steg_alt = sum(per_riktning[i] for i in rikt_alt) * pass_faktor
            alternativ.append(
                (
                    start_h,
                    slut_h,
                    round(_tid_s(kal_pass, steg_alt, mal * len(rikt_alt) * pass_faktor), 1),
                    round(
                        _ram_mb(
                            kal_pass,
                            mosaik,
                            4.0 * len(rikt_alt) * mal * pass_faktor
                            + kal_pass.ram_mb_per_mcell_k1 * k1_celler * 2**20 / 1e6,
                        ),
                        1,
                    ),
                )
            )
    return _DagsljusSkattning(
        mal_celler=int(mal),
        mosaik_celler=int(mosaik),
        ram_mb=float(ram),
        tid_s=float(tid),
        omatt_tid=omatt_tid,
        riktningar=len(riktningar),
        cellsteg=int(cellsteg),
        forberaknad=bool(forberaknad),
        tva_pass=bool(tva_pass),
        sol_alternativ=alternativ,
        omatt_ram=omatt_ram,
        utanfor=utanfor,
        tid_bas_s=tid_bas,
    )


def _luft_skattning(
    j: Jobb,
    synliga_rutor: tuple[Ruta, ...],
    box: tuple[float, float, float, float],
    dx_base: float,
    bygg_memo: dict[Path, _K1Byggnader],
) -> tuple[int, float, float]:
    """(3D-celler per riktning, tid_s, ram_mb) för luftens LBM-vindlösare (L6): kostnaden är
    3D-celler × tidssteg × riktningar, där tidsstegen är genomströmningar × nx / u_lattice."""
    p = j.parametrar
    ux0, uy0, ux1, uy1 = box
    dx = max(dx_base, float(p.get("dx_m", 4.0)))
    hojd = p.get("hojd_doman_m")
    if hojd is None:
        hogsta = max(
            (
                b.max_hojd_m
                for b in (_k1_byggnader(Path(r.mapp), bygg_memo) for r in synliga_rutor)
                if b.max_hojd_m is not None
            ),
            default=30.0,
        )
        hojd = max(2.0 * hogsta, 6.0 * dx)
    nz = max(6, math.ceil(float(hojd) / dx))
    upp = float(p.get("buffert_uppstroms_m", 80.0))
    ned = float(p.get("buffert_nedstroms_m", 160.0))
    sid = float(p.get("buffert_sidor_m", 60.0))
    n_rikt = int(p.get("riktningar", 4))
    g = float(p.get("genomstromningar", 2.0))
    u_ref = float(p.get("u_ref_m_s", 5.0))
    z_ref = float(p.get("z_ref_m", 10.0))
    z0 = float(p.get("z0_m", 0.5))
    try:
        from luft.lbm import MACH_FAKTOR_STANDARD, U_LATTICE_MAX
    except Exception:  # noqa: BLE001
        MACH_FAKTOR_STANDARD, U_LATTICE_MAX = 2.5, 0.1  # noqa: N806
    z_topp = (nz - 0.5) * dx
    kvot = math.log((z_topp + z0) / z0) / math.log((z_ref + z0) / z0) if z0 > 0 else 1.0
    u_lat = min(0.15 / (math.sqrt(3.0) * MACH_FAKTOR_STANDARD * max(kvot, 1e-6)), U_LATTICE_MAX)
    _ = u_ref
    bredd, hojd_xy = ux1 - ux0, uy1 - uy0
    arbete = 0.0
    celler_max = 0
    for i in range(max(1, n_rikt)):
        v = math.radians(i * 360.0 / max(1, n_rikt))
        langs = abs(bredd * math.sin(v)) + abs(hojd_xy * math.cos(v)) + upp + ned
        tvars = abs(bredd * math.cos(v)) + abs(hojd_xy * math.sin(v)) + 2.0 * sid
        nx, ny = max(1, math.ceil(langs / dx)), max(1, math.ceil(tvars / dx))
        steg = 2.0 * g * nx / u_lat
        arbete += nx * ny * nz * steg
        celler_max = max(celler_max, nx * ny * nz)
    kal = _kal("luft")
    if p.get("backend") == "klient":
        # Vinden är räknad i webbläsaren (KL3): servern läser fälten och räknar bara vidare.
        # Kvar är uppackning och efterbearbetning, ca 200 byte per cell och sekunder per riktning.
        return celler_max, 5.0 * max(1, n_rikt), _ram_mb(kal, 0.0, 200.0 * celler_max)
    # LBM D3Q19 i float32: två fördelningsuppsättningar och hjälpfält, ca 200 byte per cell.
    return celler_max, _tid_s(kal, arbete), _ram_mb(kal, 0.0, 200.0 * celler_max)


def _dagsljus_cellalternativ(
    j: Jobb,
    synliga_rutor: tuple[Ruta, ...],
    box: tuple[float, float, float, float],
    dx_base: float,
    bygg_memo: dict[Path, _K1Byggnader],
    ram_grans: float | None,
    tid_grans: float | None,
    celltak: tuple[int, int, str] | None,
) -> tuple[float, float, float] | None:
    """Minsta grövre cellstorlek (2 eller 4 gånger) som ryms enligt förhandsgranskningen själv:
    (cellstorlek_m, tid_s, ram_mb), eller None (4.2: rådet ges bara om det ryms)."""
    cell = float(j.parametrar.get("cellstorlek_m", max(dx_base, 1.0)))
    for faktor in (2, 4):
        ny = cell * faktor
        try:
            alt = _dagsljus_skattning(
                replace(j, parametrar={**j.parametrar, "cellstorlek_m": ny}),
                synliga_rutor,
                box,
                dx_base,
                bygg_memo,
            )
        except Exception:  # noqa: BLE001 - rådet utelämnas hellre än gissas
            continue
        if (
            (tid_grans is None or alt.tid_s <= tid_grans)
            and (ram_grans is None or alt.ram_mb <= ram_grans)
            and (celltak is None or alt.mosaik_celler <= celltak[1])
        ):
            return ny, round(alt.tid_s, 1), round(alt.ram_mb, 1)
    return None


_ATGARD_MINDRE_OMRADE = (
    "Skapa ett projekt med mindre avgränsning (i webben eller med MCP:s projekt_skapa); "
    "ett befintligt projekts avgränsning går inte att ändra."
)
def _cell_rad(cell_alternativ: tuple[float, float, float] | None) -> str:
    if cell_alternativ is None:
        return (
            "Inte heller med 2 eller 4 gånger grövre celler ryms jobbet enligt "
            "förhandsgranskningen; det går inte att räkna på servern med de inställningar som "
            "prövats."
        )
    cell, tid_s, ram_mb = cell_alternativ
    return (
        f"Räkna i en egen fråga (K20, MCP:s fraga_skapa) med cellstorlek_m = {cell:g}: skattas "
        f"{tid_s:.0f} s och {ram_mb:.0f} MB. Cellstorleken går inte att ändra i webben."
    )


def _atgard_for_losare(
    losare: str,
    rek_cell: float | None,
    *,
    orsak: str = "tid",
    sol_alternativ: Sequence[tuple[float, float, float, float]] = (),
    cell_alternativ: tuple[float, float, float] | None = None,
    ram_grans_mb: float | None = None,
    tid_grans_s: float | None = None,
) -> str:
    """Ett råd som går att följa (etapp 4.2): varje inställning som nämns går att ändra i
    webben eller i frågan, och det står var. `orsak` är "tid", "ram" eller "celltak". Råd som
    byter en inställning ges bara när förhandsgranskningen själv skattar att den nya ryms.
    Råden är prövade i `bench/forhandsgranskning` (README.md, "Råden")."""
    if losare == "vatten.2d":
        return (
            "Välj skyfallsmetoden graf i stället för 2D (webben: skyfallsmetod), eller ange "
            "subgrid_faktor=2 (eller högre) i frågan; webben väljer subgrid_faktor själv för "
            "större områden. Eller: " + _ATGARD_MINDRE_OMRADE
        )
    if losare == "vatten.dynamik" and orsak == "tid":
        # Statisk fyllning är snabbare (15 mot 23 s vid 3,5 M) men kräver mer minne (827 mot
        # 725 MB, bench/tillrinning): rådet gäller bara tiden.
        return (
            "Välj statisk beräkning i stället för dynamisk (webben: beräkningstyp statisk), "
            "eller: " + _ATGARD_MINDRE_OMRADE
        )
    if losare.startswith("vatten."):
        return _ATGARD_MINDRE_OMRADE
    if losare in ("dagsljus.soltimmar_mark", "dagsljus.soltimmar_sammanhangande") and (
        orsak != "celltak"
    ):
        ryms = [
            a
            for a in sol_alternativ
            if (tid_grans_s is None or a[2] <= tid_grans_s)
            and (ram_grans_mb is None or a[3] <= ram_grans_mb)
        ]
        if ryms:
            start_h, slut_h, tid_s, ram_mb = ryms[0]
            return (
                "Välj ett kortare tidsfönster för solen, så räknas färre solriktningar: med "
                f"{start_h:g}–{slut_h:g} skattas {tid_s:.0f} s och {ram_mb:.0f} MB, och "
                "soltimmarna räknas då bara inom fönstret (webben: solinställningarnas start- "
                "och sluttimme; i frågan: start_timme och slut_timme). "
                "Ett datum i stället för två hjälper inte när datumen är vår- och höstdagjämning "
                "(solen passerar samma riktningar)."
                + (" Eller: " + _cell_rad(cell_alternativ) if cell_alternativ else "")
            )
        return "Inte ens tidsfönstret 11–13 ryms. " + _cell_rad(cell_alternativ)
    if losare.startswith("dagsljus."):
        # Ett dagsljusjobb är en K1-ruta med horisontbuffert: en mindre avgränsning ger färre
        # jobb men inte mindre jobb. Grövre celler hjälper (sol 1 874 m: 509 s i 1 m, 54 s i 2 m).
        return _cell_rad(cell_alternativ)
    if losare.startswith("ekologi."):
        cell = f"minst {rek_cell:g} m" if rek_cell is not None else "ett större värde"
        return f"Ange cellstorlek_m = {cell} i frågan. Eller: " + _ATGARD_MINDRE_OMRADE
    if losare.startswith("luft."):
        return (
            "Vindlösaren (LBM) är tung på serverns processor: minska riktningar eller "
            "genomstromningar, eller öka dx_m, i frågans luftparametrar."
        )
    return _ATGARD_MINDRE_OMRADE


def forhandsgranska(
    plan: Plan,
    *,
    ram_grans_mb: float | None = None,
    tid_grans_s: float | None = None,
    max_ekologi_flackar: int | None = None,
    kontrollera_indata_nan: bool = True,
) -> ForhandsgranskningResultat:
    """Deterministisk förhandsgranskning av en `Plan` före start (A9).

    Beräknar per jobb uppskattat antal celler (ur K1-rutor och fokus), uppskattad topp-RAM (MB),
    uppskattad körtid (s), samt för ekologi fläckantal och rekommenderad adaptiv cellstorlek.
    Nekar körningen i förväg (`godkand = False`) om RAM-gräns, tidsgräns, ekologi-fläckgräns
    eller kända blockerande luckor (`over_troskel`/NaN i indata) överskrids.
    """
    ram_grans = _validera_grans_positiv(ram_grans_mb, "ram_grans_mb")
    tid_grans = _validera_grans_positiv(tid_grans_s, "tid_grans_s")
    if max_ekologi_flackar is not None:
        if isinstance(max_ekologi_flackar, bool) or not isinstance(max_ekologi_flackar, int):
            raise LosarFel(
                f"max_ekologi_flackar måste vara ett heltal >= 2, fick {max_ekologi_flackar!r}."
            )
        if max_ekologi_flackar < 2:
            raise LosarFel(
                f"max_ekologi_flackar måste vara >= 2, fick {max_ekologi_flackar}."
            )

    ruta_memo: dict[Path, _RutaMeta] = {}
    bygg_memo: dict[Path, _K1Byggnader] = {}
    alla_osakra: set[str] = set()
    jobb_bas_s: list[float] = []
    jobb_ut: list[JobbForhandsgranskning] = []
    alla_hinder: list[str] = []
    alla_atgarder: list[str] = []
    alla_varningar: list[str] = []

    def _lagg_till(mal: list[str], text: str) -> None:
        if text not in mal:
            mal.append(text)

    for j in plan.jobb:
        synliga_rutor = j.rutor or (
            j.scenario.rutor if j.ruta is None else (j.ruta, *j.grannar)
        )
        losare = j.losare.namn
        hinder: list[str] = []
        atgarder: list[str] = []
        varningar: list[str] = []
        metas: list[_RutaMeta] = []

        if synliga_rutor:
            metas = [_las_ruta_meta(r.mapp, ruta_memo) for r in synliga_rutor]
            dx_base = min((m.pixelstorlek_m for m in metas if m.pixelstorlek_m > 0), default=1.0)
            ux0 = min(r.x_min for r in synliga_rutor)
            uy0 = min(r.y_min for r in synliga_rutor)
            ux1 = max(r.x_max for r in synliga_rutor)
            uy1 = max(r.y_max for r in synliga_rutor)
            nan_mark = sum(m.nan_mark for m in metas)
            tot_mark = sum(m.totalt_mark for m in metas)
            nan_terrang = sum(m.nan_terrang for m in metas)
            tot_terrang = sum(m.totalt_terrang for m in metas)
        else:
            dx_base = 1.0
            ux0 = uy0 = ux1 = uy1 = 0.0
            nan_mark = tot_mark = nan_terrang = tot_terrang = 0

        nan_celler = (
            nan_terrang if (losare.startswith("dagsljus.") and nan_terrang > 0) else nan_mark
        )
        ekologi_flackar: int | None = None
        rek_cell: float | None = None
        omatt_tid: list[str] = []
        omatt_ram: list[str] = []
        utanfor: list[str] = []
        tid_bas = 0.0
        dagsljus: _DagsljusSkattning | None = None
        celltak: tuple[int, int, str] | None = None
        sol_alternativ: list[tuple[float, float, float, float]] = []
        box = (ux0, uy0, ux1, uy1)

        if losare.startswith("ekologi.") and synliga_rutor:
            celler, _cell_m, ekologi_flackar, rek_cell, e_hinder, e_atg = _ekologi_detaljer(
                j, synliga_rutor, max_ekologi_flackar=max_ekologi_flackar
            )
            if not j.i_cache:
                for h in e_hinder:
                    _lagg_till(hinder, h)
                for a in e_atg:
                    _lagg_till(atgarder, a)
            kal = _kal("ekologi.konnektivitet")
            k1_celler = max(1, round((ux1 - ux0) / dx_base)) * max(
                1, round((uy1 - uy0) / dx_base)
            )
            if ekologi_flackar is None:
                n_par = 0
                omatt_tid.append("antalet habitatfläckar kunde inte räknas fram")
            else:
                n_par = ekologi_flackar * (ekologi_flackar - 1) // 2
                if ekologi_flackar > _EKOLOGI_MATT_MAX_FLACKAR:
                    utanfor.append(
                        f"{ekologi_flackar} habitatfläckar, fler än uppmätt "
                        f"({_EKOLOGI_MATT_MAX_FLACKAR})"
                    )
            if k1_celler > kal.matt_max_celler:
                utanfor.append(f"{k1_celler} K1-celler, fler än uppmätt ({kal.matt_max_celler})")
            tid_skattad = _tid_s(kal, n_par, k1_celler)
            tid_bas = _tid_s(kal, 0.0)
            ram_skattad = _ram_mb(kal, k1_celler)
        elif losare.startswith("dagsljus.") and synliga_rutor:
            d = _dagsljus_skattning(j, synliga_rutor, box, dx_base, bygg_memo)
            celler = d.mal_celler
            tid_skattad, ram_skattad = d.tid_s, d.ram_mb
            omatt_tid.extend(d.omatt_tid)
            omatt_ram.extend(d.omatt_ram)
            utanfor.extend(d.utanfor)
            tid_bas = d.tid_bas_s
            dagsljus = d
            sol_alternativ = d.sol_alternativ
            try:
                from dagsljus.floden_losare import max_dagsljus_celler

                celltak = (d.mosaik_celler, max_dagsljus_celler(), "FLODEN_MAX_DAGSLJUS_CELLER")
            except Exception:  # noqa: BLE001 - ogiltigt tak: lösaren säger det själv
                celltak = None
        elif losare == "vatten.2d" and synliga_rutor:
            bx0, by0, bx1, by1 = ux0, uy0, ux1, uy1
            if j.analys.fokus is not None:
                fx0, fy0, fx1, fy1 = j.analys.fokus
                cx0, cy0, cx1, cy1 = max(bx0, fx0), max(by0, fy0), min(bx1, fx1), min(by1, fy1)
                if cx1 > cx0 and cy1 > cy0:
                    bx0, by0, bx1, by1 = cx0, cy0, cx1, cy1
            base_celler = max(1, round((bx1 - bx0) / dx_base)) * max(
                1, round((by1 - by0) / dx_base)
            )
            subgrid = max(1, int(j.parametrar.get("subgrid_faktor", 1)))
            celler = max(1, math.ceil(base_celler / (subgrid * subgrid)))
            varakt_min = float(j.parametrar.get("varaktighet_min", 60.0))
            dx_eff = max(0.25, dx_base * subgrid)
            kal = _kal("vatten.2d")
            tid_skattad = _tid_s(kal, celler * max(0.25, varakt_min / 60.0) / dx_eff)
            tid_bas = _tid_s(kal, 0.0)
            ram_skattad = _ram_mb(kal, celler)
            omatt_tid.append("2D-lösaren är inte uppmätt")
            omatt_ram.append("2D-lösaren är inte uppmätt")
        elif losare in ("vatten.dynamik", "vatten.statisk_fyllning") and synliga_rutor:
            bx0, by0, bx1, by1 = ux0, uy0, ux1, uy1
            if len(synliga_rutor) > 1 and j.analys.fokus is not None:
                fx0, fy0, fx1, fy1 = j.analys.fokus
                cx0, cy0, cx1, cy1 = max(bx0, fx0), max(by0, fy0), min(bx1, fx1), min(by1, fy1)
                if cx1 > cx0 and cy1 > cy0:
                    bx0, by0, bx1, by1 = cx0, cy0, cx1, cy1
            celler = _sankgraf_celler(
                (ux0, uy0, ux1, uy1),
                dx_base,
                j.analys.fokus if len(synliga_rutor) > 1 else None,
            )
            kal = _kal(losare)
            tid_skattad = _tid_s(kal, celler)
            tid_bas = _tid_s(kal, 0.0)
            ram_skattad = _ram_mb(kal, celler)
            if celler > kal.matt_max_celler:
                utanfor.append(f"{celler} celler, fler än uppmätt ({kal.matt_max_celler})")
            try:
                from karna.inbyggda import max_sankgraf_celler

                celltak = (celler, max_sankgraf_celler(), "FLODEN_MAX_SANKGRAF_CELLER")
            except Exception:  # noqa: BLE001 - ogiltigt tak: lösaren säger det själv
                celltak = None
        elif losare.startswith("vatten.") and synliga_rutor:
            celler = max(1, round((ux1 - ux0) / dx_base)) * max(1, round((uy1 - uy0) / dx_base))
            kal = _kal("vatten.statisk_fyllning")
            tid_skattad = _tid_s(kal, celler)
            tid_bas = _tid_s(kal, 0.0)
            ram_skattad = _ram_mb(kal, celler)
            omatt_tid.append(f"{losare} är inte uppmätt")
            omatt_ram.append(f"{losare} är inte uppmätt")
        elif losare.startswith("luft.") and synliga_rutor:
            celler, tid_skattad, ram_skattad = _luft_skattning(
                j, synliga_rutor, box, dx_base, bygg_memo
            )
            tid_bas = _tid_s(_kal("luft"), 0.0)
            omatt_tid.append("luftens vindlösare är bara uppmätt på grova rutnät")
            omatt_ram.append("luftens minne är inte uppmätt i projektstorlek")
        elif synliga_rutor:
            celler = max(1, round((ux1 - ux0) / dx_base)) * max(1, round((uy1 - uy0) / dx_base))
            kal = _kal("buller" if losare.startswith("buller.") else "ovrigt")
            tid_skattad = _tid_s(kal, celler)
            tid_bas = _tid_s(kal, 0.0)
            ram_skattad = _ram_mb(kal, celler)
            omatt_tid.append(f"{losare} är inte uppmätt")
            omatt_ram.append(f"{losare} är inte uppmätt")
        else:
            celler = 0
            tid_skattad = 0.0
            ram_skattad = _BAS_RAM_MB

        if j.i_cache:
            ram_mb = 0.0
            tid_s = 0.0
        else:
            ram_mb = round(ram_skattad, 2)
            tid_s = round(tid_skattad, 3)
            if omatt_tid:
                alla_osakra.add(j.etikett)
            jobb_bas_s.append(min(tid_bas, tid_s))

            if kontrollera_indata_nan:
                karna_ids = (
                    {j.ruta.ruta_id}
                    if j.ruta is not None
                    else {r.ruta_id for r in synliga_rutor}
                )
                over_manifest = _manifest_over_troskel_rutor(j, synliga_rutor)
                katastrof_rutor: list[tuple[str, int, int, float]] = []
                over_block_rutor: list[str] = []
                for r, m in zip(synliga_rutor, metas, strict=True):
                    if losare.startswith("dagsljus."):
                        a_t = (m.nan_terrang / m.totalt_terrang) if m.totalt_terrang > 0 else -1.0
                        a_m = (m.nan_mark / m.totalt_mark) if m.totalt_mark > 0 else -1.0
                        if a_t >= a_m and m.totalt_terrang > 0:
                            nan_r, tot_r = m.nan_terrang, m.totalt_terrang
                        else:
                            nan_r, tot_r = m.nan_mark, m.totalt_mark
                    else:
                        nan_r, tot_r = (
                            (m.nan_mark, m.totalt_mark)
                            if m.totalt_mark > 0
                            else (m.nan_terrang, m.totalt_terrang)
                        )
                    andel_r = (nan_r / tot_r) if tot_r > 0 else 0.0
                    ar_hel_nan = tot_r > 0 and nan_r >= tot_r
                    ar_karna_over_grans = (
                        r.ruta_id in karna_ids
                        and tot_r > 0
                        and andel_r >= MAX_TILLATEN_KARNA_NAN_ANDEL
                    )
                    if ar_hel_nan or ar_karna_over_grans:
                        katastrof_rutor.append((r.ruta_id, nan_r, tot_r, andel_r))
                        continue
                    har_over_flagga = m.over_troskel_recept or (r.ruta_id in over_manifest)
                    if har_over_flagga:
                        rapp_andel = over_manifest.get(r.ruta_id)
                        if rapp_andel is None:
                            rapp_andel = m.recept_nan_andel
                        if rapp_andel is not None:
                            if rapp_andel >= MAX_TILLATEN_KARNA_NAN_ANDEL:
                                over_block_rutor.append(r.ruta_id)
                        elif tot_r > 0 and nan_r > 0:
                            if andel_r >= MAX_TILLATEN_KARNA_NAN_ANDEL:
                                over_block_rutor.append(r.ruta_id)
                        else:
                            over_block_rutor.append(r.ruta_id)

                if over_block_rutor:
                    _lagg_till(
                        hinder,
                        f"{j.etikett}: blockerande höjdmodellluckor (over_troskel) i "
                        f"{', '.join(sorted(set(over_block_rutor))[:5])}.",
                    )
                    _lagg_till(
                        atgarder,
                        "Fyll eller mappa om de trasiga K1-rutorna innan körning, eller flytta "
                        "projektet till en godkänd geografiversion.",
                    )
                if katastrof_rutor:
                    detalj = ", ".join(
                        f"{rid} ({100.0 * andel:.1f} % NaN, {n_bad}/{n_tot})"
                        for rid, n_bad, n_tot, andel in katastrof_rutor[:5]
                    )
                    _lagg_till(
                        hinder,
                        f"{j.etikett}: katastrofala höjdluckor (>= "
                        f"{100.0 * MAX_TILLATEN_KARNA_NAN_ANDEL:.0f} % NaN i kärnruta eller "
                        f"100 % NaN): {detalj}.",
                    )
                    _lagg_till(
                        atgarder,
                        "Mappa om de trasiga K1-rutorna med komplett höjddata, begränsa "
                        "fokusområdet till rutor med giltig höjddata eller flytta projektet "
                        "till en godkänd geografiversion.",
                    )
                elif not over_block_rutor and nan_celler > 0:
                    tot_for_pct = (
                        tot_terrang
                        if (losare.startswith("dagsljus.") and tot_terrang > 0)
                        else tot_mark
                    )
                    andel_pct = 100.0 * nan_celler / max(1, tot_for_pct)
                    _lagg_till(
                        varningar,
                        f"{j.etikett}: {nan_celler} celler ({andel_pct:.1f} %) saknar höjddata "
                        "(NaN); körningen tillåts utan gissade höjder och osäkra delar markeras "
                        "med rött osäkerhetsraster (osaker_data).",
                    )

            cell_alternativ: tuple[float, float, float] | None = None
            if dagsljus is not None and (
                (tid_grans is not None and tid_s > tid_grans)
                or (ram_grans is not None and ram_mb > ram_grans)
                or (celltak is not None and celltak[0] > celltak[1])
            ):
                cell_alternativ = _dagsljus_cellalternativ(
                    j, synliga_rutor, box, dx_base, bygg_memo, ram_grans, tid_grans, celltak
                )
            atgard = functools.partial(
                _atgard_for_losare,
                losare,
                rek_cell,
                sol_alternativ=sol_alternativ,
                cell_alternativ=cell_alternativ,
                ram_grans_mb=ram_grans,
                tid_grans_s=tid_grans,
            )

            if celltak is not None and celltak[0] > celltak[1]:
                # Lösaren stoppar själv över taket: säkert hinder, oavsett skattningen.
                _lagg_till(
                    hinder,
                    f"{j.etikett}: {celltak[0]} celler överstiger serverns celltak "
                    f"{celltak[1]} ({celltak[2]}); lösaren stoppar jobbet innan det räknar.",
                )
                _lagg_till(atgarder, atgard(orsak="celltak"))
            tid_bedomd = (
                tid_s - min(tid_bas, tid_s)
                if tid_grans is not None and tid_grans < MIN_BEDOMBAR_TIDSGRANS_S
                else tid_s
            )
            for vad, skattat, bedomt, grans, omatt, enhet in (
                ("ram", ram_mb, ram_mb, ram_grans, omatt_ram, "MB"),
                ("tid", tid_s, tid_bedomd, tid_grans, omatt_tid, "s"),
            ):
                bedomning = _bedom(bedomt, grans, not omatt)
                if bedomning is None or grans is None:
                    continue
                namn = "topp-RAM" if vad == "ram" else "körtid"
                if bedomning == "hinder":
                    _lagg_till(
                        hinder,
                        f"{j.etikett}: uppskattad {namn} {skattat:.1f} {enhet} ({celler} celler) "
                        f"överstiger gränsen {grans:.1f} {enhet}."
                        + (f" Skattningen är osäker: {'; '.join(omatt)}." if omatt else ""),
                    )
                    _lagg_till(atgarder, atgard(orsak=vad))
                else:
                    vakt = "minnesvakten" if vad == "ram" else "tidsgränsen"
                    _lagg_till(
                        varningar,
                        f"{j.etikett}: körningen kan komma att avbrytas av {vakt}: uppskattad "
                        f"{namn} {skattat:.1f} {enhet} ({celler} celler) mot gränsen "
                        f"{grans:.1f} {enhet}."
                        + (
                            f" Skattningen är osäker: {'; '.join(omatt)}."
                            if omatt
                            else (
                                " Skattningen har marginal; servern är uppmätt."
                                if vad == "tid"
                                else " Skattningen har marginal."
                            )
                        ),
                    )

        for h in hinder:
            _lagg_till(alla_hinder, h)
        for a in atgarder:
            _lagg_till(alla_atgarder, a)
        for v in varningar:
            _lagg_till(alla_varningar, v)

        jobb_ut.append(
            JobbForhandsgranskning(
                etikett=j.etikett,
                analys_id=j.analys.id,
                losare=losare,
                scenario_id=j.scenario.id,
                ruta_id=None if j.ruta is None else j.ruta.ruta_id,
                i_cache=j.i_cache,
                uppskattat_celler=int(celler),
                uppskattad_ram_mb=ram_mb,
                uppskattad_tid_s=tid_s,
                ekologi_flackar=ekologi_flackar,
                rekommenderad_cellstorlek_m=rek_cell,
                nan_celler=int(nan_celler),
                hinder=tuple(hinder),
                atgarder=tuple(atgarder),
                varningar=tuple(varningar),
                skattning_osaker=() if j.i_cache else (*omatt_tid, *omatt_ram, *utanfor),
            )
        )

    # Den fasta delen (barnprocessens start och import, 1–2 s) betalas en gång per körning, inte
    # per jobb: alla jobb i en körning går i samma barnprocess.
    total_tid = round(
        sum(j.uppskattad_tid_s for j in jobb_ut) - sum(jobb_bas_s) + max(jobb_bas_s, default=0.0),
        3,
    )
    max_ram = round(max((j.uppskattad_ram_mb for j in jobb_ut), default=0.0), 2)
    # Varje jobb ryms (annars finns redan ett hinder). Når summan tidsgränsen avbryts körningen,
    # men klara jobb ligger kvar i cachen och en ny körning fortsätter (A10).
    if (
        tid_grans is not None
        and len(jobb_ut) > 1
        and not alla_hinder
        and _bedom(
            total_tid - max(jobb_bas_s, default=0.0)
            if tid_grans < MIN_BEDOMBAR_TIDSGRANS_S
            else total_tid,
            tid_grans,
            not alla_osakra,
        )
        is not None
    ):
        _lagg_till(
            alla_varningar,
            f"Körningen kan komma att avbrytas av tidsgränsen: total uppskattad körtid för "
            f"{len(jobb_ut)} jobb är {total_tid:.1f} s mot gränsen {tid_grans:.1f} s (gränsen "
            "gäller hela körningen). Klara jobb sparas; starta körningen igen så fortsätter "
            "den, eller kör analyserna var för sig.",
        )

    return ForhandsgranskningResultat(
        godkand=not alla_hinder,
        jobb=tuple(jobb_ut),
        hinder=tuple(alla_hinder),
        atgarder=tuple(alla_atgarder),
        varningar=tuple(alla_varningar),
        total_uppskattad_tid_s=total_tid,
        max_uppskattad_ram_mb=max_ram,
        ram_grans_mb=ram_grans,
        tid_grans_s=tid_grans,
        max_ekologi_flackar=max_ekologi_flackar,
    )


def las_jobbutdata(cache: ResultatCache, nyckel: str) -> dict[str, Any]:
    """Läser `utdata.json` för ett cachat jobb."""
    data: dict[str, Any] = json.loads(
        (cache.jobbmapp(nyckel) / "utdata.json").read_text(encoding="utf-8")
    )
    return data


@dataclass
class Korresultat:
    """Resultatet av en körd fråga."""

    plan: Plan
    utmapp: Path
    sammanstallning: dict[str, Any]


def kor_utredning(
    fraga: KorbarFraga,
    cache: ResultatCache,
    utmapp: str | Path,
    *,
    plan: Plan | None = None,
    tidsgrans_s: float | None = None,
    forhandsgranska_granser: ForhandsgranskningGranser | None = None,
    on_jobb_klart: Callable[[Jobb, int, int], None] | None = None,
) -> Korresultat:
    """Kör alla jobb som inte finns i cachen och sammanställer resultatet i `utmapp`.

    Varje färdigt jobb skrivs atomiskt till `ResultatCache` omedelbart när just det jobbet
    blir klart (A10), så att ett avbrott vid `tidsgrans_s` eller fel lämnar alla tidigare
    färdiga jobb komplett sparade i cachen med `run.json`. En omstart räknar därmed bara de
    återstående jobben.

    Om `forhandsgranska_granser` anges körs `forhandsgranska` före start (A9) och kastar
    `ForhandsgranskningFel` innan något jobb startas om en gräns överskrids.
    """
    from karna.jamfor import kor_jamforelse

    tidsgrans = _validera_grans_positiv(tidsgrans_s, "tidsgrans_s")
    t_start = time.perf_counter()
    plan = plan or planera(fraga, cache)

    if forhandsgranska_granser is not None:
        granskning = forhandsgranska(
            plan,
            ram_grans_mb=forhandsgranska_granser.ram_grans_mb,
            tid_grans_s=forhandsgranska_granser.tid_grans_s,
            max_ekologi_flackar=forhandsgranska_granser.max_ekologi_flackar,
            kontrollera_indata_nan=forhandsgranska_granser.kontrollera_indata_nan,
        )
        if not granskning.godkand:
            raise ForhandsgranskningFel(granskning)

    totalt = len(plan.jobb)
    sparade = 0
    for idx, j in enumerate(plan.jobb):
        if j.i_cache or cache.finns("jobb", j.nyckel):
            if not j.i_cache:
                j.i_cache = True
            j.kortid_s = 0.0
            j.utdata = las_jobbutdata(cache, j.nyckel)
            sparade += 1
            if on_jobb_klart is not None:
                on_jobb_klart(j, idx + 1, totalt)
            continue

        if tidsgrans is not None:
            forfluten = time.perf_counter() - t_start
            if forfluten >= tidsgrans:
                raise TidsgransFel(
                    f"Körningen avbröts vid tidsgränsen ({forfluten:.2f} s >= {tidsgrans:.2f} s) "
                    f"före jobb {idx + 1}/{totalt} ({j.etikett}). "
                    f"{sparade} av {totalt} jobb är redan sparade i resultatcachen; "
                    "starta om för att bara räkna de återstående jobben.",
                    sparade_jobb=sparade,
                    totalt_jobb=totalt,
                    forfluten_s=forfluten,
                    tidsgrans_s=tidsgrans,
                    avbrutet_jobb=j.etikett,
                )

        # Varje jobb skrivs atomiskt till ResultatCache direkt när det blir klart (A10).
        _skriv_jobb_atomiskt_i_cache(j, cache, plan)
        j.utdata = las_jobbutdata(cache, j.nyckel)
        sparade += 1
        if on_jobb_klart is not None:
            on_jobb_klart(j, idx + 1, totalt)

        if tidsgrans is not None and idx + 1 < totalt:
            har_kvar_att_kora = any(
                not (k.i_cache or cache.finns("jobb", k.nyckel)) for k in plan.jobb[idx + 1 :]
            )
            if har_kvar_att_kora:
                forfluten = time.perf_counter() - t_start
                if forfluten >= tidsgrans:
                    nasta = plan.jobb[idx + 1]
                    raise TidsgransFel(
                        f"Körningen nådde tidsgränsen ({forfluten:.2f} s >= {tidsgrans:.2f} s) "
                        f"efter jobb {idx + 1}/{totalt} ({j.etikett}). "
                        f"{sparade} av {totalt} jobb är redan sparade i resultatcachen; "
                        "starta om för att bara räkna de återstående jobben.",
                        sparade_jobb=sparade,
                        totalt_jobb=totalt,
                        forfluten_s=forfluten,
                        tidsgrans_s=tidsgrans,
                        avbrutet_jobb=nasta.etikett,
                    )

    ut = Path(utmapp)
    if ut.exists():
        # Töm bara en mapp som är ett tidigare frågeresultat, aldrig en godtycklig katalog.
        if any(ut.iterdir()) and not (ut / "sammanstallning.json").is_file():
            raise LosarFel(
                f"Utmappen {ut} finns och är inte ett tidigare frågeresultat; "
                "välj en ny eller tom mapp."
            )
        shutil.rmtree(ut)
    ut.mkdir(parents=True)
    for j in plan.jobb:
        mal = ut / j.analys.id / j.scenario.id
        if j.ruta is not None:
            mal = mal / j.ruta.ruta_id
        shutil.copytree(cache.jobbmapp(j.nyckel) / "utdata", mal)
        _kopiera_atomiskt(cache.jobbmapp(j.nyckel) / "run.json", mal / "run.json")

    jamforelser = [kor_jamforelse(jf, plan, cache, ut / "jamforelser") for jf in fraga.jamforelser]

    sammanstallning: dict[str, Any] = {
        "kontrakt": KONTRAKT_SAMMANSTALLNING,
        "fraga_id": fraga.fraga_id,
        "beskrivning": fraga.beskrivning,
        "scenarier": {
            sid: {
                "nyckel": s.nyckel,
                "rutor": {r.ruta_id: r.hash for r in s.rutor},
                "lappar": [str(p) for p in s.lappar],
            }
            for sid, s in plan.scenarier.items()
        },
        "jobb": [
            {
                "analys": j.analys.id,
                "losare": j.losare.namn,
                "version": j.losare.version,
                "scenario": j.scenario.id,
                "ruta": None if j.ruta is None else j.ruta.ruta_id,
                "nyckel": j.nyckel,
                "fran_cache": j.i_cache,
                "kortid_s": round(j.kortid_s or 0.0, 6),
                "matvarden": j.utdata.get("matvarden", {}),
                "varningar": j.utdata.get("varningar", []),
            }
            for j in plan.jobb
        ],
        "jamforelser": jamforelser,
        "sammanfattning": {
            **plan.sammanfattning(),
            "total_tid_s": round(time.perf_counter() - t_start, 6),
        },
    }
    _skriv_text_atomiskt(
        ut / "sammanstallning.json",
        json.dumps(sammanstallning, indent=2, ensure_ascii=False) + "\n",
    )
    indata = []
    if fraga.kalla is not None:
        indata.append(FilPost(roll="fraga", fil=str(fraga.kalla), sha256=sha256_fil(fraga.kalla)))
    manifest = skapa_manifest(
        modul="karna",
        indata=indata,
        parametrar={"fraga_id": fraga.fraga_id},
        utdata=[
            FilPost(
                roll="sammanstallning",
                fil="sammanstallning.json",
                sha256=sha256_fil(ut / "sammanstallning.json"),
            )
        ],
        matvarden=dict(sammanstallning["sammanfattning"]),
    )
    _skriv_manifest_atomiskt(manifest, ut / "run.json")
    return Korresultat(plan=plan, utmapp=ut, sammanstallning=sammanstallning)


def beskriv_plan(plan: Plan) -> list[Mapping[str, Any]]:
    """Läsbar beskrivning av planen, för `floden fraga plan`."""
    return [
        {
            "jobb": j.etikett,
            "losare": f"{j.losare.namn}@{j.losare.version}",
            "radie_m": j.radie_m,
            "grannar": [g.ruta_id for g in j.grannar],
            "nyckel": j.nyckel[:12],
            "status": "i cache" if j.i_cache else "körs",
        }
        for j in plan.jobb
    ]
