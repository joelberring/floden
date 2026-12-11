#!/usr/bin/env python3
# ruff: noqa: E501
"""Röktest av Floden mot HTTP, med driftens miljö (paket 0.1 i åtgärdsplanen 2026-12-03).

Startar servern som `deploy/start.sh` gör i avbildningen (`floden webb --ingen-bygg --server asgi
--host 0.0.0.0 ... --konfig config.toml`) med miljön ur `docker-compose.prod.yml` (tjänsten `floden`:
exekutor `process`, minnesgräns per jobb ur minnesbudgeten (utan containergräns 2 200 MB),
körtidsgräns 300 s, högst 2 samtidiga beräkningar)
och kör huvudflödet för demokvarteret via HTTP:

  (a) läget idag (skyfall, sol, ekologi),
  (b) ritat förslag med alla solinställningar (förval, datum och tidsfönster, sammanhängande sol,
      VSC och sol vid klockslag),
  (c) rapporter med kontroll och export till Word och PDF,
  (d) två nästan samtidiga `POST /api/analys/ekologi` (synkron väg).

Varje steg ger GODKÄNT eller UNDERKÄNT med besked, tid och toppminne (servern och dess barnprocesser,
summerat RSS, mätt i /proc när skriptet själv startat servern). Alla steg körs även om ett faller.

Kända fel står i `FORVANTADE_FEL` med fynd-id. Ett känt fel som faller med sin kända felbild ger
FÖRVÄNTAT FEL och gör inte körningen röd. Faller steget på något annat sätt blir det UNDERKÄNT. Går ett
känt fel igenom skrivs en VARNING: då ska raden tas bort ur listan.

Mot en server som redan är igång (t.ex. efter deploy): `--bas-url https://...`. Då startas ingen egen
server, och bara läsande steg körs om inte `--tillat-korningar` anges. Kräver servern inloggning
skickas sessionen med `--huvud "Cookie: ..."` (och för skrivande steg CSRF-huvudet, se docs/KONTO.md).

Felkod: 0 om inget oväntat fel, 1 om något steg föll oväntat, 2 om servern inte gick att starta.

    PYTHONPATH=src python tools/roktest.py
    python tools/roktest.py --bas-url https://floden.berring.se --huvud "Cookie: ..."
"""

from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
COMPOSE_FIL = REPO / "docker-compose.prod.yml"
PROJEKT = "demokvarteret"
KV = f"/api/kartverktyg/{PROJEKT}"

ANALYSER = ("vatten.skyfall", "dagsljus.sol", "ekologi.konnektivitet")
"""Demokvarterets analyser i kartverktyget (samma som steg 4b–4c i röktestet 2026-12-03)."""

NYTT_HUS_RING: tuple[tuple[float, float], ...] = (
    (151_296.0, 6_580_219.0),
    (151_310.0, 6_580_219.0),
    (151_310.0, 6_580_259.0),
    (151_296.0, 6_580_259.0),
)
"""Demovärldens nya hus, 14 x 40 m (EPSG:3011), = `demovarld.varld.nytt_hus_polygon(NORMAL.varld())`.

Står här som tal så att skriptet kan köras mot en server utan repots `src/` (testet i
`tests/verktyg/test_roktest.py` håller det lika med demovärlden)."""
NYTT_HUS_HOJD_M = 18.0

BULLER_VAGSEGMENT: list[dict[str, Any]] = [
    {
        "id": "roktest_gata_1",
        "koordinater": [[151_350.0, 6_580_210.0], [151_350.0, 6_580_490.0]],
        "adt_fordon_dygn": 6000.0,
        "hastighet_km_h": 50.0,
        "andel_tung_pct": 8.0,
    }
]
"""Syntetisk huvudgata i demokvarterets mittstråk (EPSG:3011) för buller-röktest."""

TILLAGG_LOKALT: Mapping[str, str] = {"FLODEN_TILLAT_UTAN_INLOGGNING": "1"}
"""Det enda som skiljer från driften: ingen inloggning (som röktestet 2026-12-03, steg 3b)."""

DRIFTENS_KARNVARDEN: Mapping[str, str] = {
    "FLODEN_EXEKUTOR": "process",
    "FLODEN_JOBB_MAX_TID_S": "300",
}
"""Värden som röktestet förutsätter. Ändras de i compose-filen säger skriptet till (inte tyst)."""


# --------------------------------------------------------------------------- kända fel


@dataclass(frozen=True)
class Forvantat:
    """Ett känt fel: fynd-id, kort beskrivning och felbilden (regex mot stegets felbesked)."""

    fynd: str
    beskrivning: str
    felbild: str


T6_KROCK_TEXT = "T6-krock: anrop {nr} gav HTTP 500 med FileNotFoundError för spec-filen (.subproc_spec_"
"""Skriptets eget besked när krocken i T6 har setts (bara när serverns svar innehåller både
`FileNotFoundError` och `.subproc_spec_`); felbilden matchar bara den här meningen."""
T6B_TEXT = "T6b: /api/halsa visade pagaende=0 under hela ekologianropet"
"""Skriptets eget besked när ett synkront ekologianrop inte syns i kön."""

FORVANTADE_FEL: Mapping[str, Forvantat] = {}
"""Steg-id -> känt fel. Krymp listan när ett fel är rättat (skriptet varnar när ett går igenom).
Tom sedan åtgärdsplan 3.1 (T1, skuggmaskens jämförelse, rättad)."""


GODKANT = "GODKÄNT"
UNDERKANT = "UNDERKÄNT"
FORVANTAT = "FÖRVÄNTAT FEL"
OVANTAT_GODKANT = "GODKÄNT (förväntat fel gick igenom)"
HOPPAT = "HOPPAT ÖVER"


