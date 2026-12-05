"""Sol på demovärlden i större storlek, som i genomlysningens röktest (T2), för att förklara
skillnaden mot `bench/verklig_storlek` (åtgärdsplan etapp 4.1).

Genomlysningen mätte ca 135 s per soljobb på `demovarld.varld.DemoVarld` med `sida_m = 1874`
(3,5 M celler), mot 509 s CPU i `bench/verklig_storlek` med samma cellantal och samma
solparametrar. Det här skriptet bygger demovärlden som EN K1-ruta med sidan `--sida-m`
(förval 1 000 m) och kör samma solfråga (Stockholms förval) genom serverns barnprocessväg,
kallt. Förhandsgranskningens cellstegsmodell ger samma arbete för samma geometri; skillnaden
i CPU-tid mot `matning.json` (samma sida) visar hur mycket terrängen och husen betyder.

    PYTHONPATH=src python bench/forhandsgranskning/matning_demovarld.py [--sida-m 1000]

Data i /tmp, tas bort efteråt. Resultatet läggs i `matning_demovarld.json`.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))


def bygg(sida_m: float, data: Path) -> dict[str, Any]:
    from demovarld.varld import DemoVarld, bygg_ruta

    v = DemoVarld(sida_m=sida_m)
    k1 = data / "k1"
    k1.mkdir(parents=True)
    bygg_ruta(v, k1, v.e0_m, v.n0_m, sida_m)
    fdir = data / "fragor"
    fdir.mkdir()
    fok = f"[{v.e0_m:.1f}, {v.n0_m:.1f}, {v.e0_m + sida_m:.1f}, {v.n0_m + sida_m:.1f}]"
    (fdir / "sol.toml").write_text(
        "\n".join(
            [
                'kontrakt = "K20/v1"',
                'fraga_id = "bench-demovarld-sol"',
                'beskrivning = "Sol på demovärlden i större storlek (påhittat)."',
                "",
                "[scenarier.bas]",
                'bas = "../k1"',
                "",
                "[[analyser]]",
                'id = "sol"',
                'losare = "dagsljus.soltimmar_mark"',
                f"fokus = {fok}",
                'parametrar = { datum = ["2026-03-20", "2026-09-22"], steg_min = 10, '
                "azimutriktningar = 180, cellstorlek_m = 1, hojd_max_m = 60, h_min_grader = 5 }",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return {"sida_m": sida_m, "celler": int(round(sida_m)) ** 2, "e0_m": v.e0_m, "n0_m": v.n0_m}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--sida-m", type=float, default=1000.0)
    p.add_argument("--ut", type=Path, default=HAR / "matning_demovarld.json")
    a = p.parse_args(argv)
    from matning import _importera_vs  # type: ignore[import-not-found]

    _, vs = _importera_vs()
    data = Path(tempfile.mkdtemp(prefix="floden-fg-demo-")) / "data"
    try:
        omrade = bygg(a.sida_m, data)
        post = vs.kor_ett_amne("sol", data, 2200.0, 3000.0)
    finally:
        shutil.rmtree(data.parent, ignore_errors=True)
    ut = {
        "paket": "4.1 (åtgärdsplanen 2026-12-03): sol på demovärlden, jämfört med matning.json",
        "datum": datetime.now(UTC).isoformat(timespec="seconds"),
        "maskin": vs.maskin(),
        "omrade": omrade,
        "sol": post,
    }
    a.ut.write_text(json.dumps(ut, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(post.get("matt"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
