"""Mäter tid och toppminne per ämne på mätfallet i verklig storlek (paket 0.2).

Kör från repots rot, efter `generera.py`:

    PYTHONPATH=src python bench/verklig_storlek/matning.py [--amnen skyfall sol vsc ekologi]

Varje ämne körs som en egen körning av "läget idag" (bara scenariot `bas`), med en tom cache, på
samma väg som servern: `webb.subproc_kor.kor_fraga_i_barnprocess` med serverns gränser per jobb
(`FLODEN_JOBB_MAX_RAM_MB` och `FLODEN_JOBB_MAX_TID_S`, förvalen läses ur `docker-compose.prod.yml`).
Före körningen görs serverns förhandsgranskning (`karna.korplan.planera` + `forhandsgranska` med
samma gränser, som `webb.fragor.FragaTjanst.forhandsgranska_fraga`), bara för att läsa skattningen.
Körningen görs ALLTID, även när förhandsgranskningen nekar: skattat och uppmätt ska stå sida vid
sida. Ett jobb som nekas, slår i minnestaket, faller eller når tidsgränsen redovisas som det.

Toppminnet mäts på tre sätt (MB = 2^20 byte):
- `topp_rss_mb_vakt`: serverns egen RSS-vakt (VmRSS för barnprocessen och dess ättlingar,
  var 0,15 s), bara när körningen lyckas (vakten lämnar inget tal vid fel).
- `topp_rss_mb_sampling`: samma mått, samplat härifrån var 0,1 s, också vid fel.
- `maxrss_mb_karna`: kärnans `ru_maxrss` för avslutade barnprocesser (största enskilda process,
  exakt topp). Varje ämne körs därför i en egen mellanprocess.

Maskinen kan vara delad. Därför sparas också barnprocessens CPU-tid (`cpu_s_barn`, user + sys),
som påverkas mindre av andra processer än väggklockan, och belastningen före och efter.

Resultatet skrivs till `bench/verklig_storlek/matning.json` (med maskinuppgifter).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HAR = Path(__file__).resolve().parent
REPO = HAR.parents[1]
COMPOSE = REPO / "docker-compose.prod.yml"
STANDARD_AMNEN = ("skyfall", "sol", "vsc", "ekologi")


def serverns_granser(compose: Path = COMPOSE) -> dict[str, float]:
    """Förvalen för jobbgränserna ur compose-filen (`${VAR:-värde}`)."""
    text = compose.read_text(encoding="utf-8")
    ut: dict[str, float] = {}
    for var in ("FLODEN_JOBB_MAX_RAM_MB", "FLODEN_JOBB_MAX_TID_S"):
        m = re.search(rf"{var}:\s*\$\{{{var}:-([0-9.]*)\}}", text)
        if m is None:
            raise SystemExit(f"Hittar inte {var} i {compose}")
        # Tomt förval (FLODEN_JOBB_MAX_RAM_MB sedan åtgärdsplan 2.2): gränsen härleds ur
        # containerns minnesbudget; utan container gäller serverns standard 2 200 MB.
        ut[var] = float(m.group(1)) if m.group(1) else 2200.0
    m = re.search(r"mem_limit:\s*\$\{FLODEN_MEM_LIMIT:-([0-9]+[gm])\}", text)
    if m is not None:
        ut["mem_limit"] = m.group(1)  # type: ignore[assignment]
    return ut


def maskin() -> dict[str, Any]:
    import numpy

    mem_kb = None
    with open("/proc/meminfo", encoding="utf-8") as fh:
        for rad in fh:
            if rad.startswith("MemTotal:"):
                mem_kb = int(rad.split()[1])
    cpu = None
    with open("/proc/cpuinfo", encoding="utf-8") as fh:
        for rad in fh:
            if rad.startswith("model name"):
                cpu = rad.split(":", 1)[1].strip()
                break

    def git(*a: str) -> str:
        return subprocess.run(
            ["git", *a], cwd=REPO, capture_output=True, text=True, check=False
        ).stdout.strip()

    andrade = [r for r in git("status", "--porcelain").splitlines() if r]
    from sankgraf.rust_brygga import hitta_sankgraf_karna

    try:
        hittad = hitta_sankgraf_karna().resolve()
        sankgraf = (
            hittad.relative_to(REPO.resolve()).as_posix()
            if hittad.is_relative_to(REPO.resolve())
            else str(hittad)
        )
    except Exception as exc:  # noqa: BLE001 - redovisas, inte fel
        sankgraf = f"saknas ({exc})"
    return {
        "karnor": os.cpu_count(),
        "ram_mb": None if mem_kb is None else round(mem_kb / 1024),
        "swap": "ingen" if _swap_kb() == 0 else f"{_swap_kb() // 1024} MB",
        "cpu": cpu,
        "os": platform.platform(),
        "python": platform.python_version(),
        "numpy": numpy.__version__,
        "commit": git("rev-parse", "HEAD"),
        "andrade_filer_utanfor_bench": [
            r for r in andrade if " bench/" not in r and ".gitignore" not in r
        ],
        "sankgraf_karna": sankgraf,
        "delad_maskin": (
            "Ja: maskinen delas med två andra agenter. Ämnena kördes ett i taget, men andra "
            "processer kan ha tagit CPU under mätningen (se belastning per ämne)."
        ),
    }


def _swap_kb() -> int:
    with open("/proc/meminfo", encoding="utf-8") as fh:
        for rad in fh:
            if rad.startswith("SwapTotal:"):
                return int(rad.split()[1])
    return 0


# --- Ett ämne (körs i en egen mellanprocess) ----------------------------------------------------


def _skattning(fraga_fil: Path, cache_dir: Path, ram_mb: float, tid_s: float) -> dict[str, Any]:
    from karna.korplan import forhandsgranska, planera
    from karna.resultatcache import ResultatCache
    from karna.utredning import las_fraga

    t0 = time.perf_counter()
    plan = planera(las_fraga(fraga_fil), ResultatCache(cache_dir))
    fg = forhandsgranska(plan, ram_grans_mb=ram_mb, tid_grans_s=tid_s)
    d = fg.till_dict()
    return {
        "godkand": d["godkand"],
        "hinder": d["hinder"],
        "atgarder": d["atgarder"],
        "varningar": d["varningar"],
        "uppskattad_ram_mb": d["max_uppskattad_ram_mb"],
        "uppskattad_tid_s": d["total_uppskattad_tid_s"],
        "jobb": [
            {
                k: j[k]
                for k in (
                    "jobb",
                    "losare",
                    "uppskattat_celler",
                    "uppskattad_ram_mb",
                    "uppskattad_tid_s",
                    "ekologi_flackar",
                )
            }
            for j in d["jobb"]
        ],
        "tid_for_skattning_s": round(time.perf_counter() - t0, 2),
    }


def kor_ett_amne(amne: str, data: Path, ram_mb: float, tid_s: float) -> dict[str, Any]:
    from webb.subproc_kor import (
        SubprocFel,
        SubprocHanterare,
        SubprocMinneFel,
        SubprocTimeoutFel,
        kor_fraga_i_barnprocess,
        las_framsteg,
        process_rss_mb,
    )

    fraga = data / "fragor" / f"{amne}.toml"
    if not fraga.is_file():
        raise SystemExit(f"Frågan saknas: {fraga}. Kör generera.py först.")
    arbets = Path(tempfile.mkdtemp(prefix=f"bench-vs-{amne}-"))
    cache = arbets / "cache"
    utmapp = arbets / "ut"
    status = arbets / "framsteg.json"
    post: dict[str, Any] = {"amne": amne, "fraga": str(fraga.relative_to(data))}
    try:
        try:
            post["skattning"] = _skattning(fraga, cache, ram_mb, tid_s)
        except Exception as exc:  # noqa: BLE001 - redovisas
            post["skattning"] = {"fel": f"{type(exc).__name__}: {exc}"}

        hanterare = SubprocHanterare()
        topp = [0.0]
        stopp = threading.Event()

        def sampla() -> None:
            while not stopp.is_set():
                for pid in hanterare.aktiva_pids():
                    r = process_rss_mb(pid, inkl_barn=True)
                    if r is not None and r > topp[0]:
                        topp[0] = r
                stopp.wait(0.1)

        trad = threading.Thread(target=sampla, daemon=True)
        belastning_fore = os.getloadavg()
        trad.start()
        t0 = time.monotonic()
        utfall = "ok"
        fel: str | None = None
        vakt: float | None = None
        try:
            res = kor_fraga_i_barnprocess(
                fraga_fil=fraga,
                cachemapp=cache,
                utmapp=utmapp,
                status_fil=status,
                max_ram_mb=ram_mb,
                max_tid_s=tid_s,
                hanterare=hanterare,
            )
            vakt = res.topp_rss_mb
        except SubprocMinneFel as exc:
            utfall, fel = "minnestak", str(exc)
        except SubprocTimeoutFel as exc:
            utfall, fel = "tidsgrans", str(exc)
        except SubprocFel as exc:
            utfall, fel = "fel", f"{exc.ursprunglig_typ or type(exc).__name__}: {exc}"
        kortid = time.monotonic() - t0
        stopp.set()
        trad.join()
        framsteg = las_framsteg(status) or {}
        barn = resource.getrusage(resource.RUSAGE_CHILDREN)
        post["matt"] = {
            "utfall": utfall,
            "fel": fel,
            "kortid_s": round(kortid, 1),
            "topp_rss_mb_vakt": None if vakt is None else round(vakt, 1),
            "topp_rss_mb_sampling": round(topp[0], 1) if topp[0] > 0 else None,
            "maxrss_mb_karna": round(barn.ru_maxrss / 1024.0, 1),
            "cpu_s_barn": round(barn.ru_utime + barn.ru_stime, 1),
            "jobb_klara": framsteg.get("klara"),
            "jobb_totalt": framsteg.get("totalt"),
            "belastning_fore": [round(x, 2) for x in belastning_fore],
            "belastning_efter": [round(x, 2) for x in os.getloadavg()],
        }
        samman = utmapp / "sammanstallning.json"
        if samman.is_file():
            s = json.loads(samman.read_text(encoding="utf-8"))
            post["matt"]["jobb"] = [
                {
                    "analys": j.get("analys"),
                    "scenario": j.get("scenario"),
                    "ruta": j.get("ruta"),
                    "kortid_s": None if j.get("kortid_s") is None else round(j["kortid_s"], 1),
                    "antal_varningar": len(j.get("varningar") or []),
                }
                for j in s.get("jobb", [])
                if isinstance(j, dict)
            ]
    finally:
        shutil.rmtree(arbets, ignore_errors=True)
    return post


# --- Huvudprogram -------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--data", type=Path, default=HAR / "data")
    p.add_argument("--amnen", nargs="+", default=list(STANDARD_AMNEN))
    p.add_argument("--ut", type=Path, default=HAR / "matning.json")
    p.add_argument(
        "--tidsgrans-s",
        type=float,
        help="Annan tidsgräns än serverns (för kalibrering); posten får suffixet '@<s>s'.",
    )
    p.add_argument("--ett-amne", help=argparse.SUPPRESS)
    p.add_argument("--post-ut", type=Path, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    granser = serverns_granser()
    ram_mb, tid_s = granser["FLODEN_JOBB_MAX_RAM_MB"], granser["FLODEN_JOBB_MAX_TID_S"]
    suffix = ""
    if a.tidsgrans_s is not None:
        tid_s, suffix = a.tidsgrans_s, f"@{a.tidsgrans_s:g}s"

    if a.ett_amne:
        try:
            post = kor_ett_amne(a.ett_amne, a.data.resolve(), ram_mb, tid_s)
            post["granser"] = {"jobb_max_ram_mb": ram_mb, "jobb_max_tid_s": tid_s}
        except Exception:  # noqa: BLE001 - mätskriptets eget fel redovisas
            post = {"amne": a.ett_amne, "skriptfel": traceback.format_exc()}
        a.post_ut.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    varld = json.loads((a.data / "varld.json").read_text(encoding="utf-8"))
    tidigare: dict[str, Any] = {}
    if a.ut.is_file():
        gammal = json.loads(a.ut.read_text(encoding="utf-8"))
        tidigare = {post["amne"]: post for post in gammal.get("amnen", [])}
    poster: dict[str, Any] = dict(tidigare)
    for amne in a.amnen:
        print(f"[{datetime.now(UTC):%H:%M:%S}] {amne} ...", flush=True)
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
            post_fil = Path(fh.name)
        subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--data", str(a.data),
             "--ett-amne", amne, "--post-ut", str(post_fil),
             *([] if a.tidsgrans_s is None else ["--tidsgrans-s", str(a.tidsgrans_s)])],
            check=True,
        )  # fmt: skip
        post = json.loads(post_fil.read_text(encoding="utf-8"))
        post_fil.unlink(missing_ok=True)
        post["matdatum"] = datetime.now(UTC).isoformat(timespec="seconds")
        post["amne"] = amne + suffix
        poster[amne + suffix] = post
        kort = {k: post.get(k) for k in ("skattning", "matt", "skriptfel")}
        print(json.dumps(kort, ensure_ascii=False)[:1500])
    ordning = [*STANDARD_AMNEN, *sorted(k for k in poster if k not in STANDARD_AMNEN)]
    ut = {
        "paket": "0.2 (åtgärdsplanen 2026-12-03)",
        "beskrivning": (
            "Påhittat område i verklig storlek (bench/verklig_storlek/generera.py), läget idag, "
            "ett ämne per körning, tom cache, serverns barnprocessväg och gränser."
        ),
        "datum": datetime.now(UTC).isoformat(timespec="seconds"),
        "maskin": maskin(),
        "granser": {
            "jobb_max_ram_mb": ram_mb,
            "jobb_max_tid_s": granser["FLODEN_JOBB_MAX_TID_S"],
            "anmarkning_tid": (
                "Driftens gräns. Poster med suffixet '@<s>s' kördes med annan tidsgräns, "
                "se postens egna 'granser'."
            ),
            "container_mem_limit": granser.get("mem_limit"),
            "kalla": "docker-compose.prod.yml (förval)",
            "anmarkning": (
                "Containerns mem_limit tillämpas inte här; bara RSS-vakten och tidsgränsen."
            ),
        },
        "omrade": varld,
        "amnen": [poster[k] for k in ordning if k in poster],
    }
    a.ut.write_text(json.dumps(ut, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Skrev {a.ut}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
