# ruff: noqa: E501
"""CLI-verktyg för Etapp 4 (A5): dagsljusvalidering (VSC & direktsol) mot öppen Radiance (`rtrace`).

Funktioner:
1. Exporterar en eller flera K1 v2-rutor (mark + 3D-byggnader + takhöjd i EPSG:3011 / RH 2000)
   till giltig Radiance `.rad`-geometri med ren lokal koordinatförskjutning för float32-precision
   samt CIE mulen himmel (`sky_vsc.rad` + `cie_overcast.cal` + `sky_vsc_gensky.rad`) och
   direktsol-strålfiler för 20 mars & 21 juni.
2. Kör Flodens verkliga dagsljuslösare (`dagsljus.floden_losare._vsc_pa_falt` och
   `dagsljus.horisont.horisont_riktning_ruta` + `SoltimmarAckumulator`) på exakt samma
   fasad- och markpunkter (>= 200 punkter).
3. Detekterar automatiskt om `oconv` + `rtrace` finns i `PATH` eller via körbar Docker-image.
   - Finns `rtrace`: kör skarp jämförelse och utvärderar mot Joels låsta A13-gränser (2026-11-29).
   - Saknas `rtrace` lokalt: verifierar `.rad`-exporten, samplingen och Flodens resultat
     deterministiskt, exporterar färdiga körkommandon samt markerar ärligt
     `"jamford_mot_radiance": false` tills skarp `rtrace`-körning genomförts.
   - Stöder även `--extern-rtrace-json` för att mata in `rtrace`-utdata från en extern körning.

Exempel:
    PYTHONPATH=src:. python tools/validera_radiance.py \\
        --geografi-rot /sökväg/data/lokal/geo --geografi goteborg-test \\
        --egen-ruta mm_-210000_6413500 \\
        --grannrutor mm_-210000_6414000 mm_-210500_6413500 mm_-210500_6414000 \\
        --ut-katalog /tmp/radiance_haga \\
        --ut-json utdata/e4_radiance_haga.json --ut-md utdata/e4_radiance_haga.md
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from benchmark.format import maskininfo, skapa_dokument
from dagsljus.floden_losare import STANDARD_K_SOLTIMMAR, _vsc_pa_falt
from dagsljus.horisont import horisont_riktning_ruta, riktningar_rad
from dagsljus.matt import (
    N_HORISONTELL_OSKYMD,
    VSC_OSKYMD,
    SoltimmarAckumulator,
    svf_fran_horisont,
)
from dagsljus.ruta import bygg_mosaik, fonster_koordinater, mitt_3011
from dagsljus.solposition import dygnsfonster_utc, lat_lon_fran_3011, solposition
from gemensamt.hash import sha256_fil
from gemensamt.manifest import hamta_kodversion
from karna.geometri import GeometriFel, fasadpunkter, las_markslag, las_terrang
from karna.geometri.lasa import alla_byggnader
from karna.paverkan import dagsljus_paverkansradie_m
from markmodell.byggnadsregister import ByggnadsPost, Ring
from sankgraf.typer import MARKSLAG_BYGGNAD

# Ersatt som gällande gräns 2026-12-04, se docs/BESLUT.md ("Mål och gränser"); talen här är oförändrade.
# Joels förhandsbestämda godkännandegränser (A13, godkända 2026-11-29, docs/VALIDERING.md).
# Får inte ändras av agenter för att få ett test eller en körning att gå igenom.
A13_DAGSLJUS_GRANSER: dict[str, Any] = {
    "vsc_min_punkter": 200,
    "vsc_max_mae_procentenheter": 1.5,
    "vsc_max_p95_procentenheter": 3.5,
    "vsc_max_abs_bias_procentenheter": 1.0,
    "sol_datum": ("2026-03-20", "2026-06-21"),
    "sol_max_mae_h": 0.25,
    "sol_max_p95_h": 0.50,
}

STANDARD_RADIANCE_DOCKER_IMAGE = "ladybugtools/radiance:latest"
RADIANCE_SKY_AVSTAND_TROSKEL_M = 1e6
"""I Radiance `rtrace -oL` returnerar strålar mot oändlig himmel/miss ~1e10 m (FHUGE)."""

VSC_OSKYMD_PCT = 100.0 * VSC_OSKYMD
STANDARD_K_SVF = 64


def _sanitera_maskininfo(maskin: Mapping[str, Any]) -> dict[str, Any]:
    """Tar bort absoluta lokala arbetsmappssökvägar ur K37 `maskin` (A12-hygien)."""
    ut = dict(maskin)
    rust = ut.get("rust_karna")
    if isinstance(rust, Mapping):
        rust_ren = dict(rust)
        sokvag = rust_ren.get("sokvag")
        if isinstance(sokvag, str) and sokvag:
            rust_ren["sokvag"] = Path(sokvag).name
        ut["rust_karna"] = rust_ren
    return ut


def _sanitera_radiance_info(rad_info: Mapping[str, Any]) -> dict[str, Any]:
    """Tar bort absoluta lokala binärsökvägar ur K37 `radiance_detektering` (A12-hygien)."""
    ut = dict(rad_info)
    for nyckel in ("oconv", "rtrace", "gensky"):
        val = ut.get(nyckel)
        if isinstance(val, str) and val and not val.startswith("docker:"):
            ut[nyckel] = Path(val).name
    ut.pop("raypath", None)
    return ut


def _rent_tal(varde: float | int | None) -> float | None:
    if varde is None:
        return None
    f = float(varde)
    return f if math.isfinite(f) else None


def _losa_geografi_rutor_radiance(
    geografi_rot: Path,
    geografi_id: str,
    *,
    version: str | None = None,
    egen_ruta_namn: str,
    grannrutor_namn: Sequence[str] = (),
) -> tuple[Path, list[Path], str]:
    """Läser K1 v2-rutkataloger skrivskyddat ur en lokal geografi."""
    geo_mapp = geografi_rot / geografi_id
    if not geo_mapp.is_dir():
        raise FileNotFoundError(f"Geografimappen saknas: {geo_mapp}")
    if version is None:
        versioner = sorted(
            (p.name for p in geo_mapp.iterdir() if p.is_dir() and p.name.startswith("v")),
            key=lambda s: int(s[1:]) if s[1:].isdigit() else -1,
        )
        if not versioner:
            raise FileNotFoundError(f"Inga versioner hittades i {geo_mapp}")
        vald_ver = versioner[-1]
    else:
        vald_ver = version
    manifest_fil = geo_mapp / vald_ver / "manifest.json"
    if not manifest_fil.is_file():
        raise FileNotFoundError(f"Geografimanifest saknas: {manifest_fil}")
    manifest = json.loads(manifest_fil.read_text(encoding="utf-8"))
    k1_sha = str(manifest["lager"]["k1_rutnat"]["sha256"])
    k1_rot = geografi_rot / "_lager" / k1_sha
    egen = k1_rot / egen_ruta_namn
    if not egen.is_dir():
        raise FileNotFoundError(f"Egen K1-ruta saknas: {egen}")
    grannar: list[Path] = []
    for gn in grannrutor_namn:
        if gn == egen_ruta_namn:
            continue
        p = k1_rot / gn
        if not p.is_dir():
            raise FileNotFoundError(f"Grannruta saknas: {p}")
        grannar.append(p)
    return egen, grannar, f"{geografi_id}@{vald_ver}"


# --------------------------------------------------------------------------- .rad-geometriexport


def _sammanfoga_ring_med_hal(yttre: Ring, hal: Sequence[Ring]) -> list[tuple[float, float]]:
    """Slår samman en moturs yttre ring med medurs hålringar via standard Radiance-bryggsnitt.

    Varje hål kopplas in genom en nolbreddsbrygga mellan hålets högraste hörn och närmaste
    hörn på aktuell ytterring, vilket bevarar exakt signerad area (`area(yttre) - sum(area(hal))`)
    och ger en giltig enkel Radiance-`polygon`.
    """
    ring = list(yttre)
    if not hal:
        return ring

    # Ordna hål efter fallande max-x så inre bryggor inte korsar senare hål i enkla gårdskvarter.
    ordnade_hal = sorted(
        (list(h) for h in hal if len(h) >= 3),
        key=lambda h: max(p[0] for p in h),
        reverse=True,
    )
    for h_ring in ordnade_hal:
        h_idx = max(range(len(h_ring)), key=lambda i: (h_ring[i][0], h_ring[i][1]))
        hx, hy = h_ring[h_idx]
        # Välj närmaste hörn på ytterringen med x >= hx om möjligt, annars absolut närmaste hörn.
        kandidater = [i for i, (ox, _) in enumerate(ring) if ox >= hx - 1e-9]
        if not kandidater:
            kandidater = list(range(len(ring)))
        o_idx = min(kandidater, key=lambda i: (ring[i][0] - hx) ** 2 + (ring[i][1] - hy) ** 2)
        roterat_hal = h_ring[h_idx:] + h_ring[:h_idx] + [h_ring[h_idx]]
        ring = ring[: o_idx + 1] + roterat_hal + [ring[o_idx]] + ring[o_idx + 1 :]
    return ring


def _skriv_polygon_rad(
    material: str,
    namn: str,
    punkter: Sequence[tuple[float, float, float]],
) -> str:
    rader = [f"{material} polygon {namn}", "0", "0", str(len(punkter) * 3)]
    for x, y, z in punkter:
        rader.append(f"  {x:.4f} {y:.4f} {z:.4f}")
    rader.append("")
    return "\n".join(rader)


def skapa_cie_overcast_sky_filer(ut_mapp: Path) -> dict[str, Path]:
    """Skriver giltiga Radiance CIE mulen himmel-filer för VSC (`sky_vsc.rad` + `cie_overcast.cal` + `sky_vsc_gensky.rad`)."""
    ut_mapp.mkdir(parents=True, exist_ok=True)
    cal_fil = ut_mapp / "cie_overcast.cal"
    cal_fil.write_text(
        "{ CIE Standard Overcast Sky med zenitluminans 1.0: L(Dz) = (1 + 2*max(Dz,0))/3 }\n"
        "{ Oskymd horisontell irradians: E_h0 = 7*pi/9 = 2.443460952792061 }\n"
        "cie_overcast_lum = if(Dz, (1 + 2*Dz)/3, 0);\n",
        encoding="utf-8",
    )

    sky_fil = ut_mapp / "sky_vsc.rad"
    sky_fil.write_text(
        "# CIE Standard Overcast Sky för VSC (BRE-definition: Lz = 1, E_h0 = 7*pi/9)\n"
        "# Motsvarar exakt `gensky 3 21 12 -c` normerad till zenitluminans 1.\n"
        "void brightfunc skyfunc\n"
        "2 cie_overcast_lum cie_overcast.cal\n"
        "0\n"
        "0\n\n"
        "skyfunc glow sky_glow\n"
        "0\n"
        "0\n"
        "4 1.0 1.0 1.0 0\n\n"
        "sky_glow source sky\n"
        "0\n"
        "0\n"
        "4 0 0 1 180\n",
        encoding="utf-8",
    )

    gensky_fil = ut_mapp / "sky_vsc_gensky.rad"
    gensky_fil.write_text(
        "# Alternativ CIE Overcast Sky via Radiance `gensky -c` (kräver gensky på PATH)\n"
        "!gensky 3 21 12 -c -B 1\n\n"
        "skyfunc glow sky_glow\n"
        "0\n"
        "0\n"
        "4 1.0 1.0 1.0 0\n\n"
        "sky_glow source sky\n"
        "0\n"
        "0\n"
        "4 0 0 1 180\n",
        encoding="utf-8",
    )

    svf_sky_fil = ut_mapp / "sky_svf.rad"
    svf_sky_fil.write_text(
        "# Homogen himmel för SVF (L = 1 över hela hemisfären => oskymd E_h0 = pi)\n"
        "void glow sky_uni\n"
        "0\n"
        "0\n"
        "4 1.0 1.0 1.0 0\n\n"
        "sky_uni source sky\n"
        "0\n"
        "0\n"
        "4 0 0 1 180\n",
        encoding="utf-8",
    )
    return {
        "cie_overcast_cal": cal_fil,
        "sky_vsc_rad": sky_fil,
        "sky_vsc_gensky_rad": gensky_fil,
        "sky_svf_rad": svf_sky_fil,
    }


def _bygg_axel_index(
    langd: int,
    steg: int,
    *,
    fin_a: int | None = None,
    fin_b: int | None = None,
    grann_steg: int | None = None,
) -> list[int]:
    """Bygger strikt växande 1D-index (vattentätt tensornät) med fint steg i `[fin_a, fin_b]`."""
    if grann_steg is None or grann_steg <= steg or fin_a is None or fin_b is None:
        idx = list(range(0, langd, steg))
        if idx[-1] != langd - 1:
            idx.append(langd - 1)
        return idx
    fa = max(0, min(langd - 1, fin_a))
    fb = max(fa, min(langd - 1, fin_b))
    punkter: set[int] = {0, langd - 1}
    for i in range(0, fa, grann_steg):
        punkter.add(i)
    for i in range(fa, fb + 1, steg):
        punkter.add(i)
    for i in range(fb, langd, grann_steg):
        punkter.add(i)
    return sorted(punkter)


def exportera_k1_till_radiance(
    egen_ruta: Path,
    *,
    grannar: Sequence[Path] = (),
    ut_mapp: Path,
    mark_steg_m: float = 1.0,
    grann_mark_steg_m: float | None = None,
    reflektans: float = 0.0,
    radie_m: float | None = None,
) -> dict[str, Any]:
    """Exporterar K1 v2-rutor (mark + byggnader + takhöjd i EPSG:3011) till giltig Radiance `.rad`-geometri.

    Använder ren lokal koordinatförskjutning `(origin_e_m, origin_n_m, origin_z_m)` så att alla
    vertex ligger nära origo för full float32-precision i Radiance `oconv`/`rtrace`.
    """
    if not (math.isfinite(mark_steg_m) and mark_steg_m > 0.0):
        raise ValueError(f"mark_steg_m måste vara > 0, fick {mark_steg_m!r}.")
    if grann_mark_steg_m is not None and not (
        math.isfinite(grann_mark_steg_m) and grann_mark_steg_m > 0.0
    ):
        raise ValueError(f"grann_mark_steg_m måste vara > 0, fick {grann_mark_steg_m!r}.")
    if not (math.isfinite(reflektans) and 0.0 <= reflektans <= 1.0):
        raise ValueError(f"reflektans måste ligga i [0, 1], fick {reflektans!r}.")

    ut_mapp.mkdir(parents=True, exist_ok=True)
    alla_rutor = [egen_ruta, *grannar]

    # Läs terräng för alla rutor och bestäm gemensamt rutnät.
    terranger: list[tuple[NDArray[np.float32], Any]] = [las_terrang(r) for r in alla_rutor]
    px = float(terranger[0][1].pixelstorlek_x)
    x_min = min(float(g.x_min) for _, g in terranger)
    x_max = max(float(g.x_max) for _, g in terranger)
    y_min = min(float(g.y_min) for _, g in terranger)
    y_max = max(float(g.y_max) for _, g in terranger)

    bredd = int(round((x_max - x_min) / px))
    hojd = int(round((y_max - y_min) / px))
    t_mosaik = np.full((hojd, bredd), np.nan, dtype=np.float64)
    for arr, g in terranger:
        c0 = int(round((float(g.x_min) - x_min) / px))
        r0 = int(round((y_max - float(g.y_max)) / px))
        t_mosaik[r0 : r0 + arr.shape[0], c0 : c0 + arr.shape[1]] = arr

    # Lokal koordinatförskjutning för float32-precision (Z behåller RH 2000-skala ~0-250 m).
    origin_e = float(x_min)
    origin_n = float(y_min)
    origin_z = 0.0

    # Hämta deduplicerade byggnader (och begränsa valfritt till radie kring egen ruta).
    egen_geo = terranger[0][1]
    bygg_karta = alla_byggnader(alla_rutor)
    byggnader: list[ByggnadsPost] = []
    for bid in sorted(bygg_karta):
        b = bygg_karta[bid]
        if radie_m is not None:
            xs = [p[0] for p in b.polygon]
            ys = [p[1] for p in b.polygon]
            if (
                max(xs) < float(egen_geo.x_min) - radie_m
                or min(xs) > float(egen_geo.x_max) + radie_m
                or max(ys) < float(egen_geo.y_min) - radie_m
                or min(ys) > float(egen_geo.y_max) + radie_m
            ):
                continue
        byggnader.append(b)

    scen_fil = ut_mapp / "scen.rad"
    steg = max(1, int(round(mark_steg_m / px)))
    n_mark_poly = 0
    n_vagg_poly = 0
    n_tak_poly = 0
    n_bygg_exporterade = 0
    n_bygg_med_hal = 0

    # Skriv strömmande direkt till disk för låg RAM-förbrukning även vid 1 m terrängnät.
    grann_steg = (
        max(steg, int(round(grann_mark_steg_m / px))) if grann_mark_steg_m is not None else None
    )
    marg_px = int(round(24.0 / px))
    egen_r0 = int(round((y_max - float(egen_geo.y_max)) / px))
    egen_r1 = int(round((y_max - float(egen_geo.y_min)) / px)) - 1
    egen_c0 = int(round((float(egen_geo.x_min) - x_min) / px))
    egen_c1 = int(round((float(egen_geo.x_max) - x_min) / px)) - 1
    r_idx = _bygg_axel_index(
        hojd,
        steg,
        fin_a=egen_r0 - marg_px,
        fin_b=egen_r1 + marg_px,
        grann_steg=grann_steg,
    )
    c_idx = _bygg_axel_index(
        bredd,
        steg,
        fin_a=egen_c0 - marg_px,
        fin_b=egen_c1 + marg_px,
        grann_steg=grann_steg,
    )

    with scen_fil.open("w", encoding="utf-8") as fh:
        fh.write(
            "\n".join(
                [
                    "# Floden K1 v2 -> Radiance (.rad) geometriexport (Etapp 4 A5)",
                    f"# EPSG:3011 (SWEREF 99 18 00), höjd RH 2000. Lokal förskjutning: "
                    f"origin_e={origin_e:.3f}, origin_n={origin_n:.3f}, origin_z={origin_z:.3f}",
                    f"# K1-rutor: {', '.join(r.name for r in alla_rutor)}",
                    f"# Direktljusreflektans={reflektans:.4f} (0.0 = rent direkt himmelsljus/sol utan interreflektion)",
                    "",
                    "void plastic mark_mat",
                    "0",
                    "0",
                    f"5 {reflektans:.4f} {reflektans:.4f} {reflektans:.4f} 0.0000 0.0000",
                    "",
                    "void plastic byggnad_mat",
                    "0",
                    "0",
                    f"5 {reflektans:.4f} {reflektans:.4f} {reflektans:.4f} 0.0000 0.0000",
                    "",
                ]
            )
            + "\n"
        )

        # 1. Terrängtrianglar (CCW i XY -> uppåtriktad +Z-normal).
        for ir in range(len(r_idx) - 1):
            r0, r1 = r_idx[ir], r_idx[ir + 1]
            y_n = (y_max - (r0 + 0.5) * px) - origin_n
            y_s = (y_max - (r1 + 0.5) * px) - origin_n
            rad_buf: list[str] = []
            for ic in range(len(c_idx) - 1):
                c0, c1 = c_idx[ic], c_idx[ic + 1]
                z_nw = float(t_mosaik[r0, c0])
                z_ne = float(t_mosaik[r0, c1])
                z_sw = float(t_mosaik[r1, c0])
                z_se = float(t_mosaik[r1, c1])
                if not (
                    math.isfinite(z_nw)
                    and math.isfinite(z_ne)
                    and math.isfinite(z_sw)
                    and math.isfinite(z_se)
                ):
                    continue
                x_w = (x_min + (c0 + 0.5) * px) - origin_e
                x_e = (x_min + (c1 + 0.5) * px) - origin_e
                p_sw = (x_w, y_s, z_sw - origin_z)
                p_se = (x_e, y_s, z_se - origin_z)
                p_ne = (x_e, y_n, z_ne - origin_z)
                p_nw = (x_w, y_n, z_nw - origin_z)
                rad_buf.append(_skriv_polygon_rad("mark_mat", f"mark_{ir}_{ic}_a", (p_sw, p_se, p_ne)))
                rad_buf.append(_skriv_polygon_rad("mark_mat", f"mark_{ir}_{ic}_b", (p_sw, p_ne, p_nw)))
                n_mark_poly += 2
            if rad_buf:
                fh.write("\n".join(rad_buf) + "\n")

        # 2. Byggnader: väggquads (yttre ring + hål) + platt takpolygon vid takhojd_rh2000.
        for b_idx, b in enumerate(byggnader):
            z_tak = float(b.takhojd_rh2000) - origin_z
            z_bot = float(b.markhojd_rh2000) - 2.0 - origin_z
            if not (math.isfinite(z_tak) and math.isfinite(z_bot)) or z_tak <= z_bot + 1e-4:
                continue
            bid_ren = b.byggnad_id.replace(" ", "_")
            ringar: list[Ring] = [b.polygon, *b.hal]
            bygg_buf: list[str] = []
            for r_nr, ring in enumerate(ringar):
                m_len = len(ring)
                for k in range(m_len):
                    x0, y0 = ring[k]
                    x1, y1 = ring[(k + 1) % m_len]
                    if math.hypot(x1 - x0, y1 - y0) < 1e-5:
                        continue
                    lx0, ly0 = x0 - origin_e, y0 - origin_n
                    lx1, ly1 = x1 - origin_e, y1 - origin_n
                    # Utåtriktad normal för CCW ytterring / CW hålring.
                    bygg_buf.append(
                        _skriv_polygon_rad(
                            "byggnad_mat",
                            f"vagg_{bid_ren}_{b_idx}_r{r_nr}_e{k}",
                            (
                                (lx0, ly0, z_bot),
                                (lx1, ly1, z_bot),
                                (lx1, ly1, z_tak),
                                (lx0, ly0, z_tak),
                            ),
                        )
                    )
                    n_vagg_poly += 1

            tak_ring = _sammanfoga_ring_med_hal(b.polygon, b.hal)
            if b.hal:
                n_bygg_med_hal += 1
            tak_pts = [(x - origin_e, y - origin_n, z_tak) for x, y in tak_ring]
            bygg_buf.append(_skriv_polygon_rad("byggnad_mat", f"tak_{bid_ren}_{b_idx}", tak_pts))
            fh.write("\n".join(bygg_buf) + "\n")
            n_tak_poly += 1
            n_bygg_exporterade += 1

    sky_filer = skapa_cie_overcast_sky_filer(ut_mapp)
    validering = validera_rad_fil(scen_fil)

    return {
        "scen_rad": scen_fil,
        "sky_filer": sky_filer,
        "origin_3011_m": {
            "e_m": origin_e,
            "n_m": origin_n,
            "z_m": origin_z,
        },
        "mark_steg_m": float(steg * px),
        "reflektans": float(reflektans),
        "antal_byggnader": n_bygg_exporterade,
        "antal_byggnader_med_hal": n_bygg_med_hal,
        "antal_markpolygoner": n_mark_poly,
        "antal_vaggpolygoner": n_vagg_poly,
        "antal_takpolygoner": n_tak_poly,
        "rad_validering": validering,
        "scen_rad_sha256": sha256_fil(scen_fil),
    }


def _rad_token_strom(rad_fil: Path) -> Any:
    """Strömmande token-generator över en `.rad`-fil i O(1) RAM."""
    with rad_fil.open("r", encoding="utf-8") as fh:
        for rad in fh:
            rensad = rad.strip()
            if not rensad or rensad.startswith("#") or rensad.startswith("!"):
                continue
            yield from rensad.split()


def validera_rad_fil(rad_fil: Path) -> dict[str, Any]:
    """Deterministisk strömmande syntax- och koordinatkontroll av en Radiance `.rad`-fil."""
    it = _rad_token_strom(rad_fil)
    antal_material = 0
    antal_polygoner = 0
    antal_ovriga = 0
    min_x = min_y = min_z = math.inf
    max_x = max_y = max_z = -math.inf
    tok_nr = 0

    while True:
        _mod = next(it, None)
        if _mod is None:
            break
        typ = next(it, None)
        _id = next(it, None)
        if typ is None or _id is None:
            raise ValueError(f"Trunkerad Radiance-primitiv nära token {tok_nr} i {rad_fil}.")
        tok_nr += 3
        for arg_nr in range(3):
            antal_tok = next(it, None)
            if antal_tok is None:
                raise ValueError(f"Saknar argumentantal #{arg_nr} för {typ} {_id} i {rad_fil}.")
            antal = int(antal_tok)
            tok_nr += 1
            if antal < 0:
                raise ValueError(
                    f"Ogiltigt argumentantal {antal} för {typ} {_id} i {rad_fil}."
                )
            arg_vals: list[str] = []
            for _ in range(antal):
                v_tok = next(it, None)
                if v_tok is None:
                    raise ValueError(
                        f"Ogiltigt argumentantal {antal} för {typ} {_id} i {rad_fil}."
                    )
                arg_vals.append(v_tok)
            tok_nr += antal
            if arg_nr == 2:
                floats = [float(v) for v in arg_vals]
                if not all(math.isfinite(v) for v in floats):
                    raise ValueError(f"Icke-ändliga flyttal i {typ} {_id} i {rad_fil}.")
                if typ == "polygon":
                    if antal < 9 or antal % 3 != 0:
                        raise ValueError(
                            f"Radiance-polygon {_id} har {antal} koordinattal (kräver >=9 och delbart med 3)."
                        )
                    antal_polygoner += 1
                    for j in range(0, antal, 3):
                        x, y, z = floats[j], floats[j + 1], floats[j + 2]
                        if x < min_x:
                            min_x = x
                        if x > max_x:
                            max_x = x
                        if y < min_y:
                            min_y = y
                        if y > max_y:
                            max_y = y
                        if z < min_z:
                            min_z = z
                        if z > max_z:
                            max_z = z
                elif typ in ("plastic", "metal", "glass", "glow", "light", "brightfunc"):
                    antal_material += 1
                else:
                    antal_ovriga += 1

    max_abs_xy = (
        max(abs(min_x), abs(max_x), abs(min_y), abs(max_y))
        if antal_polygoner > 0
        else 0.0
    )
    return {
        "giltig": True,
        "antal_material": antal_material,
        "antal_polygoner": antal_polygoner,
        "antal_ovriga": antal_ovriga,
        "float32_saker_forskjutning": max_abs_xy < 100_000.0,
        "lokal_bbox_m": (
            {
                "x_min": round(min_x, 4),
                "x_max": round(max_x, 4),
                "y_min": round(min_y, 4),
                "y_max": round(max_y, 4),
                "z_min": round(min_z, 4),
                "z_max": round(max_z, 4),
            }
            if antal_polygoner > 0
            else None
        ),
    }


# --------------------------------------------------------------------------- Radiance-detektering & körning


def _radiance_subprocess_env(radiance_info: Mapping[str, Any]) -> dict[str, str]:
    """Bygger miljövariabler (inkl. `RAYPATH`) för lokal Radiance-körning."""
    env = dict(os.environ)
    rp = radiance_info.get("raypath")
    if isinstance(rp, str) and rp:
        bef = env.get("RAYPATH", "")
        delar = [p for p in (".", rp, bef) if p]
        env["RAYPATH"] = os.pathsep.join(dict.fromkeys(delar))
    return env


def detektera_radiance(
    *,
    docker_image: str = STANDARD_RADIANCE_DOCKER_IMAGE,
) -> dict[str, Any]:
    """Detekterar automatiskt om `oconv` + `rtrace` finns lokalt i PATH eller via körbar Docker."""
    oconv_path = shutil.which("oconv")
    rtrace_path = shutil.which("rtrace")
    gensky_path = shutil.which("gensky")

    if oconv_path and rtrace_path:
        raypath: str | None = None
        lib_kand = Path(rtrace_path).resolve().parent.parent / "lib"
        if (lib_kand / "rayinit.cal").is_file():
            raypath = str(lib_kand)
        rad_ver: str | None = None
        try:
            vp = subprocess.run(
                [rtrace_path, "-version"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if vp.returncode == 0 and vp.stdout.strip():
                rad_ver = vp.stdout.strip().splitlines()[0]
        except (OSError, subprocess.TimeoutExpired):
            pass
        return {
            "tillganglig": True,
            "lage": "lokal",
            "oconv": oconv_path,
            "rtrace": rtrace_path,
            "gensky": gensky_path,
            "radiance_version": rad_ver,
            "raypath": raypath,
            "docker_image": None,
            "skal": "Lokal Radiance (oconv + rtrace) hittad på PATH.",
        }

    docker_path = shutil.which("docker")
    if docker_path:
        try:
            info = subprocess.run(
                [docker_path, "info"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if info.returncode == 0:
                img_check = subprocess.run(
                    [docker_path, "image", "inspect", docker_image],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if img_check.returncode == 0:
                    return {
                        "tillganglig": True,
                        "lage": "docker",
                        "oconv": f"docker:{docker_image}:oconv",
                        "rtrace": f"docker:{docker_image}:rtrace",
                        "gensky": f"docker:{docker_image}:gensky",
                        "docker_image": docker_image,
                        "skal": f"Docker kör och lokal Radiance-image '{docker_image}' är redo.",
                    }
                return {
                    "tillganglig": False,
                    "lage": "saknas",
                    "oconv": oconv_path,
                    "rtrace": rtrace_path,
                    "gensky": gensky_path,
                    "docker_image": docker_image,
                    "skal": (
                        f"Docker kör, men Radiance-image '{docker_image}' är inte nedladdad lokalt "
                        f"(kör `docker pull {docker_image}`)."
                    ),
                }
            return {
                "tillganglig": False,
                "lage": "saknas",
                "oconv": oconv_path,
                "rtrace": rtrace_path,
                "gensky": gensky_path,
                "docker_image": docker_image,
                "skal": "varken lokal oconv/rtrace på PATH eller körande Docker-daemon.",
            }
        except (OSError, subprocess.TimeoutExpired):
            pass

    return {
        "tillganglig": False,
        "lage": "saknas",
        "oconv": oconv_path,
        "rtrace": rtrace_path,
        "gensky": gensky_path,
        "docker_image": docker_image,
        "skal": "oconv och rtrace saknas i PATH (och ingen körande Docker-daemon med Radiance).",
    }


def tolka_rtrace_vsc_utdata(
    utdata_text: str,
    *,
    e_h0: float = N_HORISONTELL_OSKYMD,
) -> NDArray[np.float64]:
    """Tolkar `rtrace -I -h -w` RGB-irradiansrader till VSC i procent (`100 * E_v / E_h0`)."""
    if not (math.isfinite(e_h0) and e_h0 > 0.0):
        raise ValueError(f"e_h0 måste vara > 0, fick {e_h0!r}.")
    varden: list[float] = []
    for rad_nr, rad in enumerate(utdata_text.splitlines(), start=1):
        rensad = rad.strip()
        if not rensad:
            continue
        delar = rensad.split()
        if len(delar) < 3:
            raise ValueError(f"Ogiltig rtrace VSC-rad {rad_nr}: förväntade 3 RGB-tal, fick {rad!r}.")
        r, g, b = float(delar[0]), float(delar[1]), float(delar[2])
        if not (math.isfinite(r) and math.isfinite(g) and math.isfinite(b)):
            raise ValueError(f"Icke-ändligt rtrace-värde på rad {rad_nr}: {rad!r}.")
        irradians = 0.265 * r + 0.670 * g + 0.065 * b
        varden.append(100.0 * irradians / e_h0)
    return np.asarray(varden, dtype=np.float64)


def tolka_rtrace_svf_utdata(utdata_text: str) -> NDArray[np.float64]:
    """Tolkar `rtrace -I -h -w` RGB-irradians under homogen himmel (`L=1`) till SVF (`E_h / pi`)."""
    varden: list[float] = []
    for rad_nr, rad in enumerate(utdata_text.splitlines(), start=1):
        rensad = rad.strip()
        if not rensad:
            continue
        delar = rensad.split()
        if len(delar) < 3:
            raise ValueError(f"Ogiltig rtrace SVF-rad {rad_nr}: förväntade 3 RGB-tal, fick {rad!r}.")
        r, g, b = float(delar[0]), float(delar[1]), float(delar[2])
        if not (math.isfinite(r) and math.isfinite(g) and math.isfinite(b)):
            raise ValueError(f"Icke-ändligt rtrace SVF-värde på rad {rad_nr}: {rad!r}.")
        irradians = 0.265 * r + 0.670 * g + 0.065 * b
        varden.append(irradians / math.pi)
    return np.asarray(varden, dtype=np.float64)


def tolka_rtrace_sol_utdata(
    utdata_text: str,
    *,
    n_punkter: int,
    n_steg_upp: int,
    steg_h: float,
    sky_avstand_troskel_m: float = RADIANCE_SKY_AVSTAND_TROSKEL_M,
) -> NDArray[np.float64]:
    """Tolkar `rtrace -h -w -oL` strållängder (radvis per punkt och solsteg) till soltimmar (h)."""
    if n_punkter < 0 or n_steg_upp < 0:
        raise ValueError("n_punkter och n_steg_upp måste vara >= 0.")
    if not (math.isfinite(steg_h) and steg_h > 0.0):
        raise ValueError(f"steg_h måste vara > 0, fick {steg_h!r}.")
    if n_punkter == 0 or n_steg_upp == 0:
        return np.zeros(n_punkter, dtype=np.float64)

    distanser: list[float] = []
    for rad_nr, rad in enumerate(utdata_text.splitlines(), start=1):
        rensad = rad.strip()
        if not rensad:
            continue
        val = float(rensad.split()[0])
        if not math.isfinite(val):
            raise ValueError(f"Icke-ändlig strållängd på rad {rad_nr}: {rad!r}.")
        distanser.append(val)

    forvantat = n_punkter * n_steg_upp
    if len(distanser) != forvantat:
        raise ValueError(
            f"rtrace -oL gav {len(distanser)} strållängder, förväntade {forvantat} "
            f"({n_punkter} punkter × {n_steg_upp} solsteg)."
        )
    mat = np.asarray(distanser, dtype=np.float64).reshape(n_punkter, n_steg_upp)
    fri_sikt = mat >= float(sky_avstand_troskel_m)
    return np.asarray(np.sum(fri_sikt, axis=1, dtype=np.int32) * float(steg_h), dtype=np.float64)


def _kor_radiance_kommando(
    kommando: Sequence[str],
    *,
    arbetskatalog: Path,
    radiance_info: Mapping[str, Any],
    stdin_text: str | None = None,
) -> str:
    """Kör `oconv`/`rtrace` lokalt eller i Docker med arbetskatalogen monterad som `/work`."""
    if radiance_info["lage"] == "lokal":
        proc = subprocess.run(
            list(kommando),
            cwd=str(arbetskatalog),
            env=_radiance_subprocess_env(radiance_info),
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )
    elif radiance_info["lage"] == "docker":
        docker_cmd = [
            "docker",
            "run",
            "--rm",
            "-i",
            "-v",
            f"{arbetskatalog.resolve()}:/work",
            "-w",
            "/work",
            str(radiance_info["docker_image"]),
            *kommando,
        ]
        proc = subprocess.run(
            docker_cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        raise RuntimeError("Radiance är inte tillgängligt lokalt.")

    if proc.returncode != 0:
        raise RuntimeError(
            f"Radiance-kommando misslyckades ({proc.returncode}): {' '.join(kommando)}\n"
            f"stderr: {proc.stderr.strip()}"
        )
    return proc.stdout


def kor_rtrace_skarpt(
    ut_mapp: Path,
    *,
    radiance_info: Mapping[str, Any],
    vsc_pts_fil: Path,
    sol_specar: Mapping[str, dict[str, Any]],
    svf_pts_fil: Path | None = None,
    ad: int = 2048,
    as_param: int = 512,
) -> dict[str, Any]:
    """Kör skarpt `oconv` + `rtrace` för VSC, direktsol och (valfritt) SVF i `ut_mapp`."""
    rad_env = _radiance_subprocess_env(radiance_info) if radiance_info["lage"] == "lokal" else None

    # 1. Octree för VSC (scen + CIE mulen himmel)
    vsc_oct = ut_mapp / "scen_vsc.oct"
    oct_data = subprocess.run(
        ["oconv", "sky_vsc.rad", "scen.rad"]
        if radiance_info["lage"] == "lokal"
        else [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{ut_mapp.resolve()}:/work",
            "-w",
            "/work",
            str(radiance_info["docker_image"]),
            "oconv",
            "sky_vsc.rad",
            "scen.rad",
        ],
        cwd=str(ut_mapp) if radiance_info["lage"] == "lokal" else None,
        env=rad_env,
        capture_output=True,
        check=False,
    )
    if oct_data.returncode != 0:
        raise RuntimeError(f"oconv misslyckades: {oct_data.stderr.decode('utf-8', errors='replace')}")
    vsc_oct.write_bytes(oct_data.stdout)

    # 2. VSC med rtrace -I -ab 1 (0 reflektans på ytor => exakt direkt himmelskomponent)
    vsc_in = vsc_pts_fil.read_text(encoding="utf-8")
    vsc_ut = _kor_radiance_kommando(
        [
            "rtrace",
            "-I",
            "-h",
            "-w",
            "-ab",
            "1",
            "-ad",
            str(ad),
            "-as",
            str(as_param),
            "-aa",
            "0",
            "-lw",
            "0.0001",
            vsc_oct.name,
        ],
        arbetskatalog=ut_mapp,
        radiance_info=radiance_info,
        stdin_text=vsc_in,
    )
    vsc_pct = tolka_rtrace_vsc_utdata(vsc_ut, e_h0=N_HORISONTELL_OSKYMD)

    # 3. Octree utan himmelskupol för exakt strållängdskontroll av direktsol (`rtrace -h -w -oL`)
    sol_oct = ut_mapp / "scen_geom.oct"
    sol_oct_proc = subprocess.run(
        ["oconv", "scen.rad"]
        if radiance_info["lage"] == "lokal"
        else [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{ut_mapp.resolve()}:/work",
            "-w",
            "/work",
            str(radiance_info["docker_image"]),
            "oconv",
            "scen.rad",
        ],
        cwd=str(ut_mapp) if radiance_info["lage"] == "lokal" else None,
        env=rad_env,
        capture_output=True,
        check=False,
    )
    if sol_oct_proc.returncode != 0:
        raise RuntimeError(
            f"oconv (geometri) misslyckades: {sol_oct_proc.stderr.decode('utf-8', errors='replace')}"
        )
    sol_oct.write_bytes(sol_oct_proc.stdout)

    sol_resultat: dict[str, NDArray[np.float64]] = {}
    for datum, spec in sol_specar.items():
        pts_fil = Path(spec["pts_fil"])
        sol_ut = _kor_radiance_kommando(
            ["rtrace", "-h", "-w", "-oL", sol_oct.name],
            arbetskatalog=ut_mapp,
            radiance_info=radiance_info,
            stdin_text=pts_fil.read_text(encoding="utf-8"),
        )
        sol_resultat[datum] = tolka_rtrace_sol_utdata(
            sol_ut,
            n_punkter=int(spec["n_punkter"]),
            n_steg_upp=int(spec["n_steg_upp"]),
            steg_h=float(spec["steg_h"]),
        )

    # 4. Valfri SVF-kontroll under homogen himmel (`sky_svf.rad`, L=1 => SVF = E_h / pi)
    svf_andel: NDArray[np.float64] | None = None
    if svf_pts_fil is not None and svf_pts_fil.is_file() and (ut_mapp / "sky_svf.rad").is_file():
        svf_oct = ut_mapp / "scen_svf.oct"
        svf_oct_proc = subprocess.run(
            ["oconv", "sky_svf.rad", "scen.rad"]
            if radiance_info["lage"] == "lokal"
            else [
                "docker",
                "run",
                "--rm",
                "-v",
                f"{ut_mapp.resolve()}:/work",
                "-w",
                "/work",
                str(radiance_info["docker_image"]),
                "oconv",
                "sky_svf.rad",
                "scen.rad",
            ],
            cwd=str(ut_mapp) if radiance_info["lage"] == "lokal" else None,
            env=rad_env,
            capture_output=True,
            check=False,
        )
        if svf_oct_proc.returncode != 0:
            raise RuntimeError(
                f"oconv (SVF) misslyckades: {svf_oct_proc.stderr.decode('utf-8', errors='replace')}"
            )
        svf_oct.write_bytes(svf_oct_proc.stdout)
        svf_ut = _kor_radiance_kommando(
            [
                "rtrace",
                "-I",
                "-h",
                "-w",
                "-ab",
                "1",
                "-ad",
                str(ad),
                "-as",
                str(as_param),
                "-aa",
                "0",
                "-lw",
                "0.0001",
                svf_oct.name,
            ],
            arbetskatalog=ut_mapp,
            radiance_info=radiance_info,
            stdin_text=svf_pts_fil.read_text(encoding="utf-8"),
        )
        svf_andel = tolka_rtrace_svf_utdata(svf_ut)

    return {
        "vsc_procent": vsc_pct,
        "soltimmar_h": sol_resultat,
        "svf_andel": svf_andel,
    }


# --------------------------------------------------------------------------- Floden-sampling & körning


def berakna_floden_vsc_och_sensorer(
    egen_ruta: Path,
    *,
    grannar: Sequence[Path] = (),
    origin_e: float,
    origin_n: float,
    origin_z: float,
    ut_mapp: Path,
    cellstorlek_m: float = 1.0,
    halvplansriktningar: int = 32,
    hojd_max_m: float = 60.0,
    h_min_grader: float = 5.0,
    fasad_steg_m: float = 6.0,
    vaningshojd_m: float = 3.0,
    hojd_over_golv_m: float = 1.5,
    max_punkter: int = 300,
    kantmarginal_m: float = 20.0,
) -> dict[str, Any]:
    """Kör Flodens verkliga VSC-beräkning på K11-fasadpunkter och skriver `sensorer_vsc.pts`."""
    radie_m = dagsljus_paverkansradie_m(hojd_max_m, h_min_grader)
    mosaik = bygg_mosaik(
        egen_ruta,
        tuple(grannar),
        cellstorlek_m,
        "medel",
        vegetation=False,
        radie_m=radie_m + cellstorlek_m * 2.0,
    )
    _, egen_geo = las_terrang(egen_ruta)

    k11 = fasadpunkter(
        [egen_ruta, *grannar],
        fasad_steg_m,
        vaningshojd_m,
        hojd_over_golv_m=hojd_over_golv_m,
    )
    # Välj punkter inne i egen ruta med valfri kantmarginal.
    bx0 = float(egen_geo.x_min) + kantmarginal_m
    bx1 = float(egen_geo.x_max) - kantmarginal_m
    by0 = float(egen_geo.y_min) + kantmarginal_m
    by1 = float(egen_geo.y_max) - kantmarginal_m
    if bx1 <= bx0 or by1 <= by0:
        bx0, bx1 = float(egen_geo.x_min), float(egen_geo.x_max)
        by0, by1 = float(egen_geo.y_min), float(egen_geo.y_max)

    kandidater: list[dict[str, Any]] = []
    for i in range(len(k11)):
        e, n = float(k11.e_m[i]), float(k11.n_m[i])
        if bx0 <= e <= bx1 and by0 <= n <= by1:
            kandidater.append(
                {
                    "fasad_id": str(k11.fasadpunkt_id[i]),
                    "byggnad_id": str(k11.byggnad_id[i]),
                    "e_m": e,
                    "n_m": n,
                    "z_rh2000": float(k11.z_rh2000[i]),
                    "normal_azimut_grader": float(k11.normal_azimut_grader[i]),
                }
            )
    if not kandidater:
        raise ValueError(f"Inga K11-fasadpunkter hittades i {egen_ruta}.")

    # Deterministisk jämn delmängd om det finns många fler än max_punkter (före VSC-körning för hastighet).
    if len(kandidater) > max_punkter * 2:
        idx_urval = np.linspace(0, len(kandidater) - 1, max_punkter * 2, dtype=int)
        kandidater = [kandidater[int(k)] for k in idx_urval]

    az_n = np.radians([p["normal_azimut_grader"] for p in kandidater])
    ut_m = 0.5 * cellstorlek_m
    cell_proj = (
        0.5 * (1.0 + 1e-6) * mosaik.falt.cell_m * (np.abs(np.sin(az_n)) + np.abs(np.cos(az_n)))
    )
    ut_eff = np.maximum(ut_m, cell_proj)
    x0 = np.array([p["e_m"] for p in kandidater], dtype=np.float64) + ut_eff * np.sin(az_n)
    y0 = np.array([p["n_m"] for p in kandidater], dtype=np.float64) + ut_eff * np.cos(az_n)
    z0 = np.array([p["z_rh2000"] for p in kandidater], dtype=np.float64)

    res = _vsc_pa_falt(mosaik.falt, x0, y0, z0, az_n, radie_m, halvplansriktningar)

    giltiga_idx = [
        i
        for i in range(len(kandidater))
        if res.status[i] == "ok" and math.isfinite(float(res.vsc[i]))
    ]
    if len(giltiga_idx) > max_punkter:
        sub = np.linspace(0, len(giltiga_idx) - 1, max_punkter, dtype=int)
        giltiga_idx = [giltiga_idx[int(k)] for k in sub]

    valda: list[dict[str, Any]] = []
    pts_rader: list[str] = []
    for idx in giltiga_idx:
        p = kandidater[idx]
        az_rad = float(az_n[idx])
        nx, ny = math.sin(az_rad), math.cos(az_rad)
        ox, oy, oz = float(x0[idx]), float(y0[idx]), float(z0[idx])
        vsc_pct = 100.0 * float(res.vsc[idx])
        valda.append(
            {
                "fasad_id": p["fasad_id"],
                "byggnad_id": p["byggnad_id"],
                "e_m": round(ox, 4),
                "n_m": round(oy, 4),
                "z_rh2000": round(oz, 4),
                "normal_azimut_grader": round(p["normal_azimut_grader"], 3),
                "floden_vsc_procent": round(vsc_pct, 4),
                "trunkerade_riktningar": int(res.trunk_ant[idx]),
            }
        )
        pts_rader.append(
            f"{ox - origin_e:.4f} {oy - origin_n:.4f} {oz - origin_z:.4f} "
            f"{nx:.6f} {ny:.6f} 0.000000"
        )

    pts_fil = ut_mapp / "sensorer_vsc.pts"
    pts_fil.write_text("\n".join(pts_rader) + ("\n" if pts_rader else ""), encoding="utf-8")

    floden_vsc = np.array([p["floden_vsc_procent"] for p in valda], dtype=np.float64)
    return {
        "pts_fil": pts_fil,
        "antal_kandidater": len(kandidater),
        "antal_inuti_hinder": res.status.count("inuti_hinder"),
        "antal_utanfor_data": res.status.count("utanfor_data"),
        "antal_giltiga_valda": len(valda),
        "floden_vsc_procent": floden_vsc,
        "floden_vsc_min_procent": _rent_tal(float(floden_vsc.min()) if floden_vsc.size else None),
        "floden_vsc_median_procent": _rent_tal(
            float(np.median(floden_vsc)) if floden_vsc.size else None
        ),
        "floden_vsc_medel_procent": _rent_tal(float(floden_vsc.mean()) if floden_vsc.size else None),
        "floden_vsc_max_procent": _rent_tal(float(floden_vsc.max()) if floden_vsc.size else None),
        "punkter": valda,
    }


def berakna_floden_soltimmar_och_sensorer(
    egen_ruta: Path,
    *,
    grannar: Sequence[Path] = (),
    origin_e: float,
    origin_n: float,
    origin_z: float,
    ut_mapp: Path,
    datum_lista: Sequence[str] = ("2026-03-20", "2026-06-21"),
    steg_min: float = 10.0,
    azimutriktningar: int = STANDARD_K_SOLTIMMAR,
    cellstorlek_m: float = 1.0,
    hojd_max_m: float = 60.0,
    h_min_grader: float = 5.0,
    max_punkter: int = 250,
    kantmarginal_m: float = 40.0,
) -> dict[str, Any]:
    """Kör Flodens verkliga `soltimmar_mark` för valda datum och skriver `sensorer_sol_<datum>.pts`."""
    radie_m = dagsljus_paverkansradie_m(hojd_max_m, h_min_grader)
    mosaik = bygg_mosaik(
        egen_ruta,
        tuple(grannar),
        cellstorlek_m,
        "medel",
        vegetation=False,
        radie_m=radie_m,
    )
    r0, r1, c0, c1 = mosaik.fonster
    form = (r1 - r0, c1 - c0)
    x_min_f, y_max_f = fonster_koordinater(mosaik)
    e_mitt, n_mitt = mitt_3011((x_min_f, y_max_f), form, mosaik.falt.cell_m)
    lat, lon = lat_lon_fran_3011(e_mitt, n_mitt)

    markslag, ms_geo = las_markslag(egen_ruta)
    terrang, _ = las_terrang(egen_ruta)
    px = float(ms_geo.pixelstorlek_x)
    faktor = max(1, int(round(cellstorlek_m / px)))

    # Sampla deterministiska markpunkter utanför byggnader med kantmarginal.
    marg_cell = int(round(kantmarginal_m / cellstorlek_m))
    if marg_cell * 2 >= min(form):
        marg_cell = 0
    kand_rc: list[tuple[int, int]] = []
    for r in range(marg_cell, form[0] - marg_cell):
        sr = min(markslag.shape[0] - 1, r * faktor)
        for c in range(marg_cell, form[1] - marg_cell):
            sc = min(markslag.shape[1] - 1, c * faktor)
            if int(markslag[sr, sc]) != MARKSLAG_BYGGNAD and math.isfinite(float(terrang[sr, sc])):
                kand_rc.append((r, c))

    if not kand_rc:
        raise ValueError(f"Inga öppna markceller (markslag != 9) hittades i {egen_ruta}.")

    if len(kand_rc) > max_punkter:
        idx = np.linspace(0, len(kand_rc) - 1, max_punkter, dtype=int)
        valda_rc = [kand_rc[int(k)] for k in idx]
    else:
        valda_rc = kand_rc

    # Beräkna horisontprofiler en gång för alla aktiva riktningar över alla datum.
    per_datum_sol: dict[str, tuple[NDArray[np.float64], NDArray[np.float64]]] = {}
    steg_h = float(steg_min) / 60.0
    ack_per_datum: dict[str, SoltimmarAckumulator] = {}
    aktiva_alla: set[int] = set()
    for d in datum_lista:
        tider = dygnsfonster_utc(d, lon, steg_min)
        sh, sa = solposition(tider, lat, lon, refraktion=False)
        per_datum_sol[d] = (sh, sa)
        ack = SoltimmarAckumulator(azimutriktningar, sh, sa, steg_h, form)
        ack_per_datum[d] = ack
        aktiva_alla.update(ack.aktiva_riktningar())

    for i, phi in enumerate(riktningar_rad(azimutriktningar)):
        if i in aktiva_alla:
            h_rad, _ = horisont_riktning_ruta(mosaik.falt, float(phi), radie_m, fonster=mosaik.fonster)
            for ack in ack_per_datum.values():
                if i in ack.aktiva_riktningar():
                    ack.mata(i, h_rad)
                else:
                    ack.mata(i, None)
        else:
            for ack in ack_per_datum.values():
                ack.mata(i, None)

    # Beräkna även SVF (`dagsljus.svf_mark`, standard K=64) på exakt samma markpunkter.
    k_svf = STANDARD_K_SVF
    h_svf_punkter = np.zeros((k_svf, len(valda_rc)), dtype=np.float64)
    rr_idx = np.array([r for r, _ in valda_rc], dtype=np.int64)
    cc_idx = np.array([c for _, c in valda_rc], dtype=np.int64)
    for k_i, phi_svf in enumerate(riktningar_rad(k_svf)):
        h_svf_k, _ = horisont_riktning_ruta(
            mosaik.falt, float(phi_svf), radie_m, fonster=mosaik.fonster
        )
        h_svf_punkter[k_i] = h_svf_k[rr_idx, cc_idx]
    floden_svf = svf_fran_horisont(h_svf_punkter, axel=0)

    markpunkter_meta: list[dict[str, Any]] = []
    svf_pts_rader: list[str] = []
    for p_idx, (r, c) in enumerate(valda_rc):
        e_p = x_min_f + (c + 0.5) * mosaik.falt.cell_m
        n_p = y_max_f - (r + 0.5) * mosaik.falt.cell_m
        z_p = float(mosaik.falt.z_m[r0 + r, c0 + c])
        markpunkter_meta.append(
            {
                "punkt_id": f"mark_{p_idx:04d}",
                "rad": r,
                "kol": c,
                "e_m": round(e_p, 4),
                "n_m": round(n_p, 4),
                "z_rh2000": round(z_p, 4),
                "floden_svf_andel": round(float(floden_svf[p_idx]), 6),
            }
        )
        svf_pts_rader.append(
            f"{e_p - origin_e:.4f} {n_p - origin_n:.4f} {z_p + 0.05 - origin_z:.4f} 0.000000 0.000000 1.000000"
        )
    svf_pts_fil = ut_mapp / "sensorer_svf.pts"
    svf_pts_fil.write_text(
        "\n".join(svf_pts_rader) + ("\n" if svf_pts_rader else ""), encoding="utf-8"
    )

    datum_ut: dict[str, dict[str, Any]] = {}
    for d in datum_lista:
        timmar_raster = ack_per_datum[d].timmar()
        floden_h = np.array([float(timmar_raster[r, c]) for r, c in valda_rc], dtype=np.float64)
        sh, sa = per_datum_sol[d]
        upp = sh > 0.0
        sh_upp = sh[upp]
        sa_upp = sa[upp]

        # Skriv strålfil för Radiance `rtrace -h -w -oL`: (ox, oy, oz + 0.05, dx, dy, dz).
        # Liten höjdlyft 0.05 m undviker självträff mot marktriangeln vid z_p.
        pts_rader: list[str] = []
        sol_vektorer = [
            (
                math.cos(float(alt)) * math.sin(float(az)),
                math.cos(float(alt)) * math.cos(float(az)),
                math.sin(float(alt)),
            )
            for alt, az in zip(sh_upp, sa_upp, strict=True)
        ]
        for pm in markpunkter_meta:
            ox = pm["e_m"] - origin_e
            oy = pm["n_m"] - origin_n
            oz = pm["z_rh2000"] + 0.05 - origin_z
            for dx, dy, dz in sol_vektorer:
                pts_rader.append(f"{ox:.4f} {oy:.4f} {oz:.4f} {dx:.6f} {dy:.6f} {dz:.6f}")

        pts_fil = ut_mapp / f"sensorer_sol_{d}.pts"
        pts_fil.write_text("\n".join(pts_rader) + ("\n" if pts_rader else ""), encoding="utf-8")

        datum_ut[d] = {
            "datum": d,
            "pts_fil": pts_fil,
            "n_punkter": len(valda_rc),
            "n_steg_upp": int(sh_upp.size),
            "steg_h": steg_h,
            "floden_soltimmar_h": floden_h,
            "floden_min_h": _rent_tal(float(floden_h.min()) if floden_h.size else None),
            "floden_median_h": _rent_tal(float(np.median(floden_h)) if floden_h.size else None),
            "floden_medel_h": _rent_tal(float(floden_h.mean()) if floden_h.size else None),
            "floden_max_h": _rent_tal(float(floden_h.max()) if floden_h.size else None),
        }

    return {
        "lat_grader": round(lat, 6),
        "lon_grader": round(lon, 6),
        "steg_min": float(steg_min),
        "azimutriktningar": int(azimutriktningar),
        "antal_markpunkter": len(valda_rc),
        "markpunkter": markpunkter_meta,
        "per_datum": datum_ut,
        "svf": {
            "azimutriktningar": k_svf,
            "antal_markpunkter": len(valda_rc),
            "pts_fil": svf_pts_fil,
            "floden_svf_andel": floden_svf,
            "floden_svf_min": _rent_tal(float(floden_svf.min()) if floden_svf.size else None),
            "floden_svf_median": _rent_tal(
                float(np.median(floden_svf)) if floden_svf.size else None
            ),
            "floden_svf_medel": _rent_tal(float(floden_svf.mean()) if floden_svf.size else None),
            "floden_svf_max": _rent_tal(float(floden_svf.max()) if floden_svf.size else None),
        },
    }


# --------------------------------------------------------------------------- Felmått & A13-utvärdering


def berakna_felmatt(
    floden: Sequence[float] | NDArray[np.floating[Any]],
    referens: Sequence[float] | NDArray[np.floating[Any]],
) -> dict[str, Any]:
    """Deterministiska jämförelsemått (MAE, RMSE, p95, max |fel|, bias = mean(floden - ref))."""
    f = np.asarray(floden, dtype=np.float64)
    r = np.asarray(referens, dtype=np.float64)
    if f.ndim != 1 or r.ndim != 1 or f.size != r.size:
        raise ValueError(
            f"floden och referens måste vara 1D-vektorer av samma längd, fick {f.shape} och {r.shape}."
        )
    giltig = np.isfinite(f) & np.isfinite(r)
    n = int(np.count_nonzero(giltig))
    if n == 0:
        return {
            "n_punkter": 0,
            "mae": None,
            "rmse": None,
            "p95_abs_fel": None,
            "max_abs_fel": None,
            "bias": None,
        }
    diff = f[giltig] - r[giltig]
    abs_diff = np.abs(diff)
    return {
        "n_punkter": n,
        "mae": float(np.mean(abs_diff)),
        "rmse": float(np.sqrt(np.mean(diff * diff))),
        "p95_abs_fel": float(np.percentile(abs_diff, 95.0)),
        "max_abs_fel": float(np.max(abs_diff)),
        "bias": float(np.mean(diff)),
    }


def utvardera_dagsljus_a13(
    *,
    vsc_floden: NDArray[np.float64] | None,
    vsc_radiance: NDArray[np.float64] | None,
    sol_floden_per_datum: Mapping[str, NDArray[np.float64]] | None,
    sol_radiance_per_datum: Mapping[str, NDArray[np.float64]] | None,
) -> dict[str, Any]:
    """Utvärderar VSC och direktsol mot Joels förhandsbestämda A13-gränser (2026-11-29)."""
    krav: dict[str, dict[str, Any]] = {}
    vsc_matt: dict[str, Any] | None = None
    sol_matt_per_datum: dict[str, dict[str, Any]] = {}
    sol_samlat_matt: dict[str, Any] | None = None

    if vsc_floden is not None and vsc_radiance is not None:
        vsc_matt = berakna_felmatt(vsc_floden, vsc_radiance)
        n_vsc = int(vsc_matt["n_punkter"])
        mae_v = _rent_tal(vsc_matt["mae"])
        p95_v = _rent_tal(vsc_matt["p95_abs_fel"])
        bias_v = _rent_tal(vsc_matt["bias"])
        krav["vsc_antal_punkter"] = {
            "grans": f">= {A13_DAGSLJUS_GRANSER['vsc_min_punkter']} fasadpunkter",
            "uppmatt": n_vsc,
            "uppfylld": n_vsc >= int(A13_DAGSLJUS_GRANSER["vsc_min_punkter"]),
        }
        krav["vsc_mae_procentenheter"] = {
            "grans": f"<= {A13_DAGSLJUS_GRANSER['vsc_max_mae_procentenheter']:.1f} procentenheter",
            "uppmatt": mae_v,
            "uppfylld": mae_v is not None and mae_v <= float(A13_DAGSLJUS_GRANSER["vsc_max_mae_procentenheter"]),
        }
        krav["vsc_p95_procentenheter"] = {
            "grans": f"<= {A13_DAGSLJUS_GRANSER['vsc_max_p95_procentenheter']:.1f} procentenheter",
            "uppmatt": p95_v,
            "uppfylld": p95_v is not None and p95_v <= float(A13_DAGSLJUS_GRANSER["vsc_max_p95_procentenheter"]),
        }
        krav["vsc_abs_bias_procentenheter"] = {
            "grans": f"<= {A13_DAGSLJUS_GRANSER['vsc_max_abs_bias_procentenheter']:.1f} procentenhet",
            "uppmatt": abs(bias_v) if bias_v is not None else None,
            "signerad_bias": bias_v,
            "uppfylld": (
                bias_v is not None
                and abs(bias_v) <= float(A13_DAGSLJUS_GRANSER["vsc_max_abs_bias_procentenheter"])
            ),
        }
    else:
        for nyckel, grans in (
            ("vsc_antal_punkter", f">= {A13_DAGSLJUS_GRANSER['vsc_min_punkter']} fasadpunkter"),
            ("vsc_mae_procentenheter", f"<= {A13_DAGSLJUS_GRANSER['vsc_max_mae_procentenheter']:.1f} procentenheter"),
            ("vsc_p95_procentenheter", f"<= {A13_DAGSLJUS_GRANSER['vsc_max_p95_procentenheter']:.1f} procentenheter"),
            ("vsc_abs_bias_procentenheter", f"<= {A13_DAGSLJUS_GRANSER['vsc_max_abs_bias_procentenheter']:.1f} procentenhet"),
        ):
            krav[nyckel] = {
                "grans": grans,
                "uppmatt": None,
                "uppfylld": None,
                "kommentar": "Ej jämfört mot Radiance rtrace ännu.",
            }

    if sol_floden_per_datum and sol_radiance_per_datum:
        alla_f: list[NDArray[np.float64]] = []
        alla_r: list[NDArray[np.float64]] = []
        for datum in sorted(sol_floden_per_datum):
            if datum not in sol_radiance_per_datum:
                continue
            f_arr = np.asarray(sol_floden_per_datum[datum], dtype=np.float64)
            r_arr = np.asarray(sol_radiance_per_datum[datum], dtype=np.float64)
            m = berakna_felmatt(f_arr, r_arr)
            sol_matt_per_datum[datum] = m
            alla_f.append(f_arr)
            alla_r.append(r_arr)
            krav[f"sol_{datum}_mae_h"] = {
                "grans": f"<= {A13_DAGSLJUS_GRANSER['sol_max_mae_h']:.2f} h",
                "uppmatt": _rent_tal(m["mae"]),
                "uppfylld": m["mae"] is not None and float(m["mae"]) <= float(A13_DAGSLJUS_GRANSER["sol_max_mae_h"]),
            }
            krav[f"sol_{datum}_p95_h"] = {
                "grans": f"<= {A13_DAGSLJUS_GRANSER['sol_max_p95_h']:.2f} h",
                "uppmatt": _rent_tal(m["p95_abs_fel"]),
                "uppfylld": (
                    m["p95_abs_fel"] is not None
                    and float(m["p95_abs_fel"]) <= float(A13_DAGSLJUS_GRANSER["sol_max_p95_h"])
                ),
            }
        if alla_f:
            sol_samlat_matt = berakna_felmatt(np.concatenate(alla_f), np.concatenate(alla_r))
            krav["sol_samlat_mae_h"] = {
                "grans": f"<= {A13_DAGSLJUS_GRANSER['sol_max_mae_h']:.2f} h",
                "uppmatt": _rent_tal(sol_samlat_matt["mae"]),
                "uppfylld": (
                    sol_samlat_matt["mae"] is not None
                    and float(sol_samlat_matt["mae"]) <= float(A13_DAGSLJUS_GRANSER["sol_max_mae_h"])
                ),
            }
            krav["sol_samlat_p95_h"] = {
                "grans": f"<= {A13_DAGSLJUS_GRANSER['sol_max_p95_h']:.2f} h",
                "uppmatt": _rent_tal(sol_samlat_matt["p95_abs_fel"]),
                "uppfylld": (
                    sol_samlat_matt["p95_abs_fel"] is not None
                    and float(sol_samlat_matt["p95_abs_fel"]) <= float(A13_DAGSLJUS_GRANSER["sol_max_p95_h"])
                ),
            }
    else:
        for nyckel, grans in (
            ("sol_samlat_mae_h", f"<= {A13_DAGSLJUS_GRANSER['sol_max_mae_h']:.2f} h"),
            ("sol_samlat_p95_h", f"<= {A13_DAGSLJUS_GRANSER['sol_max_p95_h']:.2f} h"),
        ):
            krav[nyckel] = {
                "grans": grans,
                "uppmatt": None,
                "uppfylld": None,
                "kommentar": "Ej jämfört mot Radiance rtrace ännu.",
            }

    utvarderade = [post["uppfylld"] for post in krav.values() if post["uppfylld"] is not None]
    saknar_radiance = any(post["uppfylld"] is None for post in krav.values())
    if not utvarderade:
        komplett: bool | None = None
    elif any(v is False for v in utvarderade):
        komplett = False
    elif saknar_radiance:
        komplett = None
    else:
        komplett = True

    return {
        "godkand_av": "Joel (2026-11-29, docs/VALIDERING.md A13)",
        "granser": dict(A13_DAGSLJUS_GRANSER),
        "vsc_matt": vsc_matt,
        "sol_matt_per_datum": sol_matt_per_datum,
        "sol_samlat_matt": sol_samlat_matt,
        "krav": krav,
        "komplett_a13_uppfylld": komplett,
    }


def kor_radiance_validering(
    egen_ruta: Path,
    *,
    grannar: Sequence[Path] = (),
    ut_katalog: Path,
    omrade: str = "kvarter",
    datum_lista: Sequence[str] = ("2026-03-20", "2026-06-21"),
    mark_steg_m: float = 1.0,
    grann_mark_steg_m: float | None = None,
    cellstorlek_m: float = 1.0,
    fasad_steg_m: float = 6.0,
    max_vsc_punkter: int = 300,
    max_sol_punkter: int = 250,
    steg_min: float = 10.0,
    azimutriktningar: int = STANDARD_K_SOLTIMMAR,
    kantmarginal_vsc_m: float = 20.0,
    kantmarginal_sol_m: float = 40.0,
    extern_rtrace_json: Path | None = None,
    docker_image: str = STANDARD_RADIANCE_DOCKER_IMAGE,
) -> dict[str, Any]:
    """Kör komplett K37-validering: `.rad`-export + Floden VSC/sol + Radiance `rtrace` (om tillgänglig)."""
    ut_katalog.mkdir(parents=True, exist_ok=True)
    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        export = exportera_k1_till_radiance(
            egen_ruta,
            grannar=grannar,
            ut_mapp=ut_katalog,
            mark_steg_m=mark_steg_m,
            grann_mark_steg_m=grann_mark_steg_m,
            reflektans=0.0,
        )
        orig = export["origin_3011_m"]
        vsc_info = berakna_floden_vsc_och_sensorer(
            egen_ruta,
            grannar=grannar,
            origin_e=float(orig["e_m"]),
            origin_n=float(orig["n_m"]),
            origin_z=float(orig["z_m"]),
            ut_mapp=ut_katalog,
            cellstorlek_m=cellstorlek_m,
            fasad_steg_m=fasad_steg_m,
            max_punkter=max_vsc_punkter,
            kantmarginal_m=kantmarginal_vsc_m,
        )
        sol_info = berakna_floden_soltimmar_och_sensorer(
            egen_ruta,
            grannar=grannar,
            origin_e=float(orig["e_m"]),
            origin_n=float(orig["n_m"]),
            origin_z=float(orig["z_m"]),
            ut_mapp=ut_katalog,
            datum_lista=datum_lista,
            steg_min=steg_min,
            azimutriktningar=azimutriktningar,
            cellstorlek_m=cellstorlek_m,
            max_punkter=max_sol_punkter,
            kantmarginal_m=kantmarginal_sol_m,
        )

        rad_info = detektera_radiance(docker_image=docker_image)
        vsc_rad_arr: NDArray[np.float64] | None = None
        sol_rad_map: dict[str, NDArray[np.float64]] | None = None
        svf_rad_arr: NDArray[np.float64] | None = None
        jamford_mot_radiance = False
        radiance_kalla = "ej_kord"
        svf_info = sol_info["svf"]

        if extern_rtrace_json is not None:
            ext = json.loads(extern_rtrace_json.read_text(encoding="utf-8"))
            if "vsc_procent" in ext and ext["vsc_procent"] is not None:
                vsc_rad_arr = np.asarray(ext["vsc_procent"], dtype=np.float64)
            if "soltimmar_h" in ext and isinstance(ext["soltimmar_h"], Mapping):
                sol_rad_map = {
                    str(d): np.asarray(v, dtype=np.float64)
                    for d, v in ext["soltimmar_h"].items()
                }
            if "svf_andel" in ext and ext["svf_andel"] is not None:
                svf_rad_arr = np.asarray(ext["svf_andel"], dtype=np.float64)
            jamford_mot_radiance = vsc_rad_arr is not None or bool(sol_rad_map)
            radiance_kalla = f"extern_json:{extern_rtrace_json.name}"
        elif rad_info["tillganglig"]:
            skarp = kor_rtrace_skarpt(
                ut_katalog,
                radiance_info=rad_info,
                vsc_pts_fil=Path(vsc_info["pts_fil"]),
                sol_specar=sol_info["per_datum"],
                svf_pts_fil=Path(svf_info["pts_fil"]),
            )
            vsc_rad_arr = skarp["vsc_procent"]
            sol_rad_map = skarp["soltimmar_h"]
            svf_rad_arr = skarp.get("svf_andel")
            jamford_mot_radiance = True
            radiance_kalla = str(rad_info["lage"])

        sol_floden_map = {
            d: np.asarray(post["floden_soltimmar_h"], dtype=np.float64)
            for d, post in sol_info["per_datum"].items()
        }
        a13 = utvardera_dagsljus_a13(
            vsc_floden=vsc_info["floden_vsc_procent"],
            vsc_radiance=vsc_rad_arr,
            sol_floden_per_datum=sol_floden_map,
            sol_radiance_per_datum=sol_rad_map,
        )
        svf_matt: dict[str, Any] | None = (
            berakna_felmatt(svf_info["floden_svf_andel"], svf_rad_arr)
            if svf_rad_arr is not None
            else None
        )

        # Skriv punktvisa CSV-tabeller (Floden + ev. Radiance) för granskning.
        vsc_csv = ut_katalog / "vsc_jamforelse.csv"
        with vsc_csv.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(
                [
                    "fasad_id",
                    "byggnad_id",
                    "e_m",
                    "n_m",
                    "z_rh2000",
                    "normal_azimut_grader",
                    "floden_vsc_procent",
                    "radiance_vsc_procent",
                    "diff_procentenheter",
                ]
            )
            for i, p in enumerate(vsc_info["punkter"]):
                rv = float(vsc_rad_arr[i]) if vsc_rad_arr is not None and i < vsc_rad_arr.size else None
                dv = (p["floden_vsc_procent"] - rv) if rv is not None else None
                w.writerow(
                    [
                        p["fasad_id"],
                        p["byggnad_id"],
                        p["e_m"],
                        p["n_m"],
                        p["z_rh2000"],
                        p["normal_azimut_grader"],
                        f"{p['floden_vsc_procent']:.4f}",
                        "" if rv is None else f"{rv:.4f}",
                        "" if dv is None else f"{dv:.4f}",
                    ]
                )

        svf_csv = ut_katalog / "svf_jamforelse.csv"
        with svf_csv.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(
                [
                    "punkt_id",
                    "e_m",
                    "n_m",
                    "z_rh2000",
                    "floden_svf_andel",
                    "radiance_svf_andel",
                    "diff_andel",
                ]
            )
            for i, pm in enumerate(sol_info["markpunkter"]):
                fv = float(svf_info["floden_svf_andel"][i])
                rv = float(svf_rad_arr[i]) if svf_rad_arr is not None and i < svf_rad_arr.size else None
                dv = (fv - rv) if rv is not None else None
                w.writerow(
                    [
                        pm["punkt_id"],
                        pm["e_m"],
                        pm["n_m"],
                        pm["z_rh2000"],
                        f"{fv:.6f}",
                        "" if rv is None else f"{rv:.6f}",
                        "" if dv is None else f"{dv:.6f}",
                    ]
                )

        for d, post in sol_info["per_datum"].items():
            sol_csv = ut_katalog / f"sol_jamforelse_{d}.csv"
            rad_d = sol_rad_map.get(d) if sol_rad_map is not None else None
            with sol_csv.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh, lineterminator="\n")
                w.writerow(
                    [
                        "punkt_id",
                        "e_m",
                        "n_m",
                        "z_rh2000",
                        "floden_soltimmar_h",
                        "radiance_soltimmar_h",
                        "diff_h",
                    ]
                )
                for i, pm in enumerate(sol_info["markpunkter"]):
                    fv = float(post["floden_soltimmar_h"][i])
                    rv = float(rad_d[i]) if rad_d is not None and i < rad_d.size else None
                    dv = (fv - rv) if rv is not None else None
                    w.writerow(
                        [
                            pm["punkt_id"],
                            pm["e_m"],
                            pm["n_m"],
                            pm["z_rh2000"],
                            f"{fv:.4f}",
                            "" if rv is None else f"{rv:.4f}",
                            "" if dv is None else f"{dv:.4f}",
                        ]
                    )
    finally:
        _, topp_b = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    tid_s = time.perf_counter() - t0

    avvikelse: dict[str, Any] | None = None
    if a13["vsc_matt"] is not None and a13["vsc_matt"]["mae"] is not None:
        avvikelse = {
            "varde": float(a13["vsc_matt"]["mae"]),
            "enhet": "procentenheter",
            "godkand": a13["komplett_a13_uppfylld"],
        }

    sol_sammanfattning: dict[str, dict[str, Any]] = {}
    for d, post in sol_info["per_datum"].items():
        sol_sammanfattning[d] = {
            "datum": d,
            "n_punkter": post["n_punkter"],
            "n_steg_upp": post["n_steg_upp"],
            "steg_h": post["steg_h"],
            "floden_min_h": post["floden_min_h"],
            "floden_median_h": post["floden_median_h"],
            "floden_medel_h": post["floden_medel_h"],
            "floden_max_h": post["floden_max_h"],
            "pts_fil": Path(post["pts_fil"]).name,
        }

    repro_kommandon = {
        "oconv_vsc": "oconv sky_vsc.rad scen.rad > scen_vsc.oct",
        "rtrace_vsc": "rtrace -I -h -w -ab 1 -ad 2048 -as 512 -aa 0 -lw 0.0001 scen_vsc.oct < sensorer_vsc.pts > rtrace_vsc.txt",
        "oconv_svf": "oconv sky_svf.rad scen.rad > scen_svf.oct",
        "rtrace_svf": "rtrace -I -h -w -ab 1 -ad 2048 -as 512 -aa 0 -lw 0.0001 scen_svf.oct < sensorer_svf.pts > rtrace_svf.txt",
        "oconv_geom": "oconv scen.rad > scen_geom.oct",
        "rtrace_sol": {
            d: f"rtrace -h -w -oL scen_geom.oct < sensorer_sol_{d}.pts > rtrace_sol_{d}.txt"
            for d in datum_lista
        },
        "docker_exempel": (
            f"docker run --rm -v \"$PWD:/work\" -w /work {docker_image} "
            "sh -c 'oconv sky_vsc.rad scen.rad > scen_vsc.oct && "
            "rtrace -I -h -w -ab 1 -ad 2048 -as 512 -aa 0 -lw 0.0001 scen_vsc.oct < sensorer_vsc.pts > rtrace_vsc.txt'"
        ),
    }

    fall_post: dict[str, Any] = {
        "id": f"e4-radiance-{omrade}",
        "status": "ok",
        "tid_s": {"median": round(tid_s, 4)},
        "minne": {
            "rss_topp_mb": None,
            "tracemalloc_topp_mb": round(topp_b / (1024.0 * 1024.0), 3),
        },
        "avvikelse": avvikelse,
        "detaljer": {
            "omrade": omrade,
            "metodstatus": "skiss",
            "jamford_mot_radiance": jamford_mot_radiance,
            "radiance_kalla": radiance_kalla,
            "radiance_detektering": _sanitera_radiance_info(rad_info),
            "rutor": {
                "egen_ruta": egen_ruta.name,
                "grannar": [g.name for g in grannar],
            },
            "rad_export": {
                "scen_rad": Path(export["scen_rad"]).name,
                "scen_rad_sha256": export["scen_rad_sha256"],
                "origin_3011_m": export["origin_3011_m"],
                "mark_steg_m": export["mark_steg_m"],
                "reflektans": export["reflektans"],
                "antal_byggnader": export["antal_byggnader"],
                "antal_byggnader_med_hal": export["antal_byggnader_med_hal"],
                "antal_markpolygoner": export["antal_markpolygoner"],
                "antal_vaggpolygoner": export["antal_vaggpolygoner"],
                "antal_takpolygoner": export["antal_takpolygoner"],
                "rad_validering": export["rad_validering"],
            },
            "vsc_floden": {
                "antal_kandidater": vsc_info["antal_kandidater"],
                "antal_inuti_hinder": vsc_info["antal_inuti_hinder"],
                "antal_utanfor_data": vsc_info["antal_utanfor_data"],
                "antal_giltiga_valda": vsc_info["antal_giltiga_valda"],
                "floden_vsc_min_procent": vsc_info["floden_vsc_min_procent"],
                "floden_vsc_median_procent": vsc_info["floden_vsc_median_procent"],
                "floden_vsc_medel_procent": vsc_info["floden_vsc_medel_procent"],
                "floden_vsc_max_procent": vsc_info["floden_vsc_max_procent"],
                "pts_fil": Path(vsc_info["pts_fil"]).name,
                "vsc_csv": vsc_csv.name,
            },
            "svf_floden": {
                "azimutriktningar": svf_info["azimutriktningar"],
                "antal_markpunkter": svf_info["antal_markpunkter"],
                "floden_svf_min": svf_info["floden_svf_min"],
                "floden_svf_median": svf_info["floden_svf_median"],
                "floden_svf_medel": svf_info["floden_svf_medel"],
                "floden_svf_max": svf_info["floden_svf_max"],
                "pts_fil": Path(svf_info["pts_fil"]).name,
                "svf_csv": svf_csv.name,
                "radiance_jamforelse": svf_matt,
            },
            "soltimmar_floden": {
                "lat_grader": sol_info["lat_grader"],
                "lon_grader": sol_info["lon_grader"],
                "steg_min": sol_info["steg_min"],
                "azimutriktningar": sol_info["azimutriktningar"],
                "antal_markpunkter": sol_info["antal_markpunkter"],
                "per_datum": sol_sammanfattning,
            },
            "a13_utvardering": a13,
            "reproducerbara_radiance_kommandon": repro_kommandon,
        },
    }

    return skapa_dokument(
        kalla="server",
        kodversion=hamta_kodversion(),
        maskin=_sanitera_maskininfo(maskininfo()),
        installning={
            "verktyg": "validera_radiance",
            "omrade": omrade,
            "datum": list(datum_lista),
            "mark_steg_m": mark_steg_m,
            "cellstorlek_m": cellstorlek_m,
            "fasad_steg_m": fasad_steg_m,
            "steg_min": steg_min,
            "azimutriktningar": azimutriktningar,
            "jamford_mot_radiance": jamford_mot_radiance,
        },
        delar={
            "dagsljus": {
                "status": "kord",
                "fall": [fall_post],
            }
        },
        anmarkning=(
            "Etapp 4 (A5) dagsljusvalidering mot öppen Radiance (oconv/rtrace) enligt "
            "Joels låsta A13-gränser (2026-11-29). Metodstatus förblir skiss tills extern granskning."
        ),
    )


def _fmt(v: float | None, dec: int = 3, enhet: str = "") -> str:
    if v is None:
        return "–"
    return f"{v:.{dec}f}{enhet}"


def formatera_radiance_rapport_md(dok: Mapping[str, Any]) -> str:
    """Formaterar K37 Radiance-valideringsdokumentet som saklig Markdown (inga procentbetyg)."""
    fall = dok["delar"]["dagsljus"]["fall"][0]
    det = fall["detaljer"]
    exp = det["rad_export"]
    vsc = det["vsc_floden"]
    sol = det["soltimmar_floden"]
    a13 = det["a13_utvardering"]

    rader = [
        f"# Etapp 4 (A5) Dagsljusvalidering mot Radiance — `{fall['id']}`",
        "",
        f"- **Format:** `{dok['format']}`",
        f"- **Skapad (UTC):** `{dok['skapad_utc']}`",
        f"- **Kodversion:** `{dok['kodversion']}`",
        f"- **Metodstatus:** `{det['metodstatus']}`",
        f"- **Jämförd mot Radiance (`rtrace`):** `{det['jamford_mot_radiance']}` (`{det['radiance_kalla']}`)",
        f"- **Radiance-detektering:** {det['radiance_detektering']['skal']}",
        "",
        "## Exporterad Radiance-geometri (`.rad`)",
        "",
        f"- **K1 v2-rutor:** egen `{det['rutor']['egen_ruta']}`, grannar `{', '.join(det['rutor']['grannar']) or 'inga'}`",
        f"- **Lokal koordinatförskjutning (EPSG:3011 → lokal):** "
        f"`origin_e={exp['origin_3011_m']['e_m']:.1f}`, `origin_n={exp['origin_3011_m']['n_m']:.1f}`, "
        f"`origin_z={exp['origin_3011_m']['z_m']:.1f}` (`float32`-säker: `{exp['rad_validering']['float32_saker_forskjutning']}`)",
        f"- **Byggnader:** `{exp['antal_byggnader']}` (varav `{exp['antal_byggnader_med_hal']}` med innergårdshål)",
        f"- **Polygoner i `scen.rad`:** `{exp['rad_validering']['antal_polygoner']}` totalt "
        f"(mark `{exp['antal_markpolygoner']}`, vägg `{exp['antal_vaggpolygoner']}`, tak `{exp['antal_takpolygoner']}`)",
        f"- **`scen.rad` SHA-256:** `{exp['scen_rad_sha256']}`",
        "",
        "## Flodens uppmätta dagsljusvärden på samplade punkter",
        "",
        f"- **VSC (CIE mulen himmel):** `{vsc['antal_giltiga_valda']}` giltiga fasadpunkter "
        f"(av `{vsc['antal_kandidater']}` kandidater; inuti hinder: `{vsc['antal_inuti_hinder']}`) — "
        f"min `{_fmt(vsc['floden_vsc_min_procent'], 2, ' %')}`, "
        f"median `{_fmt(vsc['floden_vsc_median_procent'], 2, ' %')}`, "
        f"medel `{_fmt(vsc['floden_vsc_medel_procent'], 2, ' %')}`, "
        f"max `{_fmt(vsc['floden_vsc_max_procent'], 2, ' %')}`",
        f"- **Direktsol (`soltimmar`, K={sol['azimutriktningar']}, steg {sol['steg_min']:g} min):** "
        f"`{sol['antal_markpunkter']}` markpunkter vid lat `{sol['lat_grader']:.4f}°`, lon `{sol['lon_grader']:.4f}°`:",
    ]
    for d, sp in sol["per_datum"].items():
        rader.append(
            f"  - `{d}`: min `{_fmt(sp['floden_min_h'], 2, ' h')}`, "
            f"median `{_fmt(sp['floden_median_h'], 2, ' h')}`, "
            f"medel `{_fmt(sp['floden_medel_h'], 2, ' h')}`, "
            f"max `{_fmt(sp['floden_max_h'], 2, ' h')}` (`{sp['n_steg_upp']}` solsteg över horisont)"
        )
    svf = det.get("svf_floden")
    if isinstance(svf, Mapping):
        svf_rad = (
            f"- **SVF (`svf_mark`, K={svf['azimutriktningar']}):** "
            f"`{svf['antal_markpunkter']}` markpunkter — "
            f"min `{_fmt(svf['floden_svf_min'], 4)}`, "
            f"median `{_fmt(svf['floden_svf_median'], 4)}`, "
            f"medel `{_fmt(svf['floden_svf_medel'], 4)}`, "
            f"max `{_fmt(svf['floden_svf_max'], 4)}`"
        )
        svf_m = svf.get("radiance_jamforelse")
        if isinstance(svf_m, Mapping) and svf_m.get("mae") is not None:
            svf_rad += (
                f" (mot Radiance homogen himmel: MAE `{_fmt(svf_m['mae'], 4)}`, "
                f"p95 `{_fmt(svf_m['p95_abs_fel'], 4)}`, bias `{_fmt(svf_m['bias'], 4)}`)"
            )
        rader.append(svf_rad)

    rader.extend(
        [
            "",
            "## Utvärdering mot förhandsbestämda godkännandegränser (`A13`, 2026-11-29)",
            "",
            "| Delkrav | Förhandsbestämd gräns | Uppmätt | Utfall |",
            "|---|---|---|---|",
        ]
    )
    for namn, post in a13["krav"].items():
        uppm = (
            str(post["uppmatt"])
            if isinstance(post["uppmatt"], int)
            else (_fmt(post["uppmatt"], 4) if post["uppmatt"] is not None else "ej prövat")
        )
        utfall = {True: "uppfyllt", False: "EJ UPPFYLLT", None: "ej prövat (saknar rtrace)"}[
            post["uppfylld"]
        ]
        rader.append(f"| `{namn}` | {post['grans']} | {uppm} | {utfall} |")

    rader.extend(
        [
            "",
            "## Reproducerbara Radiance-kommandon (`oconv` / `rtrace`)",
            "",
            "```bash",
            det["reproducerbara_radiance_kommandon"]["oconv_vsc"],
            det["reproducerbara_radiance_kommandon"]["rtrace_vsc"],
            det["reproducerbara_radiance_kommandon"]["oconv_geom"],
            *det["reproducerbara_radiance_kommandon"]["rtrace_sol"].values(),
            "```",
            "",
        ]
    )
    return "\n".join(rader)


def bygg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="validera_radiance",
        description=(
            "Exporterar K1 v2-rutor till Radiance (.rad), kör Flodens VSC & soltimmar och "
            "jämför mot öppen Radiance `rtrace` enligt Joels förhandsbestämda A13-gränser."
        ),
    )
    ap.add_argument("--k1-ruta", type=Path, default=None, help="Sökväg till egen K1 v2-rutkatalog.")
    ap.add_argument(
        "--k1-grannar",
        type=Path,
        nargs="*",
        default=(),
        help="Valfria grannrutor (K1 v2-kataloger) runt --k1-ruta.",
    )
    ap.add_argument("--geografi-rot", type=Path, default=None, help="Skrivskyddad geografirot (t.ex. data/lokal/geo).")
    ap.add_argument("--geografi", type=str, default=None, help="Geografi-id (t.ex. goteborg-test).")
    ap.add_argument("--geografi-version", type=str, default=None, help="Valfri geografiversion (t.ex. v1).")
    ap.add_argument("--egen-ruta", type=str, default=None, help="Rutnamn i geografimanifestet för egen ruta.")
    ap.add_argument("--grannrutor", type=str, nargs="*", default=(), help="Valfria grannrutnamn ur geografimanifestet.")
    ap.add_argument("--omrade", type=str, default="kvarter", help="Etikett för området (t.ex. haga).")
    ap.add_argument(
        "--datum",
        type=str,
        nargs="+",
        default=list(A13_DAGSLJUS_GRANSER["sol_datum"]),
        help="Datum (ÅÅÅÅ-MM-DD) för direktsol (förval: 2026-03-20 2026-06-21).",
    )
    ap.add_argument("--mark-steg-m", type=float, default=1.0, help="Terrängtrianguleringens steg i meter (förval: 1.0).")
    ap.add_argument(
        "--grann-mark-steg-m",
        type=float,
        default=None,
        help="Valfritt grövre terrängsteg (m) i yttre grannrutor (vattentätt tensornät; egen ruta ±24 m behåller --mark-steg-m).",
    )
    ap.add_argument("--cellstorlek-m", type=float, default=1.0, help="Flodens dagsljuscellstorlek i meter (förval: 1.0).")
    ap.add_argument("--fasad-steg-m", type=float, default=6.0, help="Steglängd mellan K11-fasadpunkter (förval: 6.0 m).")
    ap.add_argument("--max-vsc-punkter", type=int, default=300, help="Max antal VSC-fasadpunkter (förval: 300, krav >= 200).")
    ap.add_argument("--max-sol-punkter", type=int, default=250, help="Max antal markpunkter för direktsol (förval: 250).")
    ap.add_argument("--kantmarginal-vsc-m", type=float, default=20.0, help="Kantmarginal i meter för VSC-fasadpunkter (förval: 20.0).")
    ap.add_argument("--kantmarginal-sol-m", type=float, default=40.0, help="Kantmarginal i meter för soltimmars markpunkter (förval: 40.0).")
    ap.add_argument("--steg-min", type=float, default=10.0, help="Tidssteg i minuter för direktsol (förval: 10.0).")
    ap.add_argument("--azimutriktningar", type=int, default=STANDARD_K_SOLTIMMAR, help="Antal horisontriktningar K (förval: 180).")
    ap.add_argument("--ut-katalog", type=Path, default=None, help="Katalog för exporterade .rad/.pts/.csv-filer.")
    ap.add_argument(
        "--extern-rtrace-json",
        type=Path,
        default=None,
        help="Valfri JSON-fil med externt körda `rtrace`-värden (`vsc_procent`, `soltimmar_h`).",
    )
    ap.add_argument("--docker-image", type=str, default=STANDARD_RADIANCE_DOCKER_IMAGE, help="Radiance Docker-image.")
    ap.add_argument("--ut-json", type=Path, default=None, help="Skriv K37 JSON-rapport till denna fil.")
    ap.add_argument("--ut-md", type=Path, default=None, help="Skriv Markdown-rapport till denna fil.")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = bygg_parser()
    args = ap.parse_args(argv)

    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if args.k1_ruta is not None:
            egen = args.k1_ruta
            grannar = list(args.k1_grannar)
        elif args.geografi is not None:
            if args.geografi_rot is None or not args.egen_ruta:
                raise ValueError("--geografi kräver --geografi-rot och --egen-ruta.")
            egen, grannar, _ = _losa_geografi_rutor_radiance(
                args.geografi_rot,
                str(args.geografi),
                version=args.geografi_version,
                egen_ruta_namn=str(args.egen_ruta),
                grannrutor_namn=args.grannrutor,
            )
        else:
            raise ValueError("Ange antingen --k1-ruta eller --geografi + --geografi-rot + --egen-ruta.")

        if args.ut_katalog is not None:
            ut_kat = args.ut_katalog
        else:
            temp_ctx = tempfile.TemporaryDirectory(prefix="floden_e4_rad_")
            ut_kat = Path(temp_ctx.name)

        dok = kor_radiance_validering(
            egen,
            grannar=grannar,
            ut_katalog=ut_kat,
            omrade=str(args.omrade),
            datum_lista=list(args.datum),
            mark_steg_m=float(args.mark_steg_m),
            grann_mark_steg_m=(
                float(args.grann_mark_steg_m) if args.grann_mark_steg_m is not None else None
            ),
            cellstorlek_m=float(args.cellstorlek_m),
            fasad_steg_m=float(args.fasad_steg_m),
            max_vsc_punkter=int(args.max_vsc_punkter),
            max_sol_punkter=int(args.max_sol_punkter),
            kantmarginal_vsc_m=float(args.kantmarginal_vsc_m),
            kantmarginal_sol_m=float(args.kantmarginal_sol_m),
            steg_min=float(args.steg_min),
            azimutriktningar=int(args.azimutriktningar),
            extern_rtrace_json=args.extern_rtrace_json,
            docker_image=str(args.docker_image),
        )
    except (FileNotFoundError, ValueError, RuntimeError, json.JSONDecodeError, GeometriFel) as exc:
        print(f"Fel: {exc}", file=sys.stderr)
        return 2
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    md = formatera_radiance_rapport_md(dok)
    if args.ut_json is not None:
        args.ut_json.parent.mkdir(parents=True, exist_ok=True)
        args.ut_json.write_text(
            json.dumps(dok, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
    if args.ut_md is not None:
        args.ut_md.parent.mkdir(parents=True, exist_ok=True)
        args.ut_md.write_text(md, encoding="utf-8")

    print(md)
    if args.ut_json is not None:
        print(f"JSON skriven till: {args.ut_json}")
    if args.ut_md is not None:
        print(f"Markdown skriven till: {args.ut_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
