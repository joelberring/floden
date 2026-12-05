"""Mäter LBM-vindlösarens kostnad per cellsteg (åtgärdsplan etapp 4.1, fynd L6).

Kör vindbiblioteket (`luft.kedja.bygg_vindbibliotek`, samma väg som `luft.vindkomfort` och
`luft.halt`) för en vindriktning på det påhittade 500 m-området i `bench/verklig_storlek`, med
grovt rutnät (förval `dx_m` 16, 12 och 8 m) så att varje fall tar sekunder till någon minut.
Redovisar rutnätets form, antal tidssteg, väggtid, CPU-tid och toppminne per fall, och
kvoten sekunder per (cell × steg), som förhandsgranskningens luftmodell bygger på.

    PYTHONPATH=src python bench/forhandsgranskning/matning_luft.py

Data genereras i /tmp och tas bort efteråt. Resultatet skrivs till `matning_luft.json` här.
"""

from __future__ import annotations

import argparse
import json
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))


def ett_fall(data: Path, dx_m: float) -> dict[str, Any]:
    from karna.geometri.luftgeometri import luft_geometri
    from luft.kedja import bygg_vindbibliotek
    from luft.lbm import LbmParametrar
    from luft.typer import Inflode

    rutor = [m for m in sorted((data / "k1").iterdir()) if (m / "terrang.tif").is_file()]
    loggrader: list[str] = []
    t0 = time.monotonic()
    c0 = time.process_time()
    geom = luft_geometri(rutor, dx_m=dx_m)
    t_geom = time.monotonic() - t0
    bygg_vindbibliotek(
        geom.spec,
        [270.0],
        Inflode(5.0, 10.0, 0.5),
        LbmParametrar(upprampning_genomstromningar=2.0, medel_genomstromningar=2.0),
        backend="numpy",
        logg=loggrader.append,
    )
    return {
        "dx_m": dx_m,
        "riktningar": 1,
        "genomstromningar": 2.0,
        "hojd_doman_m": geom.spec.hojd_doman_m,
        "logg": loggrader,
        "tid_geometri_s": round(t_geom, 2),
        "kortid_s": round(time.monotonic() - t0, 2),
        "cpu_s": round(time.process_time() - c0, 2),
        "maxrss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dx", nargs="+", type=float, default=[16.0, 12.0, 8.0])
    p.add_argument("--sida-m", type=float, default=500.0)
    p.add_argument("--ut", type=Path, default=HAR / "matning_luft.json")
    p.add_argument("--ett", nargs=3, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    if a.ett:
        try:
            post = ett_fall(Path(a.ett[0]), float(a.ett[1]))
        except Exception:  # noqa: BLE001 - redovisas
            post = {"skriptfel": traceback.format_exc()}
        Path(a.ett[2]).write_text(json.dumps(post, ensure_ascii=False, indent=2), "utf-8")
        return 0

    from matning import generera_storlek  # type: ignore[import-not-found]

    data = Path(tempfile.mkdtemp(prefix="floden-fg-luft-")) / "data"
    poster = []
    try:
        omrade = generera_storlek(a.sida_m, data)
        for dx in a.dx:
            post_fil = data.parent / f"post_{dx:g}.json"
            subprocess.run([sys.executable, str(Path(__file__).resolve()), "--ett", str(data),
                            str(dx), str(post_fil)], check=True)  # fmt: skip
            post = json.loads(post_fil.read_text("utf-8"))
            print(json.dumps(post, ensure_ascii=False), flush=True)
            poster.append(post)
    finally:
        shutil.rmtree(data.parent, ignore_errors=True)
    from matning import _importera_vs  # type: ignore[import-not-found]

    _, matning = _importera_vs()
    try:
        maskin = matning.maskin()
    except Exception as exc:  # noqa: BLE001 - t.ex. utan git i avbildningen på servern
        maskin = {"fel": str(exc)}
    ut = {
        "paket": "4.1 (åtgärdsplanen 2026-12-03): kalibrering av luftens skattning (L6)",
        "datum": datetime.now(UTC).isoformat(timespec="seconds"),
        "maskin": maskin,
        "omrade": {k: omrade[k] for k in ("sida_m", "celler", "antal_hus", "hushojd_m")},
        "fall": poster,
    }
    a.ut.write_text(json.dumps(ut, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Skrev {a.ut}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
