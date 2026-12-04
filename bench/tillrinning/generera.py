# ruff: noqa: E501
"""Mätfall för tillrinning uppströms (paket P1, fynd G2): mätfallet i verklig storlek med omgivning.

Kör från repots rot:

    PYTHONPATH=src python bench/tillrinning/generera.py [--ut bench/tillrinning/data]

Projektområdet är samma påhittade område som i `bench/verklig_storlek` (1 874 x 1 874 m, 1 m-celler,
3 511 876 celler, samma frö, gator, hus och skog). Runt det läggs 1 500 m påhittad omgivande terräng
åt alla håll, så att skyfallet kan räknas med 0, 100, 500 och 1 500 m buffert. Allt är PÅHITTAT och
deterministiskt.

Omgivningen:
- Samma grundlutning som området fortsätter utåt: marken stiger 4 promille mot norr och 2 promille mot
  väster. Norr och väster är alltså uppströms; vatten därifrån rinner mot området. Söder och öster är
  nedströms.
- Ojämnhet (mjukt brus, 2 m, våglängd ca 250 m) och 120 sänkor (0,3-2 m) i omgivningen. Båda tonas in
  över de första 200 m utanför området, så att marken är sammanhängande vid områdets kant och området
  självt är exakt som i `bench/verklig_storlek`.
- Omgivningen är gräs utan hus och träd (inget takvatten utanför området).

K1 byggs som en mosaik av 500 m-rutor utan överlapp (som stadsgeografierna, `geografi.stadsbatch`),
10 x 10 rutor (5 000 x 5 000 m, 25 miljoner celler). Skyfallet beskärs till frågans `fokus` på samma
väg som ett flerrutorsprojekt (`karna.inbyggda._beskar_mosaik_till_fokus`).

Frågorna (K20) skrivs i `<ut>/fragor/<losare>_<variant>.toml`, en per lösare (statisk fyllning,
dynamik) och buffert: `0` (dagens beräkningsruta), `runt<b>` (området plus b m åt alla håll, som
"avgränsningen plus krav_buffert_m" i G2:s åtgärdsförslag) och `upp<b>` (området plus b m bara mot
norr och väster, alltså bara uppströms). Regn och takvatten som Stockholms förval.

Till sist räknas geografins tillrinningsområde för området med geografins egen funktion
(`geografi.tillrinning.tillrinning_uppstroms`) på 10 m-celler, så att det syns vad mappningen hade
skrivit som `krav_buffert_m` för detta fall (geografierna använder 2 m; här 10 m för att den rena
Python-slingan ska ta sekunder i stället för minuter).

Genererad data checkas inte in (`bench/tillrinning/data/` står i .gitignore).
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

HAR = Path(__file__).resolve().parent
sys.path.insert(0, str(HAR.parent / "verklig_storlek"))

import generera as vs  # type: ignore[import-not-found]  # noqa: E402  (bench/verklig_storlek/generera.py)

KODVERSION = "bench-tillrinning/1"
KALLA = "bench-tillrinning"
OMGIVNING_M = 1500.0
RUTA_M = 500.0
TONING_M = 200.0
BRUS_AMPLITUD_M = 2.0
BRUS_STEG_M = 250.0
ANTAL_YTTRE_SANKOR = 120
FRO_OMGIVNING = vs.FRO + 1

BUFFERTAR_M = (100, 500, 1500)
LOSARE = {"statisk": "vatten.statisk_fyllning", "dynamik": "vatten.dynamik"}

# Världens utsträckning relativt områdets sydvästra hörn (m), i hela 500 m-rutor.
X_MIN = -math.ceil(OMGIVNING_M / RUTA_M) * RUTA_M
X_MAX = math.ceil((vs.SIDA_M + OMGIVNING_M) / RUTA_M) * RUTA_M


def varianter() -> dict[str, tuple[float, float, float, float]]:
    """Fokus (x0, y0, x1, y1) relativt områdets sydvästra hörn per variant."""
    s = vs.SIDA_M
    ut: dict[str, tuple[float, float, float, float]] = {"0": (0.0, 0.0, s, s)}
    for b in BUFFERTAR_M:
        ut[f"runt{b}"] = (-b, -b, s + b, s + b)
        ut[f"upp{b}"] = (-b, 0.0, s, s + b)
    return ut


class Omgivning:
    """Det som läggs till utanför området: brus och sänkor, tonade mot områdets kant."""

    def __init__(self, fro: int = FRO_OMGIVNING) -> None:
        rng = np.random.default_rng(fro)
        n = int(round((X_MAX - X_MIN) / BRUS_STEG_M)) + 1
        self.brus = rng.normal(0.0, 1.0, size=(n, n))
        sankor: list[tuple[float, float, float, float]] = []
        while len(sankor) < ANTAL_YTTRE_SANKOR:
            x, y = (float(t) for t in rng.uniform(X_MIN + 20.0, X_MAX - 20.0, size=2))
            if avstand_utanfor(np.array(x), np.array(y)) < TONING_M:
                continue
            sankor.append((x, y, float(rng.uniform(0.3, 2.0)), float(rng.uniform(8.0, 50.0))))
        self.sankor = tuple(sankor)

    def z(self, x: NDArray[np.float64], y: NDArray[np.float64]) -> NDArray[np.float64]:
        from scipy.ndimage import map_coordinates

        ton = np.clip(avstand_utanfor(x, y) / TONING_M, 0.0, 1.0)
        n = self.brus.shape[0]
        rad = (X_MAX - y) / (X_MAX - X_MIN) * (n - 1)
        kol = (x - X_MIN) / (X_MAX - X_MIN) * (n - 1)
        b = map_coordinates(self.brus, [rad.ravel(), kol.ravel()], order=3, mode="nearest")
        z = BRUS_AMPLITUD_M * b.reshape(x.shape)
        for sx, sy, djup, r in self.sankor:
            if np.min(np.abs(x - sx)) > 3 * r or np.min(np.abs(y - sy)) > 3 * r:
                continue
            z = z - djup * np.exp(-((((x - sx) ** 2 + (y - sy) ** 2) / r**2) ** 2))
        return np.asarray(ton * z, dtype=np.float64)


def avstand_utanfor(x: NDArray[np.float64], y: NDArray[np.float64]) -> NDArray[np.float64]:
    """Avstånd (m) från områdets kant för punkter utanför området, 0 inne i det."""
    dx = np.maximum(np.maximum(-x, x - vs.SIDA_M), 0.0)
    dy = np.maximum(np.maximum(-y, y - vs.SIDA_M), 0.0)
    return np.asarray(np.hypot(dx, dy), dtype=np.float64)


def terrang(
    v: vs.Varld, omg: Omgivning, x: NDArray[np.float64], y: NDArray[np.float64]
) -> NDArray[np.float32]:
    """Markhöjd (RH 2000): områdets terräng (`verklig_storlek`) plus omgivningens tillägg."""
    z = vs.terrang_z(v, x, y).astype(np.float64) + omg.z(x, y)
    return np.asarray(z, dtype=np.float32)


def bygg_k1_mosaik(v: vs.Varld, omg: Omgivning, ut: Path, skriv: Any = print) -> list[str]:
    from markmodell.byggnadsregister import ByggnadsKandidat
    from markmodell.hinder_oppningar import GRAS, HARDGJORT, SKOG
    from markmodell.pipeline import bygg_markmodell_ruta
    from markmodell.rutnat import Ruta

    ut.mkdir(parents=True, exist_ok=True)
    steg = np.arange(X_MIN, X_MAX, RUTA_M)
    namn: list[str] = []
    for ry in steg:
        for rx in steg:
            ruta = Ruta(vs.E0_M + rx, vs.N0_M + ry, RUTA_M, 0.0, vs.UPPLOSNING_M)
            e, n = ruta.cell_centra_en()
            ee, nn = np.meshgrid(e, n)
            x, y = ee - vs.E0_M, nn - vs.N0_M
            del ee, nn
            z = terrang(v, omg, x, y)
            inne = (x >= 0.0) & (x < vs.SIDA_M) & (y >= 0.0) & (y < vs.SIDA_M)
            gata = vs._gatumask(x, y) & inne
            skog = vs._ellipsmask(v, x, y, ("barrskog", "adellov")) & inne
            markslag = np.where(gata, HARDGJORT, np.where(skog, SKOG, GRAS)).astype(np.uint8)
            veg = np.where(skog, 18.0 + 4.0 * np.sin(x / 23.0) * np.cos(y / 17.0), 0.0).astype(
                np.float32
            )
            hus = [
                (i, h)
                for i, h in enumerate(v.hus)
                if h[1] > rx and h[0] < rx + RUTA_M and h[3] > ry and h[2] < ry + RUTA_M
            ]
            kandidater = [
                ByggnadsKandidat(
                    polygon=(
                        (vs.E0_M + x0, vs.N0_M + y0),
                        (vs.E0_M + x1, vs.N0_M + y0),
                        (vs.E0_M + x1, vs.N0_M + y1),
                        (vs.E0_M + x0, vs.N0_M + y1),
                    ),
                    kalla=KALLA,
                    kalla_id=f"hus_{i:04d}",
                    hojd_m=hojd,
                )
                for i, (x0, x1, y0, y1, hojd) in hus
            ]
            res = bygg_markmodell_ruta(
                ruta,
                ut,
                grund_z=z,
                markslag_grund=markslag,
                byggnadskandidater=kandidater,
                byggnadshojd_fran_laser=False,
                vegetation_hojd_m=veg if bool(skog.any()) else None,
                vegetation_upplosning_m=vs.UPPLOSNING_M,
                kodversion=KODVERSION,
                start_tid=vs.START_TID,
            )
            namn.append(Path(res.katalog).name)
        skriv(f"  rad y={ry:+.0f} m klar ({len(namn)} rutor)")
    return namn


def geografins_tillrinning(v: vs.Varld, omg: Omgivning, cell_m: float = 10.0) -> dict[str, Any]:
    """Tillrinningsområdet uppströms området med geografins egen funktion, på hela världen.

    Samma mått som `geografi.mappa._tillrinning_for_kärna`: avståndet från områdets kant till
    tillrinningsområdets yttersta cell per sida, och om det når världens kant (`nar_kanten`).
    """
    from geografi.tillrinning import tillrinning_uppstroms

    n = int(round((X_MAX - X_MIN) / cell_m))
    c = X_MIN + (np.arange(n) + 0.5) * cell_m
    x, y = np.meshgrid(c, c[::-1])
    z = terrang(v, omg, x, y).astype(np.float64)
    karna = (x >= 0.0) & (x < vs.SIDA_M) & (y >= 0.0) & (y < vs.SIDA_M)
    t0 = time.perf_counter()
    t = tillrinning_uppstroms(z, karna)
    rr, cc = np.nonzero(t.maske)
    ut_vast = max(0.0, 0.0 - (X_MIN + cc.min() * cell_m))
    ut_ost = max(0.0, (X_MIN + (cc.max() + 1) * cell_m) - vs.SIDA_M)
    ut_nord = max(0.0, (X_MAX - rr.min() * cell_m) - vs.SIDA_M)
    ut_syd = max(0.0, 0.0 - (X_MAX - (rr.max() + 1) * cell_m))
    utanfor = t.maske & ~karna
    return {
        "cell_m": cell_m,
        "funktion": "geografi.tillrinning.tillrinning_uppstroms",
        "krav_buffert_m": round(max(ut_vast, ut_ost, ut_nord, ut_syd), 1),
        "krav_per_sida_m": {
            "vast": round(ut_vast, 1),
            "ost": round(ut_ost, 1),
            "nord": round(ut_nord, 1),
            "syd": round(ut_syd, 1),
        },
        "nar_kanten": t.nar_kanten,
        "yta_utanfor_omradet_m2": round(float(utanfor.sum()) * cell_m * cell_m, 1),
        "yta_utanfor_inom_m2": {
            f"{b}": round(
                float((utanfor & (avstand_utanfor(x, y) <= b)).sum()) * cell_m * cell_m, 1
            )
            for b in BUFFERTAR_M
        },
        "tid_s": round(time.perf_counter() - t0, 1),
        "anmarkning": (
            "Geografierna räknar detta på 2 m-celler (tillrinning_cell_m); här 10 m. "
            "Mappningen sparar bara största värdet (krav_buffert_m), inte per sida."
        ),
    }


def skriv_fragor(ut: Path, k1: Path) -> dict[str, str]:
    from kommuner.konfig import las_kommun
    from kommuner.projekt import _skyfall_parametrar

    par_v, regn_text = _skyfall_parametrar(las_kommun(vs.KOMMUN))
    fdir = ut / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    bas = vs._rel(fdir, k1)
    filer: dict[str, str] = {}
    for kort, losare in LOSARE.items():
        for var, (x0, y0, x1, y1) in varianter().items():
            fok = (
                f"[{vs.E0_M + x0:.1f}, {vs.N0_M + y0:.1f}, "
                f"{vs.E0_M + x1:.1f}, {vs.N0_M + y1:.1f}]"
            )
            fall = f"{kort}_{var}"
            text = "\n".join(
                [
                    f"# Mätfall tillrinning (bench/tillrinning), {losare}, buffert {var}.",
                    f"# PÅHITTAT område, förval från data/kommuner/{vs.KOMMUN}.toml. Regn: {regn_text}.",
                    'kontrakt = "K20/v1"',
                    f'fraga_id = "bench-tillrinning-{fall.replace("_", "-")}"',
                    f'beskrivning = "Mätfall tillrinning: {losare}, buffert {var} (påhittat)."',
                    "",
                    "[scenarier.bas]",
                    f'bas = "{bas}"',
                    "",
                    "[[analyser]]",
                    f'id = "{kort}"',
                    f'losare = "{losare}"',
                    f"fokus = {fok}",
                    f"parametrar = {{ {par_v} }}",
                    "",
                ]
            )
            fil = fdir / f"{fall}.toml"
            fil.write_text(text, encoding="utf-8")
            filer[fall] = str(fil.relative_to(ut))
    return filer


def generera(ut: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    if ut.exists():
        shutil.rmtree(ut)
    ut.mkdir(parents=True)
    v = vs.skapa_varld(vs.FRO)
    omg = Omgivning()
    print(f"Bygger K1-mosaiken {X_MIN:.0f}..{X_MAX:.0f} m ...", flush=True)
    rutor = bygg_k1_mosaik(v, omg, ut / "k1")
    t_k1 = time.perf_counter() - t0
    print("Räknar geografins tillrinningsområde ...", flush=True)
    tr = geografins_tillrinning(v, omg)
    fragor = skriv_fragor(ut, ut / "k1")
    meta: dict[str, Any] = {
        "kodversion": KODVERSION,
        "fro_omrade": vs.FRO,
        "fro_omgivning": FRO_OMGIVNING,
        "omrade_m": [vs.SIDA_M, vs.SIDA_M],
        "omrade_celler": int(round(vs.SIDA_M / vs.UPPLOSNING_M)) ** 2,
        "e0_m": vs.E0_M,
        "n0_m": vs.N0_M,
        "varld_relativt_omradet_m": [X_MIN, X_MIN, X_MAX, X_MAX],
        "rutor": len(rutor),
        "ruta_m": RUTA_M,
        "omgivning": {
            "lutning": "stiger 4 promille mot norr och 2 promille mot väster (uppströms: N och V)",
            "brus_amplitud_m": BRUS_AMPLITUD_M,
            "brus_steg_m": BRUS_STEG_M,
            "sankor": ANTAL_YTTRE_SANKOR,
            "toning_m": TONING_M,
            "markslag": "gräs, inga hus eller träd",
        },
        "varianter_fokus_relativt_m": {k: list(f) for k, f in varianter().items()},
        "geografins_tillrinning": tr,
        "fragor": fragor,
        "tid_k1_s": round(t_k1, 1),
        "tid_totalt_s": round(time.perf_counter() - t0, 1),
    }
    (ut / "varld.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return meta


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--ut", type=Path, default=HAR / "data")
    a = p.parse_args(argv)
    meta = generera(a.ut)
    json.dump(meta, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
