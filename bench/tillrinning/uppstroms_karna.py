# ruff: noqa: E501
"""P1c: kör metoden genom kärnans avstängda väg (K20-fråga med `uppstroms_*`) och jämför med prototypen.

    PYTHONPATH=src python bench/tillrinning/uppstroms_karna.py --losare statisk --tak-m 150
    PYTHONPATH=src python bench/tillrinning/uppstroms_karna.py --losare dynamik --tak-m 300 --celltak 6000000

Frågan körs som på servern (`webb.subproc_kor.kor_fraga_i_barnprocess`, 2 200 MB, 300 s, celltaket
ur `--celltak`, förval serverns 4 500 000). Frågans `fokus` är projektrutan plus taket och en cell.
Maxdjupet i projektrutan jämförs cell för cell med prototypens resultat (`data/p1c/huvud_metod*.npy`).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR))

import forenklat_gemensamt as g  # noqa: E402

UT = g.DATA / "p1c"


def main(argv: list[str] | None = None) -> int:
    from testsvit.k1_io import las_geotiff
    from webb.subproc_kor import SubprocFel, kor_fraga_i_barnprocess

    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--losare", choices=("statisk", "dynamik"), required=True)
    p.add_argument("--tak-m", type=float, default=300.0)
    p.add_argument("--celltak", type=int, default=4_500_000)
    a = p.parse_args(argv)
    t = a.tak_m + 1.0
    fokus = g.fokus_abs((-t, -t, g.SIDA_M + t, g.SIDA_M + t))
    ruta = g.fokus_abs((0.0, 0.0, g.SIDA_M, g.SIDA_M))
    los = {"statisk": "vatten.statisk_fyllning", "dynamik": "vatten.dynamik"}[a.losare]
    arbets = Path(tempfile.mkdtemp(prefix="p1c-karna-"))
    fraga = arbets / "fraga.toml"
    fraga.write_text(f"""kontrakt = "K20/v1"
fraga_id = "p1c-karna-{a.losare}"
beskrivning = "P1c: uppströmsmetoden genom kärnan (påhittat)."

[scenarier.bas]
bas = "{(g.DATA / 'k1').resolve()}"

[[analyser]]
id = "a"
losare = "{los}"
fokus = [{', '.join(f'{v:.1f}' for v in fokus)}]
parametrar = {{ idf = "stockholmsregn-2024", aterkomsttid_ar = 100, varaktighet_min = 360, klimatfaktor = 1.4, regntyp = "cds", takvatten = true, uppstroms_forberakning = "{(UT / 'huvud').resolve()}", uppstroms_projektruta = [{', '.join(f'{v:.1f}' for v in ruta)}], uppstroms_tak_m = {a.tak_m} }}
""", encoding="utf-8")
    env = {"FLODEN_MAX_SANKGRAF_CELLER": str(a.celltak)}
    os.environ.update(env)
    t0 = time.monotonic()
    post: dict[str, object] = {"losare": los, "tak_m": a.tak_m, "celltak": a.celltak}
    try:
        res = kor_fraga_i_barnprocess(fraga_fil=fraga, cachemapp=arbets / "cache", utmapp=arbets / "ut",
                                      status_fil=arbets / "s.json", max_ram_mb=2200.0, max_tid_s=300.0, extra_env=env)  # fmt: skip
        post.update({"utfall": "ok", "kortid_s": round(time.monotonic() - t0, 1), "topp_rss_mb": round(res.topp_rss_mb or 0.0, 1)})
    except SubprocFel as exc:
        post.update({"utfall": "fel", "fel": str(exc)[:400], "kortid_s": round(time.monotonic() - t0, 1)})
        print(json.dumps(post, ensure_ascii=False))
        return 1
    tif = sorted((arbets / "ut").rglob("max_djup.tif"))[0]
    z, geo = las_geotiff(tif)
    d = g.omrade_ur(z, geo).astype(np.float32)
    ref = UT / ("huvud_metod" + (f"_tak{int(a.tak_m)}" if a.tak_m != 300.0 else "") + ".npy")
    if a.losare == "dynamik":
        ref = UT / "huvud_dyn_metod.npy"
    r = np.load(ref)
    post["jamfort_med"] = ref.name
    post["storsta_skillnad_m"] = float(np.abs(d - r).max())
    post["lika_byte_for_byte"] = bool(np.array_equal(d, r))
    samman = arbets / "ut" / "sammanstallning.json"
    if samman.is_file():
        s = json.loads(samman.read_text(encoding="utf-8"))
        mv = (s.get("jobb") or [{}])[0].get("matvarden") or {}
        post["uppstroms"] = mv.get("uppstroms")
    print(json.dumps(post, ensure_ascii=False))
    data = json.loads((HAR / "uppstroms.json").read_text(encoding="utf-8"))
    data.setdefault("karna", {})[f"{a.losare}_tak{int(a.tak_m)}"] = post
    (HAR / "uppstroms.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