def klassa(steg_id: str, godkant: bool, besked: str) -> tuple[str, str | None]:
    """Utfall och eventuell anmärkning för ett steg, med hänsyn till `FORVANTADE_FEL`."""
    kant = FORVANTADE_FEL.get(steg_id)
    if kant is None:
        return (GODKANT if godkant else UNDERKANT), None
    if godkant:
        return OVANTAT_GODKANT, (
            f"VARNING: {kant.fynd} är förväntat fel men gick igenom. Ta bort '{steg_id}' ur "
            "FORVANTADE_FEL i tools/roktest.py."
        )
    if re.search(kant.felbild, besked):
        return FORVANTAT, f"känt fel {kant.fynd}: {kant.beskrivning}"
    return UNDERKANT, (
        f"Steget har känt fel {kant.fynd}, men felbeskedet matchar inte den kända felbilden "
        f"/{kant.felbild}/: något annat har gått sönder."
    )


# --------------------------------------------------------------------------- driftens miljö

_ENV_RAD = re.compile(r"^\s+([A-Z][A-Z0-9_]*):\s*\"?\$\{([A-Z0-9_]+):-([^}]*)\}\"?\s*$")


def driftens_miljo(compose: Path = COMPOSE_FIL, tjanst: str = "floden") -> dict[str, str]:
    """Förvalen (`${NAMN:-förval}`) i tjänstens `environment` i compose-filen.

    Läser filen rad för rad (ingen YAML-modul i beroendena). Bara variabler med icke-tomt förval tas
    med; tomma förval betyder "inte satt" i driften.
    """
    ut: dict[str, str] = {}
    i_tjanst = False
    i_miljo = False
    for rad in compose.read_text(encoding="utf-8").splitlines():
        if re.match(r"^  [a-z][a-z0-9_-]*:\s*$", rad):
            i_tjanst = rad.strip() == f"{tjanst}:"
            i_miljo = False
            continue
        if not i_tjanst:
            continue
        if re.match(r"^    [a-z_]+:", rad):
            i_miljo = rad.strip() == "environment:"
            continue
        if not i_miljo:
            continue
        m = _ENV_RAD.match(rad)
        if m and m.group(1) == m.group(2) and m.group(3) != "":
            ut[m.group(1)] = m.group(3)
    return ut


# --------------------------------------------------------------------------- minne


def _barn_till(rot: int) -> list[int]:
    """`rot` och alla dess efterkommande processer (Linux /proc)."""
    foraldrar: dict[int, int] = {}
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            stat = (p / "stat").read_text()
        except OSError:
            continue
        # ppid är fjärde fältet efter "(namn)"; namnet kan innehålla mellanslag.
        efter = stat.rsplit(")", 1)[-1].split()
        if len(efter) >= 2:
            foraldrar[int(p.name)] = int(efter[1])
    ut = [rot]
    i = 0
    while i < len(ut):
        ut.extend(pid for pid, pp in foraldrar.items() if pp == ut[i])
        i += 1
    return ut


def _rss_mb(pid: int) -> float:
    try:
        for rad in Path(f"/proc/{pid}/status").read_text().splitlines():
            if rad.startswith("VmRSS:"):
                return int(rad.split()[1]) / 1024.0
    except (OSError, ValueError):
        pass
    return 0.0


