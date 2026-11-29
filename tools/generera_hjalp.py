"""Genererar docs/HJALP.md och webb/src/hjalp/data.generated.ts ur data/hjalp/*.toml.

    python tools/generera_hjalp.py                 # skriv
    python tools/generera_hjalp.py --kontrollera   # felkod 1 om något glidit isär eller inte håller

Format och regler: data/hjalp/README.md. Logik: src/gemensamt/hjalp.py.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from gemensamt import hjalp  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kontrollera", action="store_true")
    args = ap.parse_args()
    data = hjalp.las_hjalp()
    fel = hjalp.kontrollera(data)
    if fel:
        print("\n".join(fel))
        return 1
    antal = hjalp.metodantal()
    ny_md = hjalp.markdown(data, antal)
    ny_ts = hjalp.ts_innehall(data, antal)
    if args.kontrollera:
        ok = (
            hjalp.HJALP_MD.is_file()
            and hjalp.HJALP_MD.read_text(encoding="utf-8") == ny_md
            and hjalp.TS_UT.is_file()
            and hjalp.TS_UT.read_text(encoding="utf-8") == ny_ts
        )
        if not ok:
            print("Genererade filer är inte i takt med data/hjalp/: kör tools/generera_hjalp.py")
        return 0 if ok else 1
    hjalp.HJALP_MD.write_text(ny_md, encoding="utf-8")
    hjalp.TS_UT.parent.mkdir(parents=True, exist_ok=True)
    hjalp.TS_UT.write_text(ny_ts, encoding="utf-8")
    print(f"Skrev {hjalp.HJALP_MD} och {hjalp.TS_UT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
