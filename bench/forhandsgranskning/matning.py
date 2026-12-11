"""Kalibreringsmätning för förhandsgranskningen (åtgärdsplan etapp 4.1; fynd K5, T2, L6).

Mäter tid och toppminne för skyfall, sol, SVF, VSC och ekologi på det påhittade området i
`bench/verklig_storlek` i flera storlekar (förval 500, 1 000 och 1 874 m i sida, alltså
0,25, 1,0 och 3,5 miljoner celler med 1 m-celler), kallt (tom cache, ingen förberäknad
horisont) och för sol även varmt (med förberäknad horisont bredvid K1-rutan, som på servern).
Samma väg som servern: `webb.subproc_kor.kor_fraga_i_barnprocess` med serverns RAM-gräns per
jobb; tidsgränsen är höjd (förval 3 000 s) så att varje fall mäts klart.

    PYTHONPATH=src python bench/forhandsgranskning/matning.py                  # allt (ca 40 min)
    PYTHONPATH=src python bench/forhandsgranskning/matning.py --sidor 500 --fall sol vsc

Data genereras i `--data-rot` (förval /tmp/floden-fg-data) och tas bort efteråt (diskutrymmet
är knappt), om inte `--behall-data` anges. Resultatet läggs till i `matning.json` här; fall som
redan finns ersätts. Skattningen bredvid varje mätning är förhandsgranskningen i den kod som
körs (`karna.korplan.forhandsgranska`), så att träffbilden (skattat/uppmätt) kan läsas direkt.

Fall (`--fall`):
- `skyfall`, `sol`, `svf`, `vsc`, `ekologi` (`ekologi` med `max_flackar = 500`, så att
  fläckgränsen inte stoppar mätningen; gränsen ägs av paket 3.2).
- `sol_2m`: sol med `cellstorlek_m = 2` (rådet "öka cellstorlek_m" prövat).
- `sol_1datum`: sol med bara första datumet (20 mars), som i genomlysningens röktest.
- `sol_sammanhangande`, `skuggmask` (kl. 9, 12, 15, 18): samma horisontpass, eget minne.
- `sol_10_14`: sol med tidsfönstret 10–14 (rådet som förhandsgranskningen ger för 1 874 m).
- `sol_varm`: sol med förberäknad horisont (`geografi.mappa_horisont.berakna_horisont_for_ruta`,
  samma funktion som geografibygget); förberäkningens egen tid och minne mäts också.
"""

from __future__ import annotations

import argparse
import json
import os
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
REPO = HAR.parents[1]
VS = REPO / "bench" / "verklig_storlek"
STANDARD_SIDOR = (500.0, 1000.0, 1874.0)
STANDARD_FALL = (
    "skyfall",
    "dynamik",
    "vsc",
    "ekologi",
    "sol",
    "sol_1datum",
    "sol_2m",
    "svf",
    "sol_varm",
)
EXTRA_FALL = ("sol_10_14", "sol_sammanhangande", "skuggmask")
"""Rådet för sol prövat: tidsfönstret 10–14 som förhandsgranskningen föreslår för 1 874 m."""


def _importera_vs() -> tuple[Any, Any]:
    """`generera` och `matning` ur bench/verklig_storlek, under egna namn (den här filen heter
    också matning.py)."""
    import importlib.util

    ut = []
    for namn in ("generera", "matning"):
        modnamn = f"verklig_storlek_{namn}"
        if modnamn not in sys.modules:
            spec = importlib.util.spec_from_file_location(modnamn, VS / f"{namn}.py")
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            sys.modules[modnamn] = mod
            spec.loader.exec_module(mod)
        ut.append(sys.modules[modnamn])
    return ut[0], ut[1]


def generera_storlek(sida_m: float, ut: Path) -> dict[str, Any]:
    """Samma generator som `bench/verklig_storlek`, med annan sida (gatunätet skalas med)."""
    generera, _ = _importera_vs()
    generera.SIDA_M = float(sida_m)
    # Samma kvartersstorlek som i 1 874 m-fallet (12 gator), så att husen får plats.
    generera.ANTAL_GATOR = max(3, round(12 * float(sida_m) / 1874.0))
    meta: dict[str, Any] = generera.generera(ut)
    _skriv_extra_fragor(ut)
    return meta


