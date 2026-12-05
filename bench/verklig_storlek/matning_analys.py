"""Mäter tid och toppminne för de synkrona analyserna `intervall`, `svf-intervall`, GYF, UTCI.

Kör från repots rot, efter `generera.py`:

    PYTHONPATH=src python bench/verklig_storlek/matning_analys.py [--data DIR]

`POST /api/analys/intervall` och `POST /api/analys/svf-intervall` räknas i servern i anropets tråd,
i huvudprocessen. Här körs samma funktioner (`webb.api_analys.kor_intervall_analys` och
`kor_svf_intervall_analys`, utan förslag, med förvalda parametrar) i en barnprocess under
serverns vakt (`webb.subproc_kor.overvaka_barnprocess`) med jobbgränserna 2 200 MB och
300 s, så att talen går att jämföra med `matning.py`. Områdena är mätfallet i verklig storlek
(en K1-ruta, 3 511 876 celler) och demokvarteret (`data/demo`, om det finns).

Mätt per analys: tid för att läsa markmodellen (i servern cachad i huvudprocessen efter första
anropet), tid för själva analysen, RSS efter importer, efter inläsning och toppminnet (serverns
RSS-vakt och kärnans `ru_maxrss`, MB = 2^20 byte). Resultatet skrivs till `matning_analys.json`.

GYF och UTCI (`--analyser gyf utci gyf_fore_efter utci_k180_fore_efter`) körs med
`webb.gyf_utci.kor_gyf_analys`/`kor_varmestress_analys` på hela rutan (en projektkälla utan
projektform); inläsningen ingår i analysens tid. `_fore_efter` lägger till ett nytt hus mitt i
rutan (före och efter räknas), `utci_k180` använder 180 riktningar.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HAR = Path(__file__).resolve().parent
REPO = HAR.parents[1]
RAM_MB = 2200.0
TID_S = 300.0

_BARN = r"""
import json, resource, sys, time, types
from pathlib import Path

def rss_mb():
    with open("/proc/self/status", encoding="utf-8") as fh:
        for rad in fh:
            if rad.startswith("VmRSS:"):
                return round(int(rad.split()[1]) / 1024.0, 1)
    return None

