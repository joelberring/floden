"""Ekologins kostnad som funktion av fläckantal och cellstorlek (åtgärdsplan 3.2).

Kör från repots rot, efter `generera.py`:

    PYTHONPATH=src python bench/verklig_storlek/matning_ekologi.py svep --celler 4 5 10 20 30 40
    PYTHONPATH=src python bench/verklig_storlek/matning_ekologi.py dpc --flackar 150 300 450 600

`svep`: mätfallets ekologifråga (`barrskog-nacka`, läget idag) med uttrycklig `cellstorlek_m` och
`max_flackar = 2000` (ingen gräns), en körning per cellstorlek, på serverns barnprocessväg med
serverns gränser (samma mätning som `matning.py`: tom cache, egen mellanprocess, `ru_maxrss`).
Fläckantalet per cellstorlek läses ur förhandsgranskningen.

`dpc`: bara PC/ECA/dPC-steget (`ekologi.konnektivitet.berakna_pc_eca`) för m fläckar, med ett
påhittat kostnadsavstånd (fröet 1), ett m per barnprocess (tid och `ru_maxrss`). Det steget växer
med m³ och styr tiden när fläckarna blir många.

Resultatet skrivs till `bench/verklig_storlek/matning_ekologi.json` (nya poster ersätter gamla med
samma namn).
"""

from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HAR = Path(__file__).resolve().parent
UT = HAR / "matning_ekologi.json"


def _skriv_svepfraga(data: Path, cell_m: float) -> str:
    """Kopia av mätfallets ekologifråga med uttrycklig cellstorlek och utan fläckgräns."""
    text = (data / "fragor" / "ekologi.toml").read_text(encoding="utf-8")
    namn = f"ekologi_svep_c{cell_m:g}".replace(".", "_")
    rad = next(r for r in text.splitlines() if r.startswith("parametrar = "))
    ny = rad.replace(" }", f", cellstorlek_m = {cell_m:g}, max_flackar = 2000 }}")
    ny_id = f'fraga_id = "bench-vs-{namn.replace("_", "-")}"'
    text = text.replace(rad, ny).replace('fraga_id = "bench-verklig-storlek-ekologi"', ny_id)
    (data / "fragor" / f"{namn}.toml").write_text(text, encoding="utf-8")
    return namn


def _dpc_ett(m: int) -> dict[str, Any]:
    import numpy as np

    from ekologi.konnektivitet import berakna_pc_eca

    rng = np.random.default_rng(1)
    xy = rng.uniform(0.0, 2000.0, size=(m, 2))
    d = np.sqrt(((xy[:, None, :] - xy[None, :, :]) ** 2).sum(axis=2)) * rng.uniform(1.0, 3.0)
    d = np.minimum(d, d.T)
    areor = rng.uniform(5_000.0, 50_000.0, size=m)
    rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    t0 = time.perf_counter()
    berakna_pc_eca(areor, d, 1500.0, 4.0e6)
    tid = time.perf_counter() - t0
    return {
        "flackar": m,
        "tid_s": round(tid, 2),
        "maxrss_mb_fore": round(rss0, 1),
        "maxrss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1),
    }


def _spara(poster: dict[str, Any], maskin: dict[str, Any]) -> None:
    gammal: dict[str, Any] = {}
    if UT.is_file():
        gammal = json.loads(UT.read_text(encoding="utf-8"))
    alla = {p["namn"]: p for p in gammal.get("poster", [])}
    alla.update(poster)
    ut = {
        "paket": "3.2 (åtgärdsplanen 2026-12-03)",
        "beskrivning": __doc__.splitlines()[0] if __doc__ else "",
        "datum": datetime.now(UTC).isoformat(timespec="seconds"),
        "maskin": maskin,
        "poster": [alla[k] for k in sorted(alla)],
    }
    UT.write_text(json.dumps(ut, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Skrev {UT}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = p.add_subparsers(dest="lage", required=True)
    s = sub.add_parser("svep")
    s.add_argument("--data", type=Path, default=HAR / "data")
    s.add_argument("--celler", type=float, nargs="+", default=[4.0, 5.0, 10.0, 20.0, 30.0, 40.0])
    d = sub.add_parser("dpc")
    d.add_argument("--flackar", type=int, nargs="+", default=[150, 300, 450, 600])
    d.add_argument("--ett", type=int, help=argparse.SUPPRESS)
    a = p.parse_args(argv)

    sys.path.insert(0, str(HAR))
    import matning  # samma mätväg som matning.py

    if a.lage == "dpc" and a.ett is not None:
        print(json.dumps(_dpc_ett(a.ett)))
        return 0
    poster: dict[str, Any] = {}
    if a.lage == "dpc":
        for m in a.flackar:
            r = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "dpc", "--ett", str(m)],
                check=True, capture_output=True, text=True,
            )  # fmt: skip
            post = json.loads(r.stdout.strip().splitlines()[-1])
            post["namn"] = f"dpc_m{m}"
            post["matdatum"] = datetime.now(UTC).isoformat(timespec="seconds")
            print(post, flush=True)
            poster[post["namn"]] = post
    else:
        granser = matning.serverns_granser()
        for cell in a.celler:
            namn = _skriv_svepfraga(a.data, cell)
            print(f"[{datetime.now(UTC):%H:%M:%S}] {namn} ...", flush=True)
            with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
                post_fil = Path(fh.name)
            subprocess.run(
                [sys.executable, str(HAR / "matning.py"), "--data", str(a.data),
                 "--ett-amne", namn, "--post-ut", str(post_fil)],
                check=True,
            )  # fmt: skip
            post = json.loads(post_fil.read_text(encoding="utf-8"))
            post_fil.unlink(missing_ok=True)
            post["namn"] = namn
            post["cellstorlek_m"] = cell
            post["granser"] = {
                "jobb_max_ram_mb": granser["FLODEN_JOBB_MAX_RAM_MB"],
                "jobb_max_tid_s": granser["FLODEN_JOBB_MAX_TID_S"],
            }
            post["matdatum"] = datetime.now(UTC).isoformat(timespec="seconds")
            print(json.dumps({k: post.get(k) for k in ("skattning", "matt", "skriptfel")},
                             ensure_ascii=False)[:1200], flush=True)
            poster[namn] = post
    _spara(poster, matning.maskin())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
