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
import json
import math
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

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


def _atgard_for_losare(losare: str, rek_cell: float | None) -> str:
    if losare == "vatten.2d":
        return "Minska fokusområdet eller välj subgrid_faktor=2 (eller högre) för vatten.2d."
    if losare.startswith("vatten."):
        return "Minska fokusområdet (vatten_ruta_3011) eller kör via bakgrundsarbetare."
    if losare.startswith("dagsljus."):
        return (
            "Minska fokusområdet, öka cellstorlek_m (t.ex. från 1 m till 2 m) eller minska "
            "azimutriktningar."
        )
    if losare.startswith("ekologi."):
        if rek_cell is not None:
            return f"Öka cellstorlek_m till minst {rek_cell:g} m eller minska fokusområdet."
        return "Öka cellstorlek_m eller minska fokusområdet."
    return "Minska fokusområdet eller kör via bakgrundsarbetare."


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
        ram_bytes_override: float | None = None

        if losare.startswith("ekologi.") and synliga_rutor:
            celler, _cell_m, ekologi_flackar, rek_cell, e_hinder, e_atg = _ekologi_detaljer(
                j, synliga_rutor, max_ekologi_flackar=max_ekologi_flackar
            )
            if not j.i_cache:
                for h in e_hinder:
                    _lagg_till(hinder, h)
                for a in e_atg:
                    _lagg_till(atgarder, a)
            par_faktor = 1.0
            if ekologi_flackar is not None and ekologi_flackar >= 2:
                n_par = min(60, ekologi_flackar * (ekologi_flackar - 1) // 2)
                par_faktor = max(1.0, n_par / 10.0)
            bytes_per_cell = 600.0
            s_per_cell = 1.5e-4 * par_faktor
        elif losare.startswith("dagsljus.") and synliga_rutor:
            cell_m = max(1e-6, float(j.parametrar.get("cellstorlek_m", max(dx_base, 1.0))))
            if j.ruta is not None and j.radie_m is not None:
                mx0 = max(ux0, j.ruta.x_min - j.radie_m)
                my0 = max(uy0, j.ruta.y_min - j.radie_m)
                mx1 = min(ux1, j.ruta.x_max + j.radie_m)
                my1 = min(uy1, j.ruta.y_max + j.radie_m)
                mal_celler = max(1, round((j.ruta.x_max - j.ruta.x_min) / cell_m)) * max(
                    1, round((j.ruta.y_max - j.ruta.y_min) / cell_m)
                )
            else:
                mx0, my0, mx1, my1 = ux0, uy0, ux1, uy1
                mal_celler = max(1, round((mx1 - mx0) / cell_m)) * max(
                    1, round((my1 - my0) / cell_m)
                )
            mosaik_celler = max(1, round((mx1 - mx0) / cell_m)) * max(
                1, round((my1 - my0) / cell_m)
            )
            celler = mal_celler
            az = int(j.parametrar.get("azimutriktningar", 36))
            if losare == "dagsljus.vsc_fasad":
                # VSC bygger MaxPyramid över DSM-mosaiken utan helhorisontkub (az, H, W).
                ram_bytes_override = mosaik_celler * 64.0
                s_per_cell = 8.0e-5 * (az / 36.0)
            else:
                # DSM-mosaik (48 B/cell) + horisontkub (4 * az B/cell) över målfönstret.
                ram_bytes_override = mosaik_celler * 48.0 + mal_celler * 4.0 * az
                if _har_forberaknad_horisont(j, cell_m, az):
                    s_per_cell = 1.5e-5
                else:
                    s_per_cell = 6.0e-5 * (az / 36.0)
            bytes_per_cell = ram_bytes_override / max(1, celler)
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
            bytes_per_cell = 280.0
            s_per_cell = 1.8e-4 * max(0.25, varakt_min / 60.0) / dx_eff
        elif losare == "vatten.dynamik" and synliga_rutor:
            bx0, by0, bx1, by1 = ux0, uy0, ux1, uy1
            if len(synliga_rutor) > 1 and j.analys.fokus is not None:
                fx0, fy0, fx1, fy1 = j.analys.fokus
                cx0, cy0, cx1, cy1 = max(bx0, fx0), max(by0, fy0), min(bx1, fx1), min(by1, fy1)
                if cx1 > cx0 and cy1 > cy0:
                    bx0, by0, bx1, by1 = cx0, cy0, cx1, cy1
            celler = max(1, round((bx1 - bx0) / dx_base)) * max(1, round((by1 - by0) / dx_base))
            bytes_per_cell = 200.0
            s_per_cell = 4.0e-5
        elif losare.startswith("vatten.") and synliga_rutor:
            bx0, by0, bx1, by1 = ux0, uy0, ux1, uy1
            if len(synliga_rutor) > 1 and j.analys.fokus is not None:
                fx0, fy0, fx1, fy1 = j.analys.fokus
                cx0, cy0, cx1, cy1 = max(bx0, fx0), max(by0, fy0), min(bx1, fx1), min(by1, fy1)
                if cx1 > cx0 and cy1 > cy0:
                    bx0, by0, bx1, by1 = cx0, cy0, cx1, cy1
            celler = max(1, round((bx1 - bx0) / dx_base)) * max(1, round((by1 - by0) / dx_base))
            bytes_per_cell = 160.0
            s_per_cell = 2.5e-5
        elif losare.startswith("luft.") and synliga_rutor:
            dx_luft = max(dx_base, float(j.parametrar.get("dx_m", 4.0)))
            celler = max(1, round((ux1 - ux0) / dx_luft)) * max(1, round((uy1 - uy0) / dx_luft))
            bytes_per_cell = 320.0
            s_per_cell = 1.2e-4
        elif losare.startswith("buller.") and synliga_rutor:
            celler = max(1, round((ux1 - ux0) / dx_base)) * max(1, round((uy1 - uy0) / dx_base))
            bytes_per_cell = 220.0
            s_per_cell = 8.0e-5
        elif synliga_rutor:
            celler = max(1, round((ux1 - ux0) / dx_base)) * max(1, round((uy1 - uy0) / dx_base))
            bytes_per_cell = 96.0
            s_per_cell = 1.0e-5
        else:
            celler = 0
            bytes_per_cell = 0.0
            s_per_cell = 0.0

        if j.i_cache:
            ram_mb = 0.0
            tid_s = 0.0
        else:
            eff_ram_bytes = (
                ram_bytes_override
                if ram_bytes_override is not None
                else celler * bytes_per_cell
            )
            ram_mb = round(_BAS_RAM_MB + eff_ram_bytes / (1024.0 * 1024.0), 2)
            tid_s = round(celler * s_per_cell, 3)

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

            if ram_grans is not None and ram_mb > ram_grans:
                _lagg_till(
                    hinder,
                    f"{j.etikett}: uppskattad topp-RAM {ram_mb:.1f} MB ({celler} celler) "
                    f"överstiger gränsen {ram_grans:.1f} MB.",
                )
                _lagg_till(atgarder, _atgard_for_losare(losare, rek_cell))

            if tid_grans is not None and tid_s > tid_grans:
                _lagg_till(
                    hinder,
                    f"{j.etikett}: uppskattad körtid {tid_s:.1f} s ({celler} celler) "
                    f"överstiger gränsen {tid_grans:.1f} s.",
                )
                _lagg_till(atgarder, _atgard_for_losare(losare, rek_cell))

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
            )
        )

    total_tid = round(sum(j.uppskattad_tid_s for j in jobb_ut), 3)
    max_ram = round(max((j.uppskattad_ram_mb for j in jobb_ut), default=0.0), 2)
    if tid_grans is not None and total_tid > tid_grans and len(jobb_ut) > 1:
        _lagg_till(
            alla_hinder,
            f"Total uppskattad körtid för {len(jobb_ut)} jobb är {total_tid:.1f} s, "
            f"över tidsgränsen {tid_grans:.1f} s.",
        )
        _lagg_till(
            alla_atgarder,
            "Dela upp frågan i färre analyser/scenarier, minska fokusområdet eller kör via "
            "bakgrundsarbetare.",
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