ut = Path(sys.argv[1]); analys = sys.argv[2]; rutor = [Path(p) for p in sys.argv[3:]]
post = {}
t0 = time.perf_counter()
from webb import api_analys
from webb.api_gemensamt import _las_k1_markmodell_rutor
post["import_s"] = round(time.perf_counter() - t0, 2)
post["rss_efter_import_mb"] = rss_mb()
if analys.startswith(("gyf", "utci")):
    # GYF och UTCI läser projektets K1-rutor själva (inläsningen ingår i analysens tid), via en
    # projektkälla utan projektform: hela rutan räknas, som ett projekt utan avgränsning.
    from webb import gyf_utci
    mall = types.SimpleNamespace(rutor=[types.SimpleNamespace(mapp=r) for r in rutor])
    kalla = types.SimpleNamespace(
        mallar={"vatten": mall}, projektform=lambda: None, stampel="matfall"
    )
    kv = types.SimpleNamespace(
        kalla=lambda _oid: kalla, projektmapp=lambda _oid: None, geomapp=None
    )
    payload = {"omrade_id": "matfall"}
    if analys.endswith("_fore_efter"):
        # Värsta fallet: före och efter (ett nytt hus mitt i rutan, 40 x 40 m, 30 m högt).
        x, y = 150_937.0, 6_575_937.0
        ring = [[x - 20, y - 20], [x + 20, y - 20], [x + 20, y + 20], [x - 20, y + 20],
                [x - 20, y - 20]]
        payload["andringar"] = [{
            "typ": "byggnad_ny", "andring_id": "matfall-hus",
            "geometri": {"type": "Polygon", "coordinates": [ring]},
            "egenskaper": {"hojd_m": 30.0},
        }]
    if analys.startswith("utci_k180"):
        payload["antal_riktningar"] = 180
    t0 = time.perf_counter()
    if analys.startswith("gyf"):
        svar = gyf_utci.kor_gyf_analys(kv, None, payload)
        post["sammanfattning"] = {
            "gyf_fore": svar["fore"]["gyf"], "har_efter": svar["efter"] is not None
        }
    else:
        svar = gyf_utci.kor_varmestress_analys(kv, None, payload)
        post["sammanfattning"] = {
            "utci_medel_c": svar.get("utci_medel_c"), "har_efter": svar.get("efter") is not None,
            "varningar": svar.get("varningar"),
        }
    post["analys_s"] = round(time.perf_counter() - t0, 2)
    post["celler"] = 3511876
    post["rss_efter_analys_mb"] = rss_mb()
    post["maxrss_mb_sjalv"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
    ut.write_text(json.dumps(post, ensure_ascii=False, default=str), encoding="utf-8")
    sys.exit(0)
t0 = time.perf_counter()
modell = _las_k1_markmodell_rutor(rutor)
post["las_modell_s"] = round(time.perf_counter() - t0, 2)
post["celler"] = int(modell.mark_z.size)
post["rss_efter_modell_mb"] = rss_mb()
app = types.SimpleNamespace()
app._tolka_intervall = lambda p, n, d: api_analys._tolka_intervall(app, p, n, d)
app._ladda_analys_omrade = lambda _oid: modell
kropp = json.dumps({"omrade_id": "matfall"}).encode()
t0 = time.perf_counter()
if analys == "intervall":
    svar = api_analys.kor_intervall_analys(app, kropp)
    nycklar = ("antal_korningar", "antal_bifurkationsgrenar", "kortid_s")
    post["sammanfattning"] = {k: svar.get(k) for k in nycklar}
    post["sammanfattning"]["antal_noder"] = svar["sammanfattning"]["antal_noder"]
else:
    svar = api_analys.kor_svf_intervall_analys(app, kropp)
    nycklar = ("antal_riktningar", "antal_osakra_celler", "bredd_max")
    post["sammanfattning"] = {k: svar.get(k) for k in nycklar}
post["analys_s"] = round(time.perf_counter() - t0, 2)
post["rss_efter_analys_mb"] = rss_mb()
post["maxrss_mb_sjalv"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
ut.write_text(json.dumps(post, ensure_ascii=False), encoding="utf-8")
"""


def kor(analys: str, rutor: list[Path]) -> dict[str, Any]:
    from webb.subproc_kor import SubprocFel, SubprocHanterare, overvaka_barnprocess

    with tempfile.TemporaryDirectory(prefix="bench-analys-") as tmp:
        ut = Path(tmp) / "post.json"
        skript = Path(tmp) / "barn.py"
        skript.write_text(_BARN, encoding="utf-8")
        kommando = [sys.executable, str(skript), str(ut), analys, *map(str, rutor)]
        t0 = time.monotonic()
        post: dict[str, Any] = {"analys": analys, "rutor": [p.name for p in rutor]}
        try:
            res = overvaka_barnprocess(
                kommando, max_ram_mb=RAM_MB, max_tid_s=TID_S, hanterare=SubprocHanterare()
            )
            post["utfall"] = "ok" if res.returkod == 0 else f"returkod {res.returkod}"
            topp = res.topp_rss_mb
            post["topp_rss_mb_vakt"] = None if topp is None else round(topp, 1)
        except SubprocFel as exc:
            post["utfall"] = f"{type(exc).__name__}: {exc}"
        post["vaggtid_s"] = round(time.monotonic() - t0, 1)
        barn = resource.getrusage(resource.RUSAGE_CHILDREN)
        post["cpu_s_barn"] = round(barn.ru_utime + barn.ru_stime, 1)
        post["belastning_efter"] = [round(x, 2) for x in os.getloadavg()]
        if ut.is_file():
            post.update(json.loads(ut.read_text(encoding="utf-8")))
    return post


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--data", type=Path, default=HAR / "data")
    p.add_argument("--analyser", nargs="+", default=["intervall", "svf"])
    p.add_argument("--ut", type=Path, default=HAR / "matning_analys.json")
    p.add_argument("--ett", nargs=2, help=argparse.SUPPRESS)
    p.add_argument("--post-ut", type=Path, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    if a.ett:
        omrade, analys = a.ett
        rutor = sorted((a.data / "k1").iterdir()) if omrade == "verklig_storlek" else [
            Path(omrade)
        ]
        a.post_ut.write_text(json.dumps(kor(analys, rutor), ensure_ascii=False), encoding="utf-8")
        return 0

    omraden: dict[str, str] = {"verklig_storlek": "verklig_storlek"}
    demo_k1 = sorted((REPO / "data" / "demo").glob("**/k1/*/mark.tif"))
    if demo_k1:
        omraden["demokvarteret"] = str(demo_k1[0].parent)
    poster = []
    for namn, omrade in omraden.items():
        for analys in a.analyser:
            print(f"[{datetime.now(UTC):%H:%M:%S}] {namn} {analys} ...", flush=True)
            with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
                post_fil = Path(fh.name)
            # Egen mellanprocess per mätning, så att ru_maxrss för barnen gäller just den.
            subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--data", str(a.data),
                 "--ett", omrade, analys, "--post-ut", str(post_fil)],
                check=True,
            )  # fmt: skip
            post = json.loads(post_fil.read_text(encoding="utf-8"))
            post_fil.unlink(missing_ok=True)
            post["omrade"] = namn
            print(json.dumps(post, ensure_ascii=False), flush=True)
            poster.append(post)
    ut = {
        "paket": "2.1 (åtgärdsplanen 2026-12-03)",
        "beskrivning": (
            "POST /api/analys/intervall och /svf-intervall (utan förslag, förvalda parametrar) "
            "i en barnprocess under serverns RSS- och tidsvakt."
        ),
        "datum": datetime.now(UTC).isoformat(timespec="seconds"),
        "granser": {"jobb_max_ram_mb": RAM_MB, "jobb_max_tid_s": TID_S},
        "maskin": {
            "karnor": os.cpu_count(),
            "python": platform.python_version(),
            "os": platform.platform(),
            "delad_maskin": "Ja: andra agenter körde samtidigt (se belastning per post).",
        },
        "poster": poster,
    }
    a.ut.write_text(json.dumps(ut, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Skrev {a.ut}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