def _skriv_extra_fragor(data: Path) -> None:
    fdir = data / "fragor"
    sol = (fdir / "sol.toml").read_text(encoding="utf-8")
    (fdir / "sol_2m.toml").write_text(
        sol.replace("cellstorlek_m = 1", "cellstorlek_m = 2"), encoding="utf-8"
    )
    (fdir / "sol_1datum.toml").write_text(
        sol.replace('datum = ["2026-03-20", "2026-09-22"]', 'datum = ["2026-03-20"]'),
        encoding="utf-8",
    )
    (fdir / "sol_varm.toml").write_text(sol, encoding="utf-8")
    (fdir / "sol_10_14.toml").write_text(
        sol.replace("h_min_grader = 5 }", "h_min_grader = 5, start_timme = 10, slut_timme = 14 }"),
        encoding="utf-8",
    )
    (fdir / "sol_sammanhangande.toml").write_text(
        sol.replace('"dagsljus.soltimmar_mark"', '"dagsljus.soltimmar_sammanhangande"'),
        encoding="utf-8",
    )
    rader = sol.splitlines()
    rader = [
        'losare = "dagsljus.skuggmask_vid_klockslag"' if r.startswith("losare =")
        else 'parametrar = { datum = "2026-03-20", klockslag = [9, 12, 15, 18], '
        "azimutriktningar = 180, cellstorlek_m = 1, hojd_max_m = 60, h_min_grader = 5 }"
        if r.startswith("parametrar =") else r
        for r in rader
    ]  # fmt: skip
    (fdir / "skuggmask.toml").write_text("\n".join(rader) + "\n", encoding="utf-8")
    eko = (fdir / "ekologi_max500.toml").read_text(encoding="utf-8")
    (fdir / "ekologi.toml").write_text(eko, encoding="utf-8")
    skyfall = (fdir / "skyfall.toml").read_text(encoding="utf-8")
    (fdir / "dynamik.toml").write_text(
        skyfall.replace('"vatten.statisk_fyllning"', '"vatten.dynamik"')
        .replace('id = "skyfall"', 'id = "dynamik"')
        .replace("-skyfall", "-dynamik")
        .replace("ämne skyfall", "ämne dynamik")
        .replace("storlek: skyfall", "storlek: dynamik"),
        encoding="utf-8",
    )


