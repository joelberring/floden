# ruff: noqa: E501
"""P1b: mäter varje variant kallt i en barnprocess, med serverns gränser och vid behov utan.

Kör från repots rot (efter `generera.py` och P1:s `matning.py`, vars resultat återanvänds):

    PYTHONPATH=src python bench/tillrinning/forenklat_matning.py --steg statisk
    PYTHONPATH=src python bench/tillrinning/forenklat_matning.py --steg forberakning
    PYTHONPATH=src python bench/tillrinning/forenklat_matning.py --steg 2d_a   # osv, se STEG

Varje steg tar under ca 8 min (miljön startar ibland om) och skriver sina poster till
`bench/tillrinning/forenklat.json` (nyckeln `matningar`) direkt efter varje variant.

Gränserna är serverns (`docker-compose.prod.yml`): 300 s och 2 200 MB RSS. De vaktas här som i
servern: RSS samplas var 0,1 s (barnprocessen och dess barn, t.ex. Rust-kärnan) och processen
stoppas när en gräns passeras. Stoppas den körs den om utan gräns (3 600 s, 5 000 MB). Väggtid,
CPU-tid och toppminne (`ru_maxrss` för barnen, MB = 2^20 byte) sparas; om väggtiden är mer än
1,4 gånger CPU-tiden (en kärna) upprepas mätningen en gång (delad maskin). För 2D med Rust
använder kärnan båda kärnorna, så kvoten säger mindre där.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HAR = Path(__file__).resolve().parent
REPO = HAR.parents[1]
JSON_UT = HAR / "forenklat.json"
SERVER = {"tid_s": 300.0, "ram_mb": 2200.0}
UTAN = {"tid_s": 3600.0, "ram_mb": 5000.0}
STORD_KVOT = 1.4

PY = [sys.executable]
STEG: dict[str, list[tuple[str, list[str]]]] = {
    "statisk": [
        (f"statisk_{v}", PY + [str(HAR / "forenklat_statisk.py"), "--variant", v])
        for v in ("A_rep", "C_tam", "C_tam_hela", "E_mag", "A_ing", "A_sida", "C_tam_ing", "C_tam_sida",
                  "E_mag_ing", "E_mag_sida", "E_mag4_ing", "E_mag4_sida")
    ],
    "forberakning": [
        ("forberakning_tid_area_manning_upp1500", PY + [str(HAR / "forenklat_inflode.py"), "--yttre", "upp1500"]),
        ("forberakning_magasin_B", PY + [str(HAR / "forenklat_magasin.py"), "--kalla", "B"]),
        ("forberakning_magasin_grov4", PY + [str(HAR / "forenklat_magasin.py"), "--kalla", "grov4"]),
        ("nedstroms_Sned", PY + [str(HAR / "forenklat_nedstroms.py"), "--variant", "Sned"]),
        ("nedstroms_Sned_vall", PY + [str(HAR / "forenklat_nedstroms.py"), "--variant", "Sned_vall"]),
    ],
    "2d_a": [(f"2d_{v}", PY + [str(HAR / "forenklat_2d.py"), "--variant", v, "--cell-m", "8"]) for v in ("A8", "C8", "D8f8")],
    "2d_b": [(f"2d_{v}", PY + [str(HAR / "forenklat_2d.py"), "--variant", v, "--cell-m", "8"]) for v in ("B8",)],
    "2d_c": [(f"2d_{v}", PY + [str(HAR / "forenklat_2d.py"), "--variant", v, "--cell-m", "8"]) for v in ("D8f4", "E8")],
}


def _rss_mb(pid: int) -> float:
    """RSS för processen och alla dess ättlingar (MB)."""
    tot = 0.0
    barn = {pid}
    try:
        out = subprocess.run(["ps", "-e", "-o", "pid=,ppid=,rss="], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return 0.0
    rader = [tuple(int(x) for x in r.split()) for r in out.splitlines() if r.strip()]
    andrad = True
    while andrad:
        andrad = False
        for p, pp, _ in rader:
            if pp in barn and p not in barn:
                barn.add(p)
                andrad = True
    for p, _, rss in rader:
        if p in barn:
            tot += rss / 1024.0
    return tot


def kor_en(kommando: list[str], tid_s: float, ram_mb: float) -> dict[str, Any]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    fore = resource.getrusage(resource.RUSAGE_CHILDREN)
    bel = os.getloadavg()
    t0 = time.monotonic()
    proc = subprocess.Popen(kommando, cwd=REPO, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            start_new_session=True)  # fmt: skip
    topp, utfall = 0.0, "ok"
    while proc.poll() is None:
        r = _rss_mb(proc.pid)
        topp = max(topp, r)
        if r > ram_mb:
            utfall = "minnestak"
        elif time.monotonic() - t0 > tid_s:
            utfall = "tidsgrans"
        if utfall != "ok":
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            break
        time.sleep(0.1)
    vagg = time.monotonic() - t0
    fel = (proc.stderr.read().decode("utf-8", "replace")[-600:] if proc.stderr else "")
    efter = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (efter.ru_utime - fore.ru_utime) + (efter.ru_stime - fore.ru_stime)
    if utfall == "ok" and proc.returncode != 0:
        utfall = "fel"
    return {
        "utfall": utfall, "vaggtid_s": round(vagg, 1), "cpu_s": round(cpu, 1),
        "vagg_per_cpu": round(vagg / cpu, 2) if cpu > 0 else None,
        "topp_rss_mb_sampling": round(topp, 1),
        "maxrss_mb_barn_kumulativ": round(efter.ru_maxrss / 1024.0, 1),
        "belastning_fore": [round(x, 2) for x in bel],
        "fel": fel if utfall == "fel" else None,
        "gransar": {"tid_s": tid_s, "ram_mb": ram_mb},
        "matdatum": datetime.now(UTC).isoformat(timespec="seconds"),
    }  # fmt: skip


def mat(namn: str, kommando: list[str], lagen: tuple[str, ...] = ("server", "utan_grans")) -> dict[str, Any]:
    poster = []
    for lage, gr in (("server", SERVER), ("utan_grans", UTAN)):
        if lage not in lagen:
            continue
        for forsok in (1, 2):
            m = kor_en(kommando, gr["tid_s"], gr["ram_mb"])
            m.update({"lage": lage, "forsok": forsok})
            poster.append(m)
            print(f"[{datetime.now(UTC):%H:%M:%S}] {namn} {lage} {forsok}: {m['utfall']} {m['vaggtid_s']} s, cpu {m['cpu_s']} s, {m['topp_rss_mb_sampling']} MB", flush=True)
            if m["utfall"] == "ok" and (m["vagg_per_cpu"] or 0) > STORD_KVOT and forsok == 1 and not namn.startswith("2d"):
                continue
            break
        if poster[-1]["utfall"] == "ok":
            break
    return {"namn": namn, "kommando": [Path(k).name if "/" in k else k for k in kommando[1:]], "matningar": poster}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--steg", choices=sorted(STEG), required=True)
    p.add_argument("--lage", choices=("server", "utan_grans"), nargs="+", default=["server", "utan_grans"],
                   help="Bara dessa lägen (en avbruten mätning kan tas om i delar; posterna läggs ihop).")
    a = p.parse_args(argv)
    for namn, kommando in STEG[a.steg]:
        post = mat(namn, kommando, tuple(a.lage))
        data = json.loads(JSON_UT.read_text(encoding="utf-8")) if JSON_UT.is_file() else {}
        tidigare = data.setdefault("matningar", {}).get(namn)
        if tidigare and set(a.lage) != {"server", "utan_grans"}:
            post["matningar"] = [m for m in tidigare["matningar"] if m["lage"] not in a.lage] + post["matningar"]
        data["matningar"][namn] = post
        JSON_UT.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
