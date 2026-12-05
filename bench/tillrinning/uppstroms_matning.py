# ruff: noqa: E501
"""P1c: tid och toppminne i barnprocess med serverns gränser (300 s, 2 200 MB), annars utan gräns.

    PYTHONPATH=src python bench/tillrinning/uppstroms_matning.py --steg forbered
    PYTHONPATH=src python bench/tillrinning/uppstroms_matning.py --steg projekt

Samma vakt som P1b (`forenklat_matning.py`: RSS för barnet och dess barn samplad var 0,1 s, stopp
vid gräns, upprepning en gång om väggtiden är mer än 1,4 gånger CPU-tiden). Skriver nyckeln
`matningar` i `bench/tillrinning/uppstroms.json`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_matning as fm  # noqa: E402

JSON_UT = HAR / "uppstroms.json"
S = str(HAR / "uppstroms_metod.py")
PY = [sys.executable, S]
STEG = {
    "forbered": [("forbered_huvud", PY + ["forbered", "--geografi", "huvud"])],
    "projekt": [
        ("projekt_huvud", PY + ["projekt", "--geografi", "huvud"]),
        ("projekt_huvud_hus", PY + ["projekt", "--geografi", "huvud", "--hus"]),
        ("projekt_huvud_dynamik", PY + ["projekt", "--geografi", "huvud", "--dynamik"]),
        ("projekt_huvud_tak150", PY + ["projekt", "--geografi", "huvud", "--tak-m", "150"]),
    ],
    "idag": [
        ("idag_statisk", PY + ["jamforelse", "--geografi", "huvud", "--fall", "idag"]),
        ("idag_dynamik", PY + ["jamforelse", "--geografi", "huvud", "--fall", "dyn_idag"]),
    ],
}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--steg", choices=sorted(STEG), required=True)
    a = p.parse_args(argv)
    for namn, kommando in STEG[a.steg]:
        post = fm.mat(namn, kommando)
        data = json.loads(JSON_UT.read_text(encoding="utf-8")) if JSON_UT.is_file() else {}
        data.setdefault("matningar", {})[namn] = post
        JSON_UT.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