def forberakna_horisont(data: Path) -> dict[str, Any]:
    """Förberäknar horisonten för K1-rutan med solfrågans parametrar, som geografibygget gör,
    i `<data>/horisont/<ruta>/` (upptäcks av lösaren bredvid `<data>/k1/<ruta>/`)."""
    import tomllib
    import zipfile

    import numpy as np

    import dagsljus.horisont as dh
    from geografi.mappa_horisont import berakna_horisont_for_ruta
    from karna.rutscenario import _las_ruta

    def _snal_skrivare(
        sokvag: Path, h_rad: Any, *, h0_rad: Any = None, lagra_exakt_f32: bool = True
    ) -> Path:
        # Samma innehåll som `skriv_horisont_profil` (h_rad.npy, som lösaren läser först), men
        # skrivet direkt till zip-posten utan kopior i minnet: 1 000 m-fallet dödades (SIGKILL)
        # av mätmaskinens minne med originalet (kub + uint16-kopia + två buffertkopior).
        _ = lagra_exakt_f32
        with zipfile.ZipFile(sokvag, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
            for namn, kub in (("h_rad.npy", h_rad), ("h0_rad.npy", h0_rad)):
                if kub is not None:
                    with zf.open(namn, "w", force_zip64=True) as fh:
                        np.lib.format.write_array(fh, np.ascontiguousarray(kub, np.float32))
        return Path(sokvag)

    dh.skriv_horisont_profil = _snal_skrivare  # type: ignore[assignment]

    fraga = tomllib.loads((data / "fragor" / "sol.toml").read_text(encoding="utf-8"))
    p = fraga["analyser"][0]["parametrar"]
    k1 = data / "k1"
    rutmapp = next(m for m in sorted(k1.iterdir()) if (m / "terrang.tif").is_file())
    ruta = _las_ruta(rutmapp, ruta_id=rutmapp.name)
    t0 = time.monotonic()
    meta = berakna_horisont_for_ruta(
        ruta,
        (),
        data / "horisont" / ruta.ruta_id,
        azimutriktningar=int(p["azimutriktningar"]),
        hojd_max_m=float(p["hojd_max_m"]),
        h_min_grader=float(p["h_min_grader"]),
        cellstorlek_m=float(p["cellstorlek_m"]),
        enhet="cpu",
    )
    fil = data / "horisont" / ruta.ruta_id / "horisont.npz"
    return {
        "tid_s": round(time.monotonic() - t0, 1),
        "form": meta["form"],
        "fil_mb": round(fil.stat().st_size / 2**20, 1),
    }


def _kor_fall(fall: str, data: Path, ram_mb: float, tid_s: float) -> dict[str, Any]:
    _, matning = _importera_vs()
    post: dict[str, Any] = matning.kor_ett_amne(fall, data, ram_mb, tid_s)
    # På macOS (darwin) returnerar resource.getrusage().ru_maxrss byte i stället för KiB.
    if sys.platform == "darwin":
        matt = post.get("matt")
        if isinstance(matt, dict) and isinstance(matt.get("maxrss_mb_karna"), int | float):
            matt["maxrss_mb_karna"] = round(float(matt["maxrss_mb_karna"]) / 1024.0, 1)
    return post


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--sidor", nargs="+", type=float, default=list(STANDARD_SIDOR))
    p.add_argument("--fall", nargs="+", default=list(STANDARD_FALL))
    p.add_argument("--data-rot", type=Path, default=Path("/tmp/floden-fg-data"))
    p.add_argument("--ut", type=Path, default=HAR / "matning.json")
    p.add_argument("--tidsgrans-s", type=float, default=3000.0)
    p.add_argument("--ramgrans-mb", type=float, default=None,
                   help="Förval: serverns gräns ur docker-compose.prod.yml (2 200 MB).")
    p.add_argument("--behall-data", action="store_true")
    p.add_argument("--ett", nargs=3, metavar=("FALL", "DATA", "POST_UT"), help=argparse.SUPPRESS)
    p.add_argument("--forberakna", nargs=2, metavar=("DATA", "POST_UT"), help=argparse.SUPPRESS)
    a = p.parse_args(argv)  # fmt: skip
    _, matning = _importera_vs()
    granser = matning.serverns_granser()
    ram_mb = a.ramgrans_mb or granser["FLODEN_JOBB_MAX_RAM_MB"]

    if a.ett:
        fall, data, post_ut = a.ett[0], Path(a.ett[1]), Path(a.ett[2])
        try:
            post = _kor_fall(fall, data, ram_mb, a.tidsgrans_s)
        except Exception:  # noqa: BLE001 - mätskriptets eget fel redovisas
            post = {"amne": fall, "skriptfel": traceback.format_exc()}
        post_ut.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    if a.forberakna:
        data, post_ut = Path(a.forberakna[0]), Path(a.forberakna[1])
        try:
            post = forberakna_horisont(data)
        except Exception:  # noqa: BLE001
            post = {"skriptfel": traceback.format_exc()}
        post["maxrss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
        post_ut.write_text(json.dumps(post, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    gammal: dict[str, Any] = {}
    if a.ut.is_file():
        gammal = json.loads(a.ut.read_text(encoding="utf-8"))
    poster: dict[str, Any] = {f"{q['sida_m']:g}/{q['fall']}": q for q in gammal.get("fall", [])}
    omraden: dict[str, Any] = dict(gammal.get("omraden", {}))
    forberakningar: dict[str, Any] = dict(gammal.get("forberakning_horisont", {}))

    def _barn(args: list[str]) -> dict[str, Any]:
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
            post_fil = Path(fh.name)
        subprocess.run([sys.executable, str(Path(__file__).resolve()), *args, str(post_fil)],
                       check=True)  # fmt: skip
        post: dict[str, Any] = json.loads(post_fil.read_text(encoding="utf-8"))
        post_fil.unlink(missing_ok=True)
        return post

    for sida in a.sidor:
        data = a.data_rot / f"s{sida:g}"
        print(f"[{datetime.now(UTC):%H:%M:%S}] genererar {sida:g} m ...", flush=True)
        meta = generera_storlek(sida, data)
        omraden[f"{sida:g}"] = meta
        try:
            for fall in a.fall:
                if fall in ("sol_varm", "svf") and sida > 1000.0:
                    # Kuben för alla 180 riktningar är 5 byte × 180 × celler: ca 3 GB vid 3,5 M,
                    # över RAM-gränsen (och förberäkningen ryms inte i mätmaskinens minne).
                    print(f"{sida:g} m {fall}: hoppas över (kuben ryms inte)", flush=True)
                    continue
                if fall == "sol_varm":
                    print(f"[{datetime.now(UTC):%H:%M:%S}] {sida:g} m förberäknar horisont ...",
                          flush=True)  # fmt: skip
                    fb = _barn(["--forberakna", str(data)])
                    fb["matdatum"] = datetime.now(UTC).isoformat(timespec="seconds")
                    fb["belastning_efter"] = [round(x, 2) for x in os.getloadavg()]
                    forberakningar[f"{sida:g}"] = fb
                    print(json.dumps(fb, ensure_ascii=False), flush=True)
                    if "skriptfel" in fb:
                        continue
                print(f"[{datetime.now(UTC):%H:%M:%S}] {sida:g} m {fall} ...", flush=True)
                post = _barn(["--tidsgrans-s", str(a.tidsgrans_s),
                              *([] if a.ramgrans_mb is None else ["--ramgrans-mb",
                                                                  str(a.ramgrans_mb)]),
                              "--ett", fall, str(data)])  # fmt: skip
                post.update(
                    sida_m=sida,
                    fall=fall,
                    matdatum=datetime.now(UTC).isoformat(timespec="seconds"),
                    granser={"jobb_max_ram_mb": ram_mb, "jobb_max_tid_s": a.tidsgrans_s},
                )
                poster[f"{sida:g}/{fall}"] = post
                kort = {k: post.get(k) for k in ("skattning", "matt", "skriptfel")}
                print(json.dumps(kort, ensure_ascii=False)[:1200], flush=True)
                _skriv(a.ut, poster, omraden, forberakningar, matning)
        finally:
            if not a.behall_data:
                shutil.rmtree(data, ignore_errors=True)
    _skriv(a.ut, poster, omraden, forberakningar, matning)
    print(f"Skrev {a.ut}")
    return 0


def _skriv(
    ut: Path,
    poster: dict[str, Any],
    omraden: dict[str, Any],
    forberakningar: dict[str, Any],
    matning: Any,
) -> None:
    def nyckel(k: str) -> tuple[float, int, str]:
        sida, fall = k.split("/", 1)
        idx = STANDARD_FALL.index(fall) if fall in STANDARD_FALL else 99
        return (float(sida), idx, fall)

    try:
        maskin = matning.maskin()
    except Exception as exc:  # noqa: BLE001 - t.ex. utan git i avbildningen på servern
        import platform

        maskin = {"python": platform.python_version(), "karnor": os.cpu_count(), "fel": str(exc)}
    data = {
        "paket": "4.1 (åtgärdsplanen 2026-12-03): kalibrering av förhandsgranskningen",
        "beskrivning": (
            "Påhittat område (bench/verklig_storlek/generera.py) i flera storlekar, läget idag, "
            "ett fall per körning i egen barnprocess, tom cache, serverns barnprocessväg och "
            "RAM-gräns; tidsgränsen höjd så att varje fall mäts klart."
        ),
        "datum": datetime.now(UTC).isoformat(timespec="seconds"),
        "maskin": maskin,
        "omraden": omraden,
        "forberakning_horisont": forberakningar,
        "fall": [poster[k] for k in sorted(poster, key=nyckel)],
    }
    ut.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