class Minnesmatare:
    """Samplar summerat RSS för servern med barn, och största enskilda barnprocess, var 0,2 s."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._lock = threading.Lock()
        self._topp_totalt = 0.0
        self._topp_barn = 0.0
        self._topp_totalt_hela = 0.0
        self._stopp = threading.Event()
        self._trad = threading.Thread(target=self._kor, daemon=True)
        self._trad.start()

    def _kor(self) -> None:
        while not self._stopp.wait(0.2):
            self.sampla()

    def sampla(self) -> None:
        pids = _barn_till(self.pid)
        rss = {p: _rss_mb(p) for p in pids}
        totalt = sum(rss.values())
        barn = max((v for p, v in rss.items() if p != self.pid), default=0.0)
        with self._lock:
            self._topp_totalt = max(self._topp_totalt, totalt)
            self._topp_barn = max(self._topp_barn, barn)
            self._topp_totalt_hela = max(self._topp_totalt_hela, totalt)

    def nollstall(self) -> None:
        with self._lock:
            self._topp_totalt = 0.0
            self._topp_barn = 0.0
        self.sampla()

    def topp(self) -> tuple[float, float]:
        with self._lock:
            return self._topp_totalt, self._topp_barn

    def topp_hela(self) -> float:
        with self._lock:
            return self._topp_totalt_hela

    def stoppa(self) -> None:
        self._stopp.set()
        self._trad.join(timeout=2)


# --------------------------------------------------------------------------- HTTP


class StegFel(Exception):
    """Ett steg föll; texten är beskedet som skrivs ut."""


@dataclass
class Svar:
    status: int
    huvud: dict[str, str]
    data: bytes

    def json(self) -> Any:
        try:
            return json.loads(self.data.decode("utf-8"))
        except ValueError as exc:
            raise StegFel(f"svaret är inte JSON (HTTP {self.status}): {self.data[:200]!r}") from exc


class Klient:
    def __init__(self, bas_url: str, huvud: Mapping[str, str]) -> None:
        self.bas = bas_url.rstrip("/")
        self.huvud = dict(huvud)

    def anrop(
        self, verb: str, sokvag: str, kropp: Any = None, *, tidsgrans_s: float = 120.0
    ) -> Svar:
        data = None if kropp is None else json.dumps(kropp).encode("utf-8")
        huvud = {"Accept": "application/json", **self.huvud}
        if data is not None:
            huvud["Content-Type"] = "application/json"
        req = urllib.request.Request(self.bas + sokvag, data=data, method=verb, headers=huvud)
        try:
            with urllib.request.urlopen(req, timeout=tidsgrans_s) as r:
                return Svar(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
        except urllib.error.HTTPError as exc:
            return Svar(exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read())
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise StegFel(f"{verb} {sokvag}: inget svar ({exc})") from exc

    def json(
        self,
        verb: str,
        sokvag: str,
        kropp: Any = None,
        *,
        vantat: Sequence[int] = (200,),
        tidsgrans_s: float = 120.0,
    ) -> Any:
        s = self.anrop(verb, sokvag, kropp, tidsgrans_s=tidsgrans_s)
        if s.status not in vantat:
            raise StegFel(f"{verb} {sokvag}: HTTP {s.status}: {_kort(s.data)}")
        return s.json()


def _kort(data: bytes, n: int = 400) -> str:
    text = data.decode("utf-8", errors="replace")
    try:
        d = json.loads(text)
        if isinstance(d, dict) and d.get("fel"):
            text = str(d["fel"])
    except ValueError:
        pass
    return text if len(text) <= n else text[:n] + " …"


# --------------------------------------------------------------------------- körningens delade läge


@dataclass
class Kontext:
    klient: Klient
    lokal: bool
    korning_tidsgrans_s: float
    korid: str
    """Unikt för den här körningen (förslagets namn), så att tidigare körningar inte återanvänds."""
    lage_idag: dict[str, str] = field(default_factory=dict)
    """mall -> körnings-id för läget idag."""
    forslag: dict[str, str] = field(default_factory=dict)
    """mall -> körnings-id för ritat förslag med förvald sol."""
    forslag_slug: str | None = None

    def vanta_korning(self, korning_id: str) -> dict[str, Any]:
        slut = time.monotonic() + self.korning_tidsgrans_s
        while True:
            st = self.klient.json("GET", f"/api/korningar/{urllib.parse.quote(korning_id)}")
            if st.get("status") == "klar":
                return dict(st)
            if st.get("status") == "fel":
                raise StegFel(
                    f"körningen {korning_id} slutade med fel: {st.get('fel')}"
                    + (f" ({st['fel_forklaring']})" if st.get("fel_forklaring") else "")
                )
            if time.monotonic() > slut:
                raise StegFel(
                    f"körningen {korning_id} blev inte klar på {self.korning_tidsgrans_s:.0f} s "
                    f"(status {st.get('status')}, framsteg {st.get('framsteg')})"
                )
            time.sleep(1.0)

    def kontrollera_resultat(self, korning_id: str, *, jamforelse: bool) -> str:
        res = self.klient.json("GET", f"/api/korningar/{urllib.parse.quote(korning_id)}/resultat")
        lager = res.get("lager") or []
        if not lager:
            raise StegFel(f"körningen {korning_id} har inga lager i resultatet")
        primart = next((x for x in lager if x.get("primar")), lager[0])
        s = self.klient.anrop(
            "GET",
            f"/api/korningar/{urllib.parse.quote(korning_id)}/lager/"
            f"{urllib.parse.quote(str(primart['id']))}.png",
        )
        if s.status != 200 or not s.data.startswith(b"\x89PNG"):
            raise StegFel(f"lagret {primart['id']} gav HTTP {s.status}, inte en PNG")
        jf = res.get("jamforelser") or []
        if jamforelse and not jf:
            raise StegFel(f"körningen {korning_id} saknar jämförelse före/efter")
        return f"{len(lager)} lager, {len(jf)} jämförelser"


def _kor_och_vanta(
    ctx: Kontext, sokvag: str, kropp: Mapping[str, Any], *, jamforelse: bool
) -> tuple[dict[str, str], list[str]]:
    """POST `.../kor`, vänta på varje körning och läs resultatet. Ger (mall -> id, rader)."""
    svar = ctx.klient.json("POST", sokvag, dict(kropp), vantat=(202,))
    ids: dict[str, str] = {}
    rader: list[str] = []
    fel: list[str] = []
    for f in svar.get("fragor", []):
        kid = str(f["korning"]["korning_id"])
        ids[str(f["mall"])] = kid
        t0 = time.monotonic()
        try:
            ctx.vanta_korning(kid)
            info = ctx.kontrollera_resultat(kid, jamforelse=jamforelse)
            rader.append(f"{f['mall']}: klar på {time.monotonic() - t0:.1f} s, {info} ({kid})")
        except StegFel as exc:
            fel.append(f"{f['mall']}: {exc}")
    if not ids:
        raise StegFel(f"POST {sokvag} startade inga körningar: {svar}")
    if fel:
        raise StegFel("; ".join(fel))
    return ids, rader


# --------------------------------------------------------------------------- stegen


def steg_halsa(ctx: Kontext) -> str:
    h = ctx.klient.json("GET", "/api/halsa")
    if h.get("status") != "ok":
        raise StegFel(f"/api/halsa status {h.get('status')!r}")
    if ctx.lokal and h.get("exekutor") != "process":
        raise StegFel(f"exekutor är {h.get('exekutor')!r}, driften kör 'process'")
    return (
        f"status ok, exekutor {h.get('exekutor')}, commit {h.get('commit')}, "
        f"kö {h.get('ko')}, RSS {h.get('minne_rss_mb')} MB, minnesgräns {h.get('minne_grans_mb')} MB"
    )


def steg_projekt(ctx: Kontext) -> str:
    p = ctx.klient.json("GET", "/api/projekt")
    f = ctx.klient.json("GET", "/api/fragor")
    info = ctx.klient.json("GET", KV)
    ids = {str(a.get("id")) for a in info.get("analyser", [])}
    saknas = [a for a in ANALYSER if a not in ids]
    if saknas:
        raise StegFel(f"demokvarteret saknar analyserna {saknas} (har {sorted(ids)})")
    antal_p = len(p.get("projekt", p) if isinstance(p, dict) else p)
    antal_f = len(f.get("fragor", f) if isinstance(f, dict) else f)
    return f"{antal_p} projekt, {antal_f} frågor, analyser {sorted(ids)}"


def steg_lage_idag(ctx: Kontext) -> str:
    kropp = {"analyser": list(ANALYSER)}
    plan = ctx.klient.json("POST", f"{KV}/lage-idag/plan", kropp)
    ids, rader = _kor_och_vanta(ctx, f"{KV}/lage-idag/kor", kropp, jamforelse=False)
    ctx.lage_idag = ids
    return f"plan {plan.get('uppskattad_tid_s')} s uppskattat; " + "; ".join(rader)


def steg_lage_idag_status(ctx: Kontext) -> str:
    st = ctx.klient.json("GET", f"{KV}/lage-idag/status")
    k = st.get("korningar", [])
    return f"{len(k)} körningar: " + ", ".join(
        f"{x.get('mall')}={x.get('status', {}).get('status')}" for x in k
    )


def steg_rita_forslag(ctx: Kontext) -> str:
    ring = [[e, n] for e, n in NYTT_HUS_RING]
    ring.append(ring[0])
    andring = {
        "typ": "byggnad_ny",
        "andring_id": "nytt_hus",
        "geometri": {"type": "Polygon", "coordinates": [ring]},
        "egenskaper": {"hojd_m": NYTT_HUS_HOJD_M},
    }
    d = ctx.klient.json(
        "POST", f"{KV}/scenarier", {"namn": f"Röktest {ctx.korid}", "andringar": [andring]}
    )
    slug = d.get("slug")
    if not isinstance(slug, str) or not slug:
        raise StegFel(f"förslaget fick inget namn: {d}")
    ctx.forslag_slug = slug
    return f"förslaget '{slug}' sparat (nytt hus 14 x 40 m, {NYTT_HUS_HOJD_M:g} m)"


def _forslag_sokvag(ctx: Kontext) -> str:
    if ctx.forslag_slug is None:
        raise StegFel("inget ritat förslag (steget forslag-rita föll eller kördes inte)")
    return f"{KV}/scenarier/{urllib.parse.quote(ctx.forslag_slug)}/kor"


def steg_forslag_forval(ctx: Kontext) -> str:
    ids, rader = _kor_och_vanta(
        ctx, _forslag_sokvag(ctx), {"analyser": list(ANALYSER)}, jamforelse=True
    )
    ctx.forslag = ids
    return "; ".join(rader)


def _sol_steg(sol: Mapping[str, Any], *, lage_idag: bool = False) -> Callable[[Kontext], str]:
    def steg(ctx: Kontext) -> str:
        sokvag = f"{KV}/lage-idag/kor" if lage_idag else _forslag_sokvag(ctx)
        _, rader = _kor_och_vanta(
            ctx, sokvag, {"analyser": ["dagsljus.sol"], "sol": dict(sol)}, jamforelse=not lage_idag
        )
        return f"sol {json.dumps(sol, ensure_ascii=False)}: " + "; ".join(rader)

    return steg


def _rapport(ctx: Kontext, amne: str, korning_id: str | None) -> str:
    if korning_id is None:
        raise StegFel(f"ingen körning för {amne} (ett tidigare steg föll)")
    url = f"/api/projekt/{PROJEKT}/rapporter"
    d = ctx.klient.json("POST", url, {"amne": amne, "korning_id": korning_id}, vantat=(202,))
    status_url = str(d["status_url"])
    slut = time.monotonic() + ctx.korning_tidsgrans_s
    while True:
        st = ctx.klient.json("GET", status_url)
        if st.get("status") in ("klar", "fel"):
            break
        if time.monotonic() > slut:
            raise StegFel(f"rapportjobbet {d.get('jobb_id')} blev inte klart (steg {st.get('steg')})")
        time.sleep(1.0)
    if st.get("status") != "klar":
        raise StegFel(f"rapportjobbet {d.get('jobb_id')} slutade med fel: {st.get('fel')}")
    k = st.get("kontroll") or {}
    if not (k.get("godkand") is True and k.get("exporterad") is True):
        raise StegFel(f"rapporten {st.get('rapport_id')}: kontrollen {k}")
    lankar = st.get("lankar") or {}
    delar: list[str] = []
    for fmt in ("pdf", "word"):
        if fmt not in lankar:
            raise StegFel(f"rapporten {st.get('rapport_id')} saknar länk till {fmt}")
        s = ctx.klient.anrop("GET", str(lankar[fmt]))
        if s.status != 200:
            raise StegFel(f"{fmt}: HTTP {s.status}")
        delar.append(f"{fmt} {_kontrollera_fil(fmt, s.data)}")
    return f"rapport {st.get('rapport_id')} ({korning_id}): kontroll godkänd, " + ", ".join(delar)


def _kontrollera_fil(fmt: str, data: bytes) -> str:
    kb = len(data) / 1024.0
    if fmt == "pdf":
        if not data.startswith(b"%PDF"):
            raise StegFel("PDF-filen börjar inte med %PDF")
        try:
            from pypdf import PdfReader
        except ImportError:
            return f"{kb:.0f} kB"
        try:
            sidor = len(PdfReader(io.BytesIO(data)).pages)
        except Exception as exc:  # noqa: BLE001 - varje läsfel är ett underkännande
            raise StegFel(f"PDF-filen går inte att läsa: {exc}") from exc
        return f"{kb:.0f} kB, {sidor} sidor"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            dok = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise StegFel(f"Word-filen går inte att öppna: {exc}") from exc
    if b"<w:body" not in dok:
        raise StegFel("Word-filen saknar dokumentkropp")
    return f"{kb:.0f} kB"


def _rapport_steg(amne: str, kalla: str, mall: str) -> Callable[[Kontext], str]:
    def steg(ctx: Kontext) -> str:
        ids = ctx.lage_idag if kalla == "lage_idag" else ctx.forslag
        return _rapport(ctx, amne, ids.get(mall))

    return steg


def steg_rapporter_lista(ctx: Kontext) -> str:
    d = ctx.klient.json("GET", f"/api/projekt/{PROJEKT}/rapporter")
    return f"{len(d.get('rapporter', []))} rapporter i listan"


EKOLOGI_KROCKFORSOK = 3
"""Antal försök att återskapa krocken i T6 innan steget räknas som att T6 inte gick att återskapa."""


_ANVANDA_MAX_FLACKAR: set[int] = set()


def _ny_ekologi_kropp() -> dict[str, Any]:
    """Kropp för `POST /api/analys/ekologi` som inte kan tas ur cachen.

    Ett anrop med samma kropp som en tidigare körning svarar ur cachen utan barnprocess (uppmätt:
    0,0 s), och då kan varken krocken eller kön prövas. `max_flackar` ingår i körningens nyckel men
    ändrar inget för demokvarteret (färre fläckar än taket), så ett nytt värde ger en ny körning.
    """
    ledig = [v for v in range(121, 501) if v not in _ANVANDA_MAX_FLACKAR]
    varde = random.choice(ledig)
    _ANVANDA_MAX_FLACKAR.add(varde)
    return {"omrade_id": PROJEKT, "max_flackar": varde}


def _t6_krock(s: Svar) -> bool:
    text = s.data.decode("utf-8", errors="replace")
    return s.status == 500 and "FileNotFoundError" in text and ".subproc_spec_" in text


def steg_ekologi_samtidigt(ctx: Kontext) -> str:
    """T6: två `POST /api/analys/ekologi` med samma kropp, 0,5 s isär, upp till `EKOLOGI_KROCKFORSOK` gånger
    (ny kropp per försök, se `_ny_ekologi_kropp`).

    Regel:
    - Varje svar som inte är 200, 409, 429, 503 eller T6-krocken (HTTP 500 med `FileNotFoundError` och
      `.subproc_spec_`), och varje uteblivet svar, är ett ANNAT fel: steget faller med ett besked som
      inte matchar T6 (rött), även om krocken också syntes.
    - Syns krocken (och inget annat fel) faller steget med T6-beskedet (förväntat fel).
    - Krockar anropen inte i något försök, och inget annat fel uppstår, går steget igenom: då varnar
      skriptet att T6 inte gick att återskapa (grönt).
    """
    rader: list[str] = []
    andra_fel: list[str] = []
    krock: str | None = None
    for forsok in range(1, EKOLOGI_KROCKFORSOK + 1):
        kropp = _ny_ekologi_kropp()
        utfall: list[tuple[float, Svar | str]] = [(0.0, "ej startat"), (0.0, "ej startat")]

        def anropa(
            i: int, utfall: list[tuple[float, Svar | str]], kropp: dict[str, Any]
        ) -> None:
            t0 = time.monotonic()
            try:
                s: Svar | str = ctx.klient.anrop(
                    "POST", "/api/analys/ekologi", kropp, tidsgrans_s=400
                )
            except StegFel as exc:
                s = str(exc)
            utfall[i] = (time.monotonic() - t0, s)

        tradar = [threading.Thread(target=anropa, args=(i, utfall, kropp)) for i in range(2)]
        tradar[0].start()
        time.sleep(0.5)
        tradar[1].start()
        for t in tradar:
            t.join()
        delar: list[str] = []
        for nr, (tid, s) in enumerate(utfall, start=1):
            if isinstance(s, str):
                andra_fel.append(f"försök {forsok}, anrop {nr}: {s}")
                delar.append(f"anrop {nr} inget svar efter {tid:.1f} s")
                continue
            delar.append(f"anrop {nr} HTTP {s.status} efter {tid:.1f} s")
            if _t6_krock(s):
                krock = krock or T6_KROCK_TEXT.format(nr=nr) + f"…), försök {forsok}"
            elif s.status not in (200, 409, 429, 503):
                andra_fel.append(
                    f"försök {forsok}, anrop {nr}: HTTP {s.status}: {_kort(s.data, 300)}"
                )
        if not any(isinstance(s, Svar) and s.status == 200 for _, s in utfall) and not krock:
            andra_fel.append(f"försök {forsok}: inget anrop gav 200")
        rader.append(f"försök {forsok}: " + ", ".join(delar))
        if andra_fel or krock:
            break
    besked = "; ".join(rader)
    if andra_fel:
        raise StegFel("ANNAT fel än T6: " + "; ".join(andra_fel) + f" ({besked})")
    if krock:
        raise StegFel(f"{krock} ({besked})")
    return f"ingen krock på {EKOLOGI_KROCKFORSOK} försök ({besked})"


def steg_ekologi_i_kon(ctx: Kontext) -> str:
    """T6b: ett `POST /api/analys/ekologi` medan `/api/halsa` frågas var 0,05 s.

    Godkänt när hälsan visar minst en pågående beräkning under anropet. Ett ekologianrop som inte
    ger 200, eller färre än 3 svar från hälsan under anropet (kan inte bedömas), är ANNAT fel.
    """
    klar = threading.Event()
    prov: list[int] = []
    halsofel: list[str] = []

    def bevaka() -> None:
        while not klar.is_set():
            try:
                h = ctx.klient.json("GET", "/api/halsa", tidsgrans_s=10)
                if not klar.is_set():
                    prov.append(int((h.get("ko") or {}).get("pagaende", 0)))
            except (StegFel, ValueError, TypeError, AttributeError) as exc:
                halsofel.append(str(exc))
            klar.wait(0.05)

    vakt = threading.Thread(target=bevaka, daemon=True)
    vakt.start()
    t0 = time.monotonic()
    try:
        s = ctx.klient.anrop("POST", "/api/analys/ekologi", _ny_ekologi_kropp(), tidsgrans_s=400)
    finally:
        klar.set()
        vakt.join(timeout=15)
    tid = time.monotonic() - t0
    if s.status != 200:
        raise StegFel(f"ANNAT fel än T6b: ekologianropet gav HTTP {s.status}: {_kort(s.data, 300)}")
    if len(prov) < 3:
        raise StegFel(
            f"ANNAT fel än T6b: kön kunde inte bedömas ({len(prov)} svar från /api/halsa under "
            f"{tid:.1f} s; fel: {halsofel[:2]})"
        )
    besked = f"anropet HTTP 200 efter {tid:.1f} s, {len(prov)} hälsosvar, största pagaende {max(prov)}"
    if max(prov) < 1:
        raise StegFel(f"{T6B_TEXT} ({besked})")
    return besked


def _ny_buller_kropp(metod: str) -> dict[str, Any]:
    kropp: dict[str, Any] = {
        "omrade_id": PROJEKT,
        "metod": metod,
        "vagsegment": BULLER_VAGSEGMENT,
        "mottagarhojd_m": 2.0,
    }
    if metod == "hybrid":
        kropp["max_kritiska_punkter"] = 25
    return kropp


def _buller_steg(metod: str) -> Callable[[Kontext], str]:
    def kor(ctx: Kontext) -> str:
        t0 = time.monotonic()
        s = ctx.klient.anrop(
            "POST", "/api/analys/buller", _ny_buller_kropp(metod), tidsgrans_s=300
        )
        tid = time.monotonic() - t0
        if s.status != 200:
            raise StegFel(
                f"buller ({metod}): HTTP {s.status}: {_kort(s.data, 300)}"
            )
        try:
            data = json.loads(s.data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise StegFel(f"buller ({metod}): ogiltig JSON i svar: {exc}") from exc
        if data.get("metod") != metod:
            raise StegFel(f"buller ({metod}): fick metod={data.get('metod')!r}")
        if data.get("nord2000_konform") is not False or data.get("metodstatus") != "skiss":
            raise StegFel(
                f"buller ({metod}): bruten invariant nord2000_konform={data.get('nord2000_konform')!r}, "
                f"metodstatus={data.get('metodstatus')!r}"
            )
        sam = data.get("sammanfattning")
        if not isinstance(sam, Mapping) or sam.get("laeq_max_dba") is None:
            raise StegFel(f"buller ({metod}): saknar laeq_max_dba i sammanfattning")
        fasad = (data.get("fasad_buller") or {}).get("features") or ()
        if len(fasad) == 0:
            raise StegFel(f"buller ({metod}): fick 0 fasadpunkter")
        return (
            f"HTTP 200 på {tid:.1f} s, max {float(sam['laeq_max_dba']):.1f} dB(A), "
            f"{len(fasad)} fasadpkt, n2k={int(sam.get('antal_nord2000_omraknade') or 0)}"
        )

    return kor


# --------------------------------------------------------------------------- stegtabellen


@dataclass(frozen=True)
class Steg:
    id: str
    rubrik: str
    kor: Callable[[Kontext], str]
    skriver: bool
    """Startar beräkningar eller sparar något på servern (körs mot --bas-url bara med --tillat-korningar)."""


STEG: tuple[Steg, ...] = (
    Steg("halsa", "Servern svarar, driftens exekutor", steg_halsa, False),
    Steg("projekt", "Projekt, frågor och demokvarterets analyser", steg_projekt, False),
    Steg("lage-idag-status", "Läget idag: status (läsande)", steg_lage_idag_status, False),
    Steg("rapporter-lista", "Rapportlistan (läsande)", steg_rapporter_lista, False),
    Steg("lage-idag", "(a) Läget idag: skyfall, sol, ekologi", steg_lage_idag, True),
    Steg("forslag-rita", "(b) Rita förslag: nytt hus", steg_rita_forslag, True),
    Steg("forslag-forval", "(b) Förslag: skyfall, sol (förval), ekologi", steg_forslag_forval, True),
    Steg(
        "forslag-sol-datum",
        "(b) Förslag: sol med datum och tidsfönster",
        _sol_steg({"datum_iso": "2026-06-21", "start_timme": 8.0, "slut_timme": 18.0}),
        True,
    ),
    Steg(
        "forslag-sol-sammanhangande",
        "(b) Förslag: sammanhängande sol",
        _sol_steg({"sammanhangande": True}),
        True,
    ),
    Steg("forslag-sol-vsc", "(b) Förslag: sol med VSC", _sol_steg({"inkludera_vsc": True}), True),
    Steg(
        "forslag-sol-klockslag",
        "(b) Förslag: sol vid klockslag",
        _sol_steg({"klockslag_utc": 12.0, "datum_iso": "2026-03-20"}),
        True,
    ),
    Steg(
        "lage-idag-sol-klockslag",
        "(b) Läget idag: sol vid klockslag",
        _sol_steg({"klockslag_utc": 12.0, "datum_iso": "2026-03-20"}, lage_idag=True),
        True,
    ),
    Steg(
        "rapport-skyfall-forslag",
        "(c) Rapport skyfall (förslag), Word och PDF",
        _rapport_steg("skyfall", "forslag", "vatten"),
        True,
    ),
    Steg(
        "rapport-dagsljus-forslag",
        "(c) Rapport dagsljus (förslag), Word och PDF",
        _rapport_steg("dagsljus", "forslag", "dagsljus"),
        True,
    ),
    Steg(
        "rapport-ekologi-forslag",
        "(c) Rapport ekologi (förslag), Word och PDF",
        _rapport_steg("ekologi", "forslag", "ekologi"),
        True,
    ),
    Steg(
        "rapport-skyfall-lage-idag",
        "(c) Rapport skyfall (läget idag), Word och PDF",
        _rapport_steg("skyfall", "lage_idag", "vatten"),
        True,
    ),
    Steg(
        "ekologi-i-kon",
        "(d) POST /api/analys/ekologi syns i /api/halsa",
        steg_ekologi_i_kon,
        True,
    ),
    Steg(
        "ekologi-samtidigt",
        "(d) Två samtidiga POST /api/analys/ekologi",
        steg_ekologi_samtidigt,
        True,
    ),
    Steg(
        "buller-skiss",
        "(e) POST /api/analys/buller (skiss)",
        _buller_steg("skiss"),
        True,
    ),
    Steg(
        "buller-hybrid",
        "(e) POST /api/analys/buller (hybrid)",
        _buller_steg("hybrid"),
        True,
    ),
)


@dataclass
class Utfall:
    id: str
    rubrik: str
    utfall: str
    tid_s: float
    besked: str
    anmarkning: str | None = None
    topp_totalt_mb: float | None = None
    topp_barn_mb: float | None = None


# --------------------------------------------------------------------------- server


def _ledig_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _floden_kommando() -> list[str]:
    """`floden` ur samma Python som skriptet (så att PYTHONPATH=src och venv gäller)."""
    return [sys.executable, "-m", "floden.cli"]


@contextmanager
def lokal_server(
    port: int, logg: Path, miljo_tillagg: Mapping[str, str]
) -> Iterator[subprocess.Popen[bytes]]:
    """Startar servern som `deploy/start.sh`: demovärlden vid behov, sedan `floden webb ... asgi`."""
    env = {**os.environ, **miljo_tillagg}
    with logg.open("ab") as ut:
        if env.get("FLODEN_DEMO", "1") == "1" and not (REPO / "data/demo/varld/demo.json").is_file():
            print("Bygger demovärlden (som deploy/start.sh vid första starten) …", flush=True)
            t0 = time.monotonic()
            r = subprocess.run(
                [*_floden_kommando(), "demo"], cwd=REPO, env=env, stdout=ut, stderr=ut
            )
            print(f"  floden demo: returkod {r.returncode}, {time.monotonic() - t0:.1f} s", flush=True)
        proc = subprocess.Popen(
            [
                *_floden_kommando(),
                "webb",
                "--ingen-bygg",
                "--server",
                env.get("FLODEN_SERVER", "asgi"),
                "--host",
                "0.0.0.0",
                "--port",
                str(port),
                "--konfig",
                "config.toml",
            ],
            cwd=REPO,
            env=env,
            stdout=ut,
            stderr=ut,
            start_new_session=True,
        )
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        # Barnprocesser i egen session (T4) städas om de lever kvar.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)


def vanta_pa_server(klient: Klient, proc: subprocess.Popen[bytes] | None, grans_s: float) -> float:
    t0 = time.monotonic()
    while time.monotonic() - t0 < grans_s:
        if proc is not None and proc.poll() is not None:
            raise StegFel(f"servern avslutades med returkod {proc.returncode} innan den svarade")
        try:
            if klient.anrop("GET", "/api/halsa", tidsgrans_s=5).status == 200:
                return time.monotonic() - t0
        except StegFel:
            pass
        time.sleep(0.5)
    raise StegFel(f"servern svarade inte på /api/halsa inom {grans_s:.0f} s")


# --------------------------------------------------------------------------- huvudprogram


def _gh_anteckning(niva: str, text: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{niva} title=Röktest::{text}", flush=True)


def kor_steg(ctx: Kontext, valda: Sequence[Steg], matare: Minnesmatare | None) -> list[Utfall]:
    resultat: list[Utfall] = []
    for st in valda:
        print(f"\n--- {st.id}: {st.rubrik}", flush=True)
        if matare is not None:
            matare.nollstall()
        t0 = time.monotonic()
        try:
            besked = st.kor(ctx)
            ok = True
        except StegFel as exc:
            besked, ok = str(exc), False
        except Exception as exc:  # noqa: BLE001 - ett fel i skriptet ska inte stoppa övriga steg
            besked, ok = f"{type(exc).__name__}: {exc}", False
        tid = time.monotonic() - t0
        if matare is not None:
            matare.sampla()
        utfall, anm = klassa(st.id, ok, besked)
        topp = matare.topp() if matare is not None else (None, None)
        u = Utfall(st.id, st.rubrik, utfall, tid, besked, anm, topp[0], topp[1])
        resultat.append(u)
        minne = (
            f", toppminne {u.topp_totalt_mb:.0f} MB (största barn {u.topp_barn_mb:.0f} MB)"
            if u.topp_totalt_mb is not None and u.topp_barn_mb is not None
            else ""
        )
        print(f"    {utfall} på {tid:.1f} s{minne}", flush=True)
        print(f"    {besked}", flush=True)
        if anm:
            print(f"    {anm}", flush=True)
        if utfall == UNDERKANT:
            _gh_anteckning("error", f"{st.id}: {besked[:500]}")
        elif utfall == OVANTAT_GODKANT and anm:
            _gh_anteckning("warning", anm)
    return resultat


def sammanfattning(resultat: Sequence[Utfall], hoppade: Sequence[Steg], total_s: float) -> str:
    rader = ["", "=" * 100, "RÖKTEST – SAMMANFATTNING", "=" * 100]
    rader.append(f"{'Steg':<28} {'Utfall':<38} {'Tid':>8} {'Toppminne':>12}")
    for u in resultat:
        minne = f"{u.topp_totalt_mb:.0f} MB" if u.topp_totalt_mb is not None else "–"
        utf = u.utfall
        if u.utfall == FORVANTAT:
            utf += f" ({FORVANTADE_FEL[u.id].fynd})"
        rader.append(f"{u.id:<28} {utf:<38} {u.tid_s:>7.1f}s {minne:>12}")
    for st in hoppade:
        rader.append(f"{st.id:<28} {HOPPAT + ' (skrivande, --tillat-korningar saknas)':<38}")
    rader.append("-" * 100)
    n = {k: sum(1 for u in resultat if u.utfall == k) for k in (GODKANT, UNDERKANT, FORVANTAT, OVANTAT_GODKANT)}
    rader.append(
        f"Godkända {n[GODKANT]}, underkända {n[UNDERKANT]}, förväntade fel {n[FORVANTAT]}, "
        f"förväntade fel som gick igenom {n[OVANTAT_GODKANT]}, hoppade {len(hoppade)}. "
        f"Total tid {total_s:.1f} s."
    )
    forv = [u for u in resultat if u.utfall == FORVANTAT]
    if forv:
        rader.append("Förväntade fel (kända fynd, gör inte körningen röd):")
        rader.extend(f"  {u.id}: {FORVANTADE_FEL[u.id].fynd} – {FORVANTADE_FEL[u.id].beskrivning}" for u in forv)
    for u in resultat:
        if u.utfall == OVANTAT_GODKANT and u.anmarkning:
            rader.append(u.anmarkning)
    for u in resultat:
        if u.utfall == UNDERKANT:
            rader.append(f"UNDERKÄNT {u.id}: {u.besked}" + (f" [{u.anmarkning}]" if u.anmarkning else ""))
    return "\n".join(rader)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    ap.add_argument("--bas-url", help="Kör mot en server som redan är igång (startar ingen egen).")
    ap.add_argument(
        "--tillat-korningar",
        action="store_true",
        help="Med --bas-url: kör även steg som startar beräkningar eller sparar förslag/rapporter.",
    )
    ap.add_argument(
        "--huvud",
        action="append",
        default=[],
        metavar="'Namn: värde'",
        help="Extra HTTP-huvud (t.ex. Cookie för en server med inloggning). Kan upprepas.",
    )
    ap.add_argument("--steg", action="append", default=[], help="Kör bara dessa steg-id (kan upprepas).")
    ap.add_argument("--port", type=int, default=0, help="Port för den egna servern (förval: ledig port).")
    ap.add_argument(
        "--korning-tidsgrans-s",
        type=float,
        default=900.0,
        help="Längsta väntan på en körning eller ett rapportjobb (förval 900 s).",
    )
    ap.add_argument("--start-tidsgrans-s", type=float, default=600.0)
    ap.add_argument("--logg", type=Path, help="Serverns logg (förval: en temporär fil).")
    ap.add_argument("--json", type=Path, help="Skriv utfallet som JSON hit.")
    a = ap.parse_args(argv)

    huvud: dict[str, str] = {}
    for h in a.huvud:
        namn, _, varde = h.partition(":")
        if not varde:
            ap.error(f"--huvud ska ha formen 'Namn: värde', fick {h!r}")
        huvud[namn.strip()] = varde.strip()

    lokal = a.bas_url is None
    valda = [s for s in STEG if not a.steg or s.id in a.steg]
    okanda = sorted(set(a.steg) - {s.id for s in STEG})
    if okanda:
        ap.error(f"okända steg: {okanda}; finns: {[s.id for s in STEG]}")
    hoppade = [s for s in valda if s.skriver and not lokal and not a.tillat_korningar]
    valda = [s for s in valda if s not in hoppade]

    print("Röktest av Floden (tools/roktest.py)")
    print("Förväntade fel (kända fynd):")
    for sid, f in FORVANTADE_FEL.items():
        print(f"  {sid}: {f.fynd} – {f.beskrivning}")

    t_start = time.monotonic()
    korid = time.strftime("%Y%m%d-%H%M%S")
    matare: Minnesmatare | None = None
    resultat: list[Utfall] = []
    server_info: dict[str, Any] = {}

    if lokal:
        miljo = driftens_miljo()
        avvikelser = {k: miljo.get(k) for k, v in DRIFTENS_KARNVARDEN.items() if miljo.get(k) != v}
        if avvikelser:
            print(f"OBS: compose-filens värden skiljer sig från röktestets antaganden: {avvikelser}")
        miljo.update(TILLAGG_LOKALT)
        port = a.port or _ledig_port()
        logg = a.logg or Path(tempfile.mkdtemp(prefix="floden-roktest-")) / "server.log"
        print(f"Miljö ur {COMPOSE_FIL.name} (tjänsten floden) + {dict(TILLAGG_LOKALT)}:")
        for k in sorted(miljo):
            print(f"  {k}={miljo[k]}")
        print(f"Serverns logg: {logg}")
        klient = Klient(f"http://127.0.0.1:{port}", huvud)
        with lokal_server(port, logg, miljo) as proc:
            matare = Minnesmatare(proc.pid)
            try:
                start_s = vanta_pa_server(klient, proc, a.start_tidsgrans_s)
            except StegFel as exc:
                print(f"Servern startade inte: {exc}")
                print(_svans(logg))
                matare.stoppa()
                return 2
            vila = matare.topp()[0]
            print(f"Servern svarar efter {start_s:.1f} s (port {port}, RSS i vila {vila:.0f} MB).")
            server_info = {"start_s": round(start_s, 1), "port": port, "logg": str(logg)}
            ctx = Kontext(klient, True, a.korning_tidsgrans_s, korid)
            resultat = kor_steg(ctx, valda, matare)
            server_info["topp_totalt_mb"] = round(matare.topp_hela(), 1)
            matare.stoppa()
            if any(u.utfall == UNDERKANT for u in resultat):
                print("\nSlutet av serverns logg:")
                print(_svans(logg))
    else:
        klient = Klient(str(a.bas_url), huvud)
        ctx = Kontext(klient, False, a.korning_tidsgrans_s, korid)
        resultat = kor_steg(ctx, valda, None)

    total = time.monotonic() - t_start
    print(sammanfattning(resultat, hoppade, total))
    if server_info.get("topp_totalt_mb") is not None:
        print(
            f"Toppminne för servern med barnprocesser under hela röktestet: "
            f"{server_info['topp_totalt_mb']:.0f} MB (driftens behållare: FLODEN_MEM_LIMIT, förval 3g)."
        )
    if a.json is not None:
        a.json.write_text(
            json.dumps(
                {
                    "server": server_info,
                    "total_s": round(total, 1),
                    "steg": [u.__dict__ for u in resultat],
                    "hoppade": [s.id for s in hoppade],
                    "forvantade_fel": {k: v.__dict__ for k, v in FORVANTADE_FEL.items()},
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
    return 1 if any(u.utfall == UNDERKANT for u in resultat) else 0


def _svans(logg: Path, rader: int = 60) -> str:
    try:
        return "\n".join(logg.read_text(encoding="utf-8", errors="replace").splitlines()[-rader:])
    except OSError:
        return "(ingen logg)"


if __name__ == "__main__":
    sys.exit(main())
