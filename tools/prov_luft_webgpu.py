#!/usr/bin/env python3
"""Prov: webbklientens vindberäkning (KL3/v1) i en riktig webbläsare mot serverns egen körning.

Bygger ett litet jobb, kör det i Chromium med WebGPU genom webbklientens egen drivare
(`webb/src/gpu/luftKlient.ts`), låter servern kontrollera uppladdningen (`tolka_falt`) och
jämför vindfältet med samma jobb kört med `luft.wgpu_lbm` (om ett grafikkort finns lokalt).

    python tools/prov_luft_webgpu.py [--skala 1] [--vaggmodell loglag]

Kräver: `npm ci` i `webb/` (esbuild) och Playwright med Chromium för Node. Utan lokalt
grafikkort för wgpu (sätt `FLODEN_WGPU_TILLAT_MJUKVARA=1` för mjukvaruadapter) görs bara
serverns kontroll av uppladdningen, inte jämförelsen.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from gemensamt.gpu import wgpu_tillganglig  # noqa: E402
from luft.geometri import voxelisera  # noqa: E402
from luft.klientfalt import Klientfaltlager, jobb_till_bytes, vindfalt_fran_klient  # noqa: E402
from luft.lbm import LbmParametrar  # noqa: E402
from luft.typer import Inflode  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--skala", type=int, default=1, help="Förstorar rutnätet (1 = 19×14×7 celler)")
    ap.add_argument("--vaggmodell", default="loglag", choices=["ingen", "loglag"])
    arg = ap.parse_args()

    s = arg.skala
    hojd = np.zeros((12 * s, 10 * s))
    hojd[4 * s : 7 * s, 3 * s : 7 * s] = 12.0
    veg = np.zeros_like(hojd)
    veg[1 * s : 3 * s, 2 * s : 5 * s] = 8.0
    dx = 4.0 / s
    grid = voxelisera(
        hojd,
        dx_m=dx,
        hojd_doman_m=28.0,
        raster_dx_m=dx,
        raster_origo_x_m=0.0,
        raster_origo_y_m=40.0,
        buffert_uppstroms_m=12.0,
        buffert_nedstroms_m=24.0,
        buffert_sidor_m=8.0,
        vegetation_hojd_m=veg,
        lad_m2_m3=0.8,
    )
    infl = Inflode(5.0, 10.0, 0.5)
    param = LbmParametrar(
        upprampning_genomstromningar=0.5,
        medel_genomstromningar=0.5,
        vaggmodell=arg.vaggmodell,
        z0_vagg_m=0.5,
    )
    with tempfile.TemporaryDirectory() as tmp_s:
        tmp = Path(tmp_s)
        lager = Klientfaltlager(tmp / "lager")
        _, nyckel, jobb = vindfalt_fran_klient(lager, grid, infl, param)
        lager.spara_jobb(jobb, nyckel, {"projekt": ["prov"]})
        (tmp / "jobb.bin").write_bytes(jobb_till_bytes(jobb, nyckel))
        esbuild = REPO / "webb" / "node_modules" / ".bin" / "esbuild"
        if not esbuild.is_file():
            print("Saknar webb/node_modules (kör `npm ci` i webb/).", file=sys.stderr)
            return 2
        subprocess.run(
            [
                str(esbuild),
                str(REPO / "webb/src/gpu/luftKlient.ts"),
                "--bundle",
                "--format=esm",
                f"--outfile={tmp / 'luftKlient.js'}",
                "--log-level=warning",
            ],
            check=True,
        )
        ut = subprocess.run(
            [
                "node",
                str(REPO / "tools/prov_luft_webgpu.mjs"),
                str(tmp / "luftKlient.js"),
                str(REPO / "webb/src/gpu/shaders/luft_lbm_d3q19.wgsl"),
                str(tmp / "jobb.bin"),
                str(tmp / "falt.bin"),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        svar = json.loads(ut.stdout.strip().splitlines()[-1])
        print(f"Rutnät {grid.form}, {jobb.n_steg} steg. Webbläsaren: {svar}")
        if not svar["samma_karna"]:
            print("FEL: webbläsarens kontrollsumma för kärnan är inte serverns.", file=sys.stderr)
            return 1
        meta = lager.spara_falt(nyckel, (tmp / "falt.bin").read_bytes())
        print(
            f"Servern godkände uppladdningen: max Mach {meta['max_mach']:.4f}, "
            f"sha256 {meta['sha256'][:12]}"
        )
        falt, _, _ = vindfalt_fran_klient(lager, grid, infl, param)
        assert falt is not None
        if not wgpu_tillganglig():
            print("Inget lokalt grafikkort för wgpu: jämförelsen hoppas över.")
            return 0
        from luft.wgpu_lbm import kor_les_wgpu

        ref = kor_les_wgpu(grid, infl, param)

        def rel(a: np.ndarray, b: np.ndarray) -> float:
            return float(np.linalg.norm(a - b) / max(float(np.linalg.norm(a)), 1e-30))

        assert falt.u_std_m_s is not None and ref.u_std_m_s is not None
        d = {
            "u": rel(ref.u_m_s, falt.u_m_s),
            "u_std": rel(ref.u_std_m_s, falt.u_std_m_s),
            "nu_t": rel(ref.nu_t_m2_s, falt.nu_t_m2_s),
        }
        text = {k: f"{v:.2e}" for k, v in d.items()}
        print("Relativ skillnad webbläsare mot luft.wgpu_lbm:", text)
        if d["u"] > 1e-3:
            print("FEL: vindfälten skiljer sig mer än 1e-3.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
