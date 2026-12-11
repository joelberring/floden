"""Träffbild för förhandsgranskningen (åtgärdsplan etapp 4.1): skattat mot uppmätt.

Läser `matning.json` (och 3,5 M-solen ur `bench/verklig_storlek/matning.json`, samt statisk
fyllning och dynamik ur `bench/tillrinning/matning.json`), genererar varje område igen i /tmp
(några sekunder), kör förhandsgranskningen i den kod som är utcheckad och skriver skattat,
uppmätt och kvoten skattat/uppmätt per fall till `traffbild.json`. Skriver också arbetsmåtten
(cellsteg, mosaikceller, fläckpar) som konstanterna i `karna.korplan.KALIBRERING` anpassas mot.

    PYTHONPATH=src python bench/forhandsgranskning/analys.py
    PYTHONPATH=src python bench/forhandsgranskning/analys.py --matning matning-server.json \
        --ut traffbild-server.json --tid vagg      # servermätningarna, se README.md

Uppmätt tid är barnprocessens CPU-tid (user + sys): maskinen delades med andra agenter, så
väggtiden var upp till fyra gånger längre än CPU-tiden. Uppmätt minne är det största av
kärnans `ru_maxrss` och serverns RSS-vakt.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

HAR = Path(__file__).resolve().parent
REPO = HAR.parents[1]
sys.path.insert(0, str(HAR))


def _skatta(data: Path, fall: str) -> dict[str, Any]:
    from karna.korplan import (
        _dagsljus_skattning,
        _K1Byggnader,
        forhandsgranska,
        planera,
    )
    from karna.resultatcache import ResultatCache
    from karna.utredning import las_fraga

    cache = Path(tempfile.mkdtemp(prefix="fg-analys-cache-"))
    try:
        plan = planera(las_fraga(data / "fragor" / f"{fall}.toml"), ResultatCache(cache))
        fg = forhandsgranska(plan, ram_grans_mb=2200.0, tid_grans_s=300.0)
        j = plan.jobb[0]
        jf = fg.jobb[0]
        ut: dict[str, Any] = {
            "godkand": fg.godkand,
            "hinder": list(fg.hinder),
            "varningar": list(fg.varningar),
            "atgarder": list(fg.atgarder),
            "tid_s": jf.uppskattad_tid_s,
            "ram_mb": jf.uppskattad_ram_mb,
            "celler": jf.uppskattat_celler,
            "ekologi_flackar": jf.ekologi_flackar,
            "skattning_osaker": list(jf.skattning_osaker),
        }
        if j.losare.namn.startswith("dagsljus."):
            rutor = j.rutor or (j.ruta, *j.grannar)
            box = (
                min(r.x_min for r in rutor),
                min(r.y_min for r in rutor),
                max(r.x_max for r in rutor),
                max(r.y_max for r in rutor),
            )
            memo: dict[Path, _K1Byggnader] = {}
            d = _dagsljus_skattning(j, tuple(rutor), box, 1.0, memo)
            ut["arbete"] = {
                "mal_celler": d.mal_celler,
                "mosaik_celler": d.mosaik_celler,
                "riktningar": d.riktningar,
                "cellsteg": d.cellsteg,
                "forberaknad": d.forberaknad,
                "tva_pass": d.tva_pass,
            }
        return ut
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def _uppmatt(post: dict[str, Any]) -> dict[str, Any]:
    m = post.get("matt") or {}
    rss = [x for x in (m.get("maxrss_mb_karna"), m.get("topp_rss_mb_vakt")) if x is not None]
    return {
        "utfall": m.get("utfall"),
        "cpu_s": m.get("cpu_s_barn"),
        "vagg_s": m.get("kortid_s"),
        "ram_mb": max(rss) if rss else None,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    from matning import _skriv_extra_fragor, generera_storlek

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--matning", type=Path, default=HAR / "matning.json")
    ap.add_argument("--ut", type=Path, default=HAR / "traffbild.json")
    ap.add_argument(
        "--tid",
        choices=("cpu", "vagg"),
        default="cpu",
        help="Uppmätt tid att jämföra med: barnprocessens CPU-tid (förval) eller väggtiden "
        "(för servermätningar, där tidsgränsen gäller väggtiden).",
    )
    a = ap.parse_args(argv)
    matning = json.loads(a.matning.read_text("utf-8"))
    vs_fil = REPO / "bench" / "verklig_storlek" / "matning.json"
    vs = json.loads(vs_fil.read_text("utf-8")) if a.matning == HAR / "matning.json" else {}
    poster: list[dict[str, Any]] = list(matning["fall"])
    for p in vs.get("amnen", []):
        if p["amne"] == "sol@3000s":
            poster.append({**p, "sida_m": 1874.0, "fall": "sol", "kalla": "bench/verklig_storlek"})
    har = {(p["sida_m"], p["fall"]) for p in matning["fall"]}
    poster = [
        p for p in poster
        if p.get("kalla") is None or (p["sida_m"], p["fall"]) not in har
    ]  # fmt: skip
    rot = Path(tempfile.mkdtemp(prefix="fg-analys-"))
    rader: list[dict[str, Any]] = []
    try:
        for sida in sorted({p["sida_m"] for p in poster}):
            data = rot / f"s{sida:g}"
            generera_storlek(sida, data)
            _skriv_extra_fragor(data)
            for p in [q for q in poster if q["sida_m"] == sida]:
                fall = p["fall"]
                import karna.korplan as kp

                orig = kp._har_forberaknad_horisont
                if fall == "sol_varm":
                    # Samma skattning som med förberäknad horisont på disk, utan att räkna den.
                    kp._har_forberaknad_horisont = lambda *_a, **_k: True  # type: ignore[assignment]
                try:
                    skatt = _skatta(data, fall)
                finally:
                    kp._har_forberaknad_horisont = orig  # type: ignore[assignment]
                upp = _uppmatt(p)
                rad = {
                    "sida_m": sida,
                    "fall": fall,
                    "kalla": p.get("kalla", "bench/forhandsgranskning"),
                    "skattat": skatt,
                    "uppmatt": upp,
                    "kvot_tid": (
                        None
                        if not upp[f"{a.tid}_s"]
                        else round(skatt["tid_s"] / upp[f"{a.tid}_s"], 2)
                    ),
                    "kvot_ram": (
                        None if not upp["ram_mb"] else round(skatt["ram_mb"] / upp["ram_mb"], 2)
                    ),
                }
                rader.append(rad)
                print(
                    f"{sida:6.0f} {fall:12s} tid {skatt['tid_s']:8.1f} / {upp[a.tid + '_s']} "
                    f"= {rad['kvot_tid']}   ram {skatt['ram_mb']:7.1f} / {upp['ram_mb']} "
                    f"= {rad['kvot_ram']}   godkänd={skatt['godkand']} "
                    f"arbete={skatt.get('arbete')} fl={skatt['ekologi_flackar']}",
                    flush=True,
                )
            shutil.rmtree(data, ignore_errors=True)
    finally:
        shutil.rmtree(rot, ignore_errors=True)
    a.ut.write_text(
        json.dumps({"uppmatt_tid": a.tid, "fall": rader}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
