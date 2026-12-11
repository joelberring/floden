"""Mäter vad tillrinning uppströms kostar och ger för skyfallet (paket P1, fynd G2).

Kör från repots rot, efter `generera.py`:

    PYTHONPATH=src python bench/tillrinning/matning.py [--fall statisk_0 statisk_upp500 ...]
    PYTHONPATH=src python bench/tillrinning/matning.py --bara-jamfor   # bara jämförelsen

Varje fall (lösare x buffert, se `generera.py`) körs kallt i en egen mellanprocess, med tom cache,
på serverns väg `webb.subproc_kor.kor_fraga_i_barnprocess` och med serverns gränser ur
`docker-compose.prod.yml`: 2 200 MB (`FLODEN_JOBB_MAX_RAM_MB`), 300 s (`FLODEN_JOBB_MAX_TID_S`)
och sänkgrafens celltak (`FLODEN_MAX_SANKGRAF_CELLER`, tomt i compose-filen, alltså kärnans förval
4 500 000 celler). Slår någon gräns till körs fallet om "utan gräns": 3 600 s, celltaket
200 000 000 och RSS-taket 5 000 MB (inte obegränsat: mätmaskinen har 8 GB och delas med andra).

Mätskriptet ändrar inga lösare. Det skriver bara frågor med större `fokus` (beräkningsruta), som
ett projekt med större skyfallsområde skulle få.

Toppminne och tid mäts som i `bench/verklig_storlek/matning.py` (samma funktioner): kärnans
`ru_maxrss` (MB = 2^20 byte), egen RSS-sampling var 0,1 s, serverns RSS-vakt, väggklocka och
barnprocessens CPU-tid. Om väggtiden är mer än 1,4 gånger CPU-tiden (maskinen var upptagen av
andra) upprepas fallet en gång och båda mätningarna sparas.

Resultatet (maxdjup) sparas per fall i `data/resultat/` (inte i git) och jämförs i projektområdet
mot fallet `0` med samma lösare. Allt skrivs till `bench/tillrinning/matning.json`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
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

import numpy as np
from numpy.typing import NDArray

HAR = Path(__file__).resolve().parent
REPO = HAR.parents[1]


def _ladda(namn: str, fil: Path) -> Any:
    spec = importlib.util.spec_from_file_location(namn, fil)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


VS = _ladda("vs_matning", HAR.parent / "verklig_storlek" / "matning.py")

UTAN_GRANS = {"tid_s": 3600.0, "ram_mb": 5000.0, "celltak": 200_000_000}
STORD_KVOT = 1.4
ORDNING = ("0", "runt100", "upp100", "upp500", "runt500", "upp1500", "runt1500")
LOSARE = ("statisk", "dynamik")


def alla_fall() -> list[str]:
    return [f"{lo}_{v}" for lo in LOSARE for v in ORDNING]


# --- Ett fall (i en egen mellanprocess) ---------------------------------------------------------


def kor_ett_fall(
    fall: str, data: Path, ram_mb: float, tid_s: float, celltak: int | None
) -> dict[str, Any]:
    from webb.subproc_kor import (
        SubprocFel,
        SubprocHanterare,
        SubprocMinneFel,
        SubprocTimeoutFel,
        kor_fraga_i_barnprocess,
        process_rss_mb,
    )

    fraga = data / "fragor" / f"{fall}.toml"
    if not fraga.is_file():
        raise SystemExit(f"Frågan saknas: {fraga}. Kör generera.py först.")
    env = {"FLODEN_MAX_SANKGRAF_CELLER": "" if celltak is None else str(celltak)}
    os.environ.update(env)
    arbets = Path(tempfile.mkdtemp(prefix=f"bench-tr-{fall}-"))
    cache, utmapp, status = arbets / "cache", arbets / "ut", arbets / "framsteg.json"
    post: dict[str, Any] = {"fall": fall}
    try:
        try:
            post["skattning"] = VS._skattning(fraga, cache, ram_mb, tid_s)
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
        ledigt_fore = _ledigt_mb()
        trad.start()
        t0 = time.monotonic()
        utfall, fel, vakt = "ok", None, None
        try:
            res = kor_fraga_i_barnprocess(
                fraga_fil=fraga, cachemapp=cache, utmapp=utmapp, status_fil=status,
                max_ram_mb=ram_mb, max_tid_s=tid_s, hanterare=hanterare, extra_env=env,
            )  # fmt: skip
            vakt = res.topp_rss_mb
        except SubprocMinneFel as exc:
            utfall, fel = "minnestak", str(exc)
        except SubprocTimeoutFel as exc:
            utfall, fel = "tidsgrans", str(exc)
        except SubprocFel as exc:
            utfall, fel = "fel", f"{exc.ursprunglig_typ or type(exc).__name__}: {exc}"
            if "överstiger" in str(exc) and "celler" in str(exc):
                utfall = "celltak"
        kortid = time.monotonic() - t0
        stopp.set()
        trad.join()
        barn = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = barn.ru_utime + barn.ru_stime
        post["matt"] = {
            "utfall": utfall,
            "fel": None if fel is None else fel[:600],
            "kortid_s": round(kortid, 1),
            "cpu_s_barn": round(cpu, 1),
            "vagg_per_cpu": round(kortid / cpu, 2) if cpu > 0 else None,
            "topp_rss_mb_vakt": None if vakt is None else round(vakt, 1),
            "topp_rss_mb_sampling": round(topp[0], 1) if topp[0] > 0 else None,
            "maxrss_mb_karna": round(barn.ru_maxrss / 1024.0, 1),
            "belastning_fore": [round(x, 2) for x in belastning_fore],
            "belastning_efter": [round(x, 2) for x in os.getloadavg()],
            "ledigt_minne_fore_mb": ledigt_fore,
        }
        djup = sorted(utmapp.rglob("max_djup.tif"))
        if utfall == "ok" and djup:
            mal = data / "resultat" / f"{fall}.tif"
            mal.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(djup[0], mal)
            post["matt"]["max_djup_fil"] = str(mal.relative_to(data))
            samman = utmapp / "sammanstallning.json"
            if samman.is_file():
                s = json.loads(samman.read_text(encoding="utf-8"))
                jobb = [j for j in s.get("jobb", []) if isinstance(j, dict)]
                if jobb:
                    mv = jobb[0].get("matvarden") or {}
                    post["matt"]["matvarden"] = {
                        k: mv.get(k)
                        for k in ("max_djup_m", "lagrat_m3", "ut_m3", "volymfel_rel", "regn_mm")
                        if k in mv
                    }
    finally:
        shutil.rmtree(arbets, ignore_errors=True)
    return post


def _ledigt_mb() -> int | None:
    with open("/proc/meminfo", encoding="utf-8") as fh:
        for rad in fh:
            if rad.startswith("MemAvailable:"):
                return int(rad.split()[1]) // 1024
    return None


def _kor_i_mellanprocess(fall: str, data: Path, lage: str) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
        post_fil = Path(fh.name)
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--data", str(data),
         "--ett-fall", fall, "--lage", lage, "--post-ut", str(post_fil)],
        check=True,
    )  # fmt: skip
    post: dict[str, Any] = json.loads(post_fil.read_text(encoding="utf-8"))
    post_fil.unlink(missing_ok=True)
    post["lage"] = lage
    post["matdatum"] = datetime.now(UTC).isoformat(timespec="seconds")
    return post


def mat_fall(fall: str, data: Path) -> dict[str, Any]:
    """Server-läget; om en gräns slår till också utan gräns. Upprepar störda mätningar en gång."""
    ut: dict[str, Any] = {"fall": fall, "matningar": []}
    for lage in ("server", "utan_grans"):
        for forsok in (1, 2):
            print(f"[{datetime.now(UTC):%H:%M:%S}] {fall} {lage} försök {forsok} ...", flush=True)
            post = _kor_i_mellanprocess(fall, data, lage)
            post["forsok"] = forsok
            ut["matningar"].append(post)
            m = post.get("matt") or {}
            print(json.dumps({k: m.get(k) for k in (
                "utfall", "kortid_s", "cpu_s_barn", "maxrss_mb_karna", "belastning_fore", "fel"
            )}, ensure_ascii=False)[:700], flush=True)  # fmt: skip
            kvot = m.get("vagg_per_cpu")
            if m.get("utfall") == "ok" and kvot is not None and kvot > STORD_KVOT and forsok == 1:
                continue  # störd: upprepa en gång
            break
        if (ut["matningar"][-1].get("matt") or {}).get("utfall") == "ok":
            break
    return ut


# --- Jämförelse ---------------------------------------------------------------------------------


def _las_omradet(fil: Path, e0: float, n0: float, sida: float) -> NDArray[np.float64]:
    from testsvit.k1_io import las_geotiff

    z, geo = las_geotiff(fil)
    px = float(geo.pixelstorlek_x)
    c0 = int(round((e0 - float(geo.x_min)) / px))
    r0 = int(round((float(geo.y_max) - (n0 + sida)) / px))
    n = int(round(sida / px))
    a = np.asarray(z, dtype=np.float64)[r0 : r0 + n, c0 : c0 + n]
    if a.shape != (n, n) or c0 < 0 or r0 < 0:
        raise ValueError(f"{fil}: täcker inte projektområdet (form {a.shape}).")
    return np.where(np.isfinite(a), a, 0.0)


def _matt_i_omradet(d: NDArray[np.float64], varld: dict[str, Any]) -> dict[str, Any]:
    n = d.shape[0]
    k = 100  # "kärnan": området minus 100 m (ungefär avgränsningen i ett projekt med kontext_m 100)
    norr, vast = d[:200, :], d[:, :200]
    return {
        "max_djup_m": round(float(d.max()), 3),
        "volym_m3": round(float(d.sum()), 1),
        "vat_yta_over_0_1m_m2": int((d > 0.1).sum()),
        "vat_yta_over_0_3m_m2": int((d > 0.3).sum()),
        "volym_karnan_m3": round(float(d[k : n - k, k : n - k].sum()), 1),
        "max_djup_karnan_m": round(float(d[k : n - k, k : n - k].max()), 3),
        "volym_norra_200m_m3": round(float(norr.sum()), 1),
        "volym_vastra_200m_m3": round(float(vast.sum()), 1),
    }


def _sankpunkter(d: NDArray[np.float64]) -> list[tuple[str, int, int]]:
    """Kontrollpunkter: de påhittade sänkornas mitt i området (`verklig_storlek`)."""
    sys.path.insert(0, str(HAR.parent / "verklig_storlek"))
    import generera as vsg  # type: ignore[import-not-found]

    v = vsg.skapa_varld(vsg.FRO)
    n = d.shape[0]
    ut = []
    for i, (sx, sy, _djup, _r) in enumerate(v.sankor):
        r, c = int(n - 1 - int(sy)), int(sx)
        ut.append((f"sanka_{i:02d}", r, c))
    return ut


def jamfor(data: Path) -> dict[str, Any]:
    varld = json.loads((data / "varld.json").read_text(encoding="utf-8"))
    e0, n0, sida = varld["e0_m"], varld["n0_m"], varld["omrade_m"][0]
    ut: dict[str, Any] = {}
    for lo in LOSARE:
        ref_fil = data / "resultat" / f"{lo}_0.tif"
        if not ref_fil.is_file():
            continue
        ref = _las_omradet(ref_fil, e0, n0, sida)
        punkter = _sankpunkter(ref)
        r_m = _matt_i_omradet(ref, varld)
        per: dict[str, Any] = {"0": {"matt": r_m}}

        def topp(a: NDArray[np.float64], r: int, c: int) -> float:
            return float(a[max(0, r - 15) : r + 16, max(0, c - 15) : c + 16].max())

        for var in ORDNING[1:]:
            fil = data / "resultat" / f"{lo}_{var}.tif"
            if not fil.is_file():
                continue
            d = _las_omradet(fil, e0, n0, sida)
            m = _matt_i_omradet(d, varld)
            diff = d - ref
            pdiff = sorted(
                (
                    {
                        "punkt": namn,
                        "e_m": round(e0 + c + 0.5, 1),
                        "n_m": round(n0 + sida - r - 0.5, 1),
                        "avstand_norra_kanten_m": r,
                        "avstand_vastra_kanten_m": c,
                        "maxdjup_0_m": round(topp(ref, r, c), 3),
                        "maxdjup_m": round(topp(d, r, c), 3),
                        "skillnad_m": round(topp(d, r, c) - topp(ref, r, c), 3),
                    }
                    for namn, r, c in punkter
                ),
                key=lambda p: -abs(float(p["skillnad_m"])),
            )
            per[var] = {
                "matt": m,
                "skillnad_mot_0": {k: round(m[k] - r_m[k], 3) for k in m}
                | {
                    "volym_procent": round(100.0 * (m["volym_m3"] / r_m["volym_m3"] - 1.0), 1),
                    "volym_karnan_procent": round(
                        100.0 * (m["volym_karnan_m3"] / r_m["volym_karnan_m3"] - 1.0), 1
                    ),
                    "celler_djupare_1cm": int((diff > 0.01).sum()),
                    "celler_djupare_10cm": int((diff > 0.10).sum()),
                    "celler_grundare_1cm": int((diff < -0.01).sum()),
                    "storsta_okning_m": round(float(diff.max()), 3),
                    "storsta_minskning_m": round(float(diff.min()), 3),
                },
                "kontrollpunkter_storst_andring": pdiff[:6],
                "kontrollpunkter_andrade_over_1cm": sum(
                    1 for p in pdiff if abs(float(p["skillnad_m"])) > 0.01
                ),
            }
        ut[lo] = per
    return ut


# --- Huvudprogram -------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--data", type=Path, default=HAR / "data")
    p.add_argument("--fall", nargs="+", default=alla_fall())
    p.add_argument("--ut", type=Path, default=HAR / "matning.json")
    p.add_argument("--bara-jamfor", action="store_true")
    p.add_argument("--ett-fall", help=argparse.SUPPRESS)
    p.add_argument("--lage", choices=("server", "utan_grans"), help=argparse.SUPPRESS)
    p.add_argument("--post-ut", type=Path, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    granser = VS.serverns_granser()
    data = a.data.resolve()

    if a.ett_fall:
        if a.lage == "server":
            ram, tid = granser["FLODEN_JOBB_MAX_RAM_MB"], granser["FLODEN_JOBB_MAX_TID_S"]
            tak = None
        else:
            ram, tid, tak = UTAN_GRANS["ram_mb"], UTAN_GRANS["tid_s"], int(UTAN_GRANS["celltak"])
        try:
            post = kor_ett_fall(a.ett_fall, data, ram, tid, tak)
            post["granser"] = {"jobb_max_ram_mb": ram, "jobb_max_tid_s": tid,
                               "max_sankgraf_celler": tak or "förval (4 500 000)"}  # fmt: skip
        except Exception:  # noqa: BLE001 - mätskriptets eget fel redovisas
            post = {"fall": a.ett_fall, "skriptfel": traceback.format_exc()}
        a.post_ut.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    varld = json.loads((data / "varld.json").read_text(encoding="utf-8"))
    tidigare: dict[str, Any] = {}
    if a.ut.is_file():
        tidigare = {f["fall"]: f for f in json.loads(a.ut.read_text(encoding="utf-8"))["fall"]}
    poster = dict(tidigare)
    if not a.bara_jamfor:
        for fall in a.fall:
            poster[fall] = mat_fall(fall, data)
            _skriv(a.ut, varld, granser, poster, None)
    _skriv(a.ut, varld, granser, poster, jamfor(data))
    print(f"Skrev {a.ut}")
    return 0


def _skriv(
    ut: Path,
    varld: dict[str, Any],
    granser: dict[str, Any],
    poster: dict[str, Any],
    jmf: dict[str, Any] | None,
) -> None:
    m = VS.maskin()
    m["delad_maskin"] = (
        "Ja: maskinen delas med andra agenter som kör tester. Fallen kördes ett i taget; "
        "belastning, ledigt minne och vägg/CPU-kvot står per mätning."
    )
    data = {
        "paket": "P1 (åtgärdsplanen 2026-12-03), fynd G2: tillrinning uppströms",
        "beskrivning": (
            "PÅHITTAT område (bench/verklig_storlek) med 1 500 m påhittad omgivning "
            "(bench/tillrinning/generera.py). Skyfall läget idag, kallt, tom cache, serverns "
            "barnprocessväg; buffert som större fokus i frågan. Lösarna är oförändrade."
        ),
        "datum": datetime.now(UTC).isoformat(timespec="seconds"),
        "maskin": m,
        "granser_server": {
            "jobb_max_ram_mb": granser["FLODEN_JOBB_MAX_RAM_MB"],
            "jobb_max_tid_s": granser["FLODEN_JOBB_MAX_TID_S"],
            "max_sankgraf_celler": "förval 4 500 000 (FLODEN_MAX_SANKGRAF_CELLER tomt i compose)",
            "container_mem_limit": granser.get("mem_limit"),
            "kalla": "docker-compose.prod.yml (förval), src/karna/inbyggda.py",
        },
        "granser_utan_grans": UTAN_GRANS,
        "omrade": varld,
        "fall": [poster[k] for k in alla_fall() if k in poster],
        "jamforelse": jmf,
    }
    ut.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
