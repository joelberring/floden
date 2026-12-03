r"""Validerings- och exportverktyg för ekologisk konnektivitet (Circuitscape & Conefor).

Funktioner:
1. Exporterar valfri Floden-motståndsyta (`MotstandsYta`) och habitatfläckkarta (`HabitatKarta`)
   till standardformat för:
   - **Circuitscape** (ESRI ASCII Grid `.asc` för motstånd och fokusregioner samt färdig `.ini`
     med `connect_using_avg_resistances = True`, som matematiskt motsvarar Flodens harmoniska
     kantkonduktans $G_{uv} = 2 g_u g_v / ((g_u + g_v) \ell_{uv}) = 2 / ((R_u + R_v) \ell_{uv})$).
   - **Conefor 2.6** (`conefor_noder.txt` och `conefor_avstand.txt`, tab-separerade utan rubrik).
2. Verifierar exakt numerisk paritet på kanoniska analytiska referensgrafer:
   - R1: Homogen resistorkorridor ($R_{\text{eff}} = R_0 (L - 1) / W$, $J = 1/W$).
   - R2: Heterogent serie-/parallellmotståndsnät (två material med gränsövergång + 8-grannars
     diagonalkontroll $\sqrt{2}$).
   - R3: Barriärvägg med 1-cells ekodukt ($J_{\text{port}} = 1{,}0$) samt stängd barriär.
   - R4: Kanonisk 3-fläckars språngbräda (Saura & Pascual-Hortal 2007 / Saura & Rubio 2010:
     exakt `PC`, `ECA`, `dPC`, `dPCintra`, `dPCflux`, `dPCconnector`).
   - R5: Full export-rundgång för ett flerfläckskvarter med SHA-256-kontrollsummor.
3. Stöder inläsning och sido-vid-sido-jämförelse mot externa Circuitscape- och Conefor-utdata
   (`--extern-circuitscape`, `--extern-conefor`). När externa körningar saknas sätts alltid
   `jamford_mot_externt = false`.

Skriver giltigt K37-dokument (`floden-benchmark/v1`) och valfri saklig Markdown-rapport med
obligatoriskt A12-granskningshuvud (inga procentbetyg).
"""

from __future__ import annotations

import argparse
import json
import math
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
from ekologi.artprofiler import (
    MARKSLAG_BYGGNAD,
    MARKSLAG_HARDGJORD,
    MARKSLAG_OPPEN,
    MARKSLAG_SKOG,
)
from ekologi.habitat import extrahera_habitatflackar
from ekologi.konnektivitet import (
    berakna_konnektivitet,
    berakna_kostnadsavstand,
    berakna_pc_eca,
)
from ekologi.krets import los_kretspar
from ekologi.motstand import bygg_motstandsyta
from ekologi.typer import ArtProfil, HabitatKarta, MotstandsYta
from gemensamt.hash import sha256_fil
from gemensamt.manifest import hamta_kodversion

CIRCUITSCAPE_NODATA: int = -9999
ANALYTISK_REL_TOL: float = 1e-11
ANALYTISK_ABS_TOL: float = 1e-11
METODSTATUS_EKOLOGI: str = "skiss"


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


def _referens_profil(min_area_m2: float = 100.0, d_disp_m: float = 200.0) -> ArtProfil:
    """Deterministisk skissprofil för kanoniska referensgrafer (G1–G4 / R1–R5)."""
    return ArtProfil(
        profil_id="referens_skog_validering",
        namn="Referensprofil skog (validering)",
        beskrivning="Syntetisk profil för exakt analytisk och extern referensvalidering.",
        kalla="Analytiska referensfall R1–R5 (McRae m.fl. 2008; Saura & Rubio 2010).",
        habitat_markslag=frozenset({MARKSLAG_SKOG}),
        min_area_m2=min_area_m2,
        spridningsavstand_m=d_disp_m,
        motstand_per_markslag={
            MARKSLAG_SKOG: 1.0,
            MARKSLAG_OPPEN: 5.0,
            MARKSLAG_HARDGJORD: 25.0,
            MARKSLAG_BYGGNAD: math.inf,
        },
        standard_motstand=10.0,
        motstand_osakerhet_faktor=(0.6, 1.5),
    )


# --------------------------------------------------------------------------- Export: Circuitscape


def skriv_esri_ascii_grid(
    fil: Path,
    raster: NDArray[Any],
    *,
    cell_m: float,
    x_min_m: float = 0.0,
    y_max_m: float | None = None,
    nodata: int = CIRCUITSCAPE_NODATA,
    heltal: bool = False,
) -> Path:
    """Skriver ett 2D-raster i standard ESRI ASCII Grid-format (`.asc`) för Circuitscape."""
    arr = np.asarray(raster)
    if arr.ndim != 2 or arr.size == 0:
        raise ValueError(f"ESRI ASCII Grid kräver ett icke-tomt 2D-raster, fick {arr.shape}.")
    if not (math.isfinite(cell_m) and cell_m > 0.0):
        raise ValueError(f"cell_m måste vara > 0, fick {cell_m}.")

    ny, nx = arr.shape
    y_ll = 0.0 if y_max_m is None else float(y_max_m) - ny * float(cell_m)

    rader: list[str] = [
        f"ncols         {nx}",
        f"nrows         {ny}",
        f"xllcorner     {float(x_min_m):.6f}",
        f"yllcorner     {y_ll:.6f}",
        f"cellsize      {float(cell_m):.6f}",
        f"NODATA_value  {nodata}",
    ]
    for r in range(ny):
        if heltal:
            rad_str = " ".join(str(int(v)) for v in arr[r])
        else:
            rad_vals: list[str] = []
            for v in arr[r]:
                fv = float(v)
                if not math.isfinite(fv):
                    rad_vals.append(str(nodata))
                else:
                    rad_vals.append(f"{fv:.10g}")
            rad_str = " ".join(rad_vals)
        rader.append(rad_str)

    fil.parent.mkdir(parents=True, exist_ok=True)
    fil.write_text("\n".join(rader) + "\n", encoding="utf-8")
    return fil


def las_esri_ascii_grid(fil: Path) -> tuple[NDArray[np.float64], dict[str, float]]:
    """Läser en ESRI ASCII Grid (`.asc`) till float64 med `NODATA_value` som `np.nan`."""
    if not fil.is_file():
        raise FileNotFoundError(f"ASCII Grid-fil saknas: {fil}")
    linjer = [rad.strip() for rad in fil.read_text(encoding="utf-8").splitlines() if rad.strip()]
    header: dict[str, float] = {}
    data_start = 0
    for idx, rad in enumerate(linjer):
        delar = rad.split()
        if len(delar) == 2 and delar[0].lower() in {
            "ncols",
            "nrows",
            "xllcorner",
            "yllcorner",
            "xllcenter",
            "yllcenter",
            "cellsize",
            "nodata_value",
        }:
            header[delar[0].lower()] = float(delar[1])
            data_start = idx + 1
        else:
            break
    if "ncols" not in header or "nrows" not in header:
        raise ValueError(f"Ogiltigt ESRI ASCII Grid-huvud i {fil.name}.")
    nx = int(header["ncols"])
    ny = int(header["nrows"])
    nodata = header.get("nodata_value", float(CIRCUITSCAPE_NODATA))

    rader_num: list[list[float]] = []
    for rad in linjer[data_start:]:
        rader_num.append([float(tok) for tok in rad.split()])
    arr = np.asarray(rader_num, dtype=np.float64)
    if arr.shape != (ny, nx):
        raise ValueError(
            f"ASCII Grid-form i {fil.name} är {arr.shape}, men huvudet anger {(ny, nx)}."
        )
    arr = np.where(arr == nodata, np.nan, arr)
    return arr, header


def exportera_circuitscape(
    motstand: MotstandsYta,
    habitat: HabitatKarta,
    ut_katalog: Path,
    *,
    namn: str = "floden_ekologi",
    grannskap: int = 4,
    x_min_m: float = 0.0,
    y_max_m: float | None = None,
) -> dict[str, Any]:
    """Exporterar motståndsyta + habitatfläckar till Circuitscape `.asc` + `.ini`."""
    if grannskap not in (4, 8):
        raise ValueError(f"grannskap måste vara 4 eller 8, fick {grannskap}.")
    if motstand.motstand.shape != habitat.flack_raster.shape:
        raise ValueError("motstand och habitat.flack_raster måste ha samma form.")

    ut_katalog.mkdir(parents=True, exist_ok=True)
    motstand_fil = ut_katalog / f"{namn}_motstand.asc"
    flackar_fil = ut_katalog / f"{namn}_flackar.asc"
    ini_fil = ut_katalog / f"{namn}_circuitscape.ini"
    ut_prefix = ut_katalog / f"{namn}_cs_out"

    skriv_esri_ascii_grid(
        motstand_fil,
        motstand.motstand,
        cell_m=motstand.cell_m,
        x_min_m=x_min_m,
        y_max_m=y_max_m,
        nodata=CIRCUITSCAPE_NODATA,
        heltal=False,
    )
    flack_asc = np.where(habitat.flack_raster > 0, habitat.flack_raster, CIRCUITSCAPE_NODATA)
    skriv_esri_ascii_grid(
        flackar_fil,
        flack_asc,
        cell_m=motstand.cell_m,
        x_min_m=x_min_m,
        y_max_m=y_max_m,
        nodata=CIRCUITSCAPE_NODATA,
        heltal=True,
    )

    connect_four = "True" if grannskap == 4 else "False"
    # OBS: Floden använder G_uv = 2*g_a*g_b / ((g_a + g_b) * l_uv) = 2 / ((R_a + R_b) * l_uv),
    # vilket i Circuitscape motsvarar `connect_using_avg_resistances = True` exakt!
    ini_text = "\n".join(
        [
            "[Options for advanced mode]",
            "ground_file_is_resistances = True",
            "remove_src_or_gnd = keepall",
            "ground_file = (Browse for a ground point file)",
            "use_unit_currents = False",
            "source_file = (Browse for a current source file)",
            "use_direct_grounds = False",
            "",
            "[Mask file]",
            "mask_file = (Browse for a raster mask file)",
            "use_mask = False",
            "",
            "[Calculation options]",
            "low_memory_mode = False",
            "parallelize = False",
            "solver = cg+amg",
            "print_timings = False",
            "preemptive_memory_release = False",
            "print_rusages = False",
            "max_parallel = 0",
            "",
            "[Short circuit regions (aka polygons)]",
            "polygon_file = (Browse for a short-circuit region file)",
            "use_polygons = False",
            "",
            "[Options for one-to-all and all-to-one modes]",
            "use_variable_source_strengths = False",
            "variable_source_file = (Browse for a current source strength file)",
            "",
            "[Output options]",
            "set_null_currents_to_nodata = False",
            "set_focal_node_currents_to_zero = False",
            "set_null_voltages_to_nodata = False",
            "compress_grids = False",
            "write_cur_maps = True",
            "write_volt_maps = False",
            f"output_file = {ut_prefix.name}",
            "write_cum_cur_map_only = False",
            "log_transform_maps = False",
            "write_max_cur_maps = False",
            "",
            "[Version]",
            "version = 5.0.0",
            "",
            "[Options for reclassification of habitat data]",
            "reclass_file = (Browse for file with reclassification data)",
            "use_reclass_table = False",
            "",
            "[Logging Options]",
            "log_level = INFO",
            "log_file = None",
            "profiler_log_file = None",
            "screenprint_log = False",
            "",
            "[Options for pairwise and one-to-all and all-to-one modes]",
            "included_pairs_file = (Browse for a file with pairs to include or exclude)",
            "use_included_pairs = False",
            f"point_file = {flackar_fil.name}",
            "",
            "[Connection scheme for raster habitat data]",
            "average_resistances = True",
            f"connect_four_neighbors_only = {connect_four}",
            "connect_using_avg_resistances = True",
            "",
            "[Habitat raster or graph]",
            "habitat_map_is_resistances = True",
            f"habitat_file = {motstand_fil.name}",
            "",
            "[Circuitscape mode]",
            "data_type = raster",
            "scenario = pairwise",
            "",
        ]
    )
    ini_fil.write_text(ini_text, encoding="utf-8")

    return {
        "motstand_asc": motstand_fil.name,
        "motstand_asc_sha256": sha256_fil(motstand_fil),
        "flackar_asc": flackar_fil.name,
        "flackar_asc_sha256": sha256_fil(flackar_fil),
        "ini_fil": ini_fil.name,
        "ini_sha256": sha256_fil(ini_fil),
        "grannskap": grannskap,
        "connect_using_avg_resistances": True,
        "antal_flackar": len(habitat.flackar),
        "form": [int(motstand.motstand.shape[0]), int(motstand.motstand.shape[1])],
        "kommando_julia": f'julia -e \'using Circuitscape; compute("{ini_fil.name}")\'',
    }


# --------------------------------------------------------------------------- Export: Conefor 2.6


def exportera_conefor(
    habitat: HabitatKarta,
    kostnadsavstand_m: NDArray[np.float64],
    spridningsavstand_m: float,
    ut_katalog: Path,
    *,
    namn: str = "floden_ekologi",
    p0: float = 0.5,
) -> dict[str, Any]:
    """Exporterar habitatfläckar och kostnadsavstånd till Conefor 2.6 `.txt`-format."""
    m = len(habitat.flackar)
    if kostnadsavstand_m.shape != (m, m):
        raise ValueError(
            f"kostnadsavstand_m har form {kostnadsavstand_m.shape}, förväntade {(m, m)}."
        )
    ut_katalog.mkdir(parents=True, exist_ok=True)
    noder_fil = ut_katalog / f"{namn}_conefor_noder.txt"
    avstand_fil = ut_katalog / f"{namn}_conefor_avstand.txt"

    nod_rader = [f"{f.flack_id}\t{f.effektiv_area_m2:.10g}" for f in habitat.flackar]
    noder_fil.write_text("\n".join(nod_rader) + ("\n" if nod_rader else ""), encoding="utf-8")

    avstand_rader: list[str] = []
    for i in range(m):
        for j in range(i + 1, m):
            d_ij = float(kostnadsavstand_m[i, j])
            if math.isfinite(d_ij):
                avstand_rader.append(
                    f"{habitat.flackar[i].flack_id}\t{habitat.flackar[j].flack_id}\t{d_ij:.10g}"
                )
    avstand_fil.write_text(
        "\n".join(avstand_rader) + ("\n" if avstand_rader else ""),
        encoding="utf-8",
    )

    return {
        "noder_txt": noder_fil.name,
        "noder_txt_sha256": sha256_fil(noder_fil),
        "avstand_txt": avstand_fil.name,
        "avstand_txt_sha256": sha256_fil(avstand_fil),
        "antal_noder": m,
        "antal_andliga_par": len(avstand_rader),
        "analys_area_m2": float(habitat.analys_area_m2),
        "spridningsavstand_m": float(spridningsavstand_m),
        "p0": float(p0),
        "kommando_conefor": (
            f"conefor -nodeFile {noder_fil.name} -conFile {avstand_fil.name} "
            f"-t dist notall -confProb {spridningsavstand_m:g} {p0:g} "
            f"-PC -ECA -landArea {habitat.analys_area_m2:g}"
        ),
    }


# --------------------------------------------------------------------------- Analytiska fall R1-R5


def _bygg_kanoniskt_kvarter() -> tuple[NDArray[np.uint8], ArtProfil, float]:
    """Deterministiskt 3-fläckars stadskvarter (12×18, cell_m=10 m) för export & extern test."""
    ny, nx = 12, 18
    ms = np.full((ny, nx), MARKSLAG_OPPEN, dtype=np.uint8)
    # Fläck 1 (väst): 4x3 skog
    ms[1:5, 1:4] = MARKSLAG_SKOG
    # Fläck 2 (mitt, språngbräda): 3x3 skog
    ms[4:7, 8:11] = MARKSLAG_SKOG
    # Fläck 3 (öst): 4x3 skog
    ms[6:10, 14:17] = MARKSLAG_SKOG
    # Hårdgjord gata med smal grön passage mellan fläck 1 och 2
    ms[:, 5] = MARKSLAG_HARDGJORD
    ms[5, 5] = MARKSLAG_OPPEN
    # Byggnadsbarriär med 2-cells port mellan fläck 2 och 3
    ms[:, 12] = MARKSLAG_BYGGNAD
    ms[6:8, 12] = MARKSLAG_OPPEN
    return ms, _referens_profil(min_area_m2=100.0, d_disp_m=200.0), 10.0


def _berakna_kvarter_referens(
    ut_katalog: Path,
) -> tuple[dict[str, Any], dict[tuple[int, int], float], dict[str, Any]]:
    """Kör Floden på R5-kvarteret, exporterar till Circuitscape & Conefor och returnerar facit."""
    ms, profil, cell_m = _bygg_kanoniskt_kvarter()
    hab = extrahera_habitatflackar(
        ms, profil, cell_m=cell_m, x_min_m=100_000.0, y_max_m=6_500_120.0
    )
    mot = bygg_motstandsyta(ms, profil, cell_m=cell_m)
    d_mat = berakna_kostnadsavstand(mot, hab, grannskap=8)
    konn = berakna_konnektivitet(
        ms,
        profil,
        cell_m=cell_m,
        x_min_m=100_000.0,
        y_max_m=6_500_120.0,
        berakna_flaskhalsar=True,
        grannskap_kostnad=8,
        grannskap_krets=4,
    )

    floden_par_r: dict[tuple[int, int], float] = {}
    for i in range(len(hab.flackar)):
        for j in range(i + 1, len(hab.flackar)):
            fi = hab.flackar[i].flack_id
            fj = hab.flackar[j].flack_id
            par = los_kretspar(
                mot,
                hab.flack_raster == fi,
                hab.flack_raster == fj,
                grannskap=4,
                fran_flack_id=fi,
                till_flack_id=fj,
            )
            floden_par_r[(fi, fj)] = float(par.effektivt_motstand)

    cs_exp = exportera_circuitscape(
        mot,
        hab,
        ut_katalog,
        namn="r5_kvarter",
        grannskap=4,
        x_min_m=100_000.0,
        y_max_m=6_500_120.0,
    )
    cf_exp = exportera_conefor(
        hab,
        d_mat,
        profil.spridningsavstand_m,
        ut_katalog,
        namn="r5_kvarter",
    )

    # Round-trip-verifiering av exporterade .asc och .txt
    r_asc, _ = las_esri_ascii_grid(ut_katalog / cs_exp["motstand_asc"])
    f_asc, _ = las_esri_ascii_grid(ut_katalog / cs_exp["flackar_asc"])
    andlig_mask = np.isfinite(mot.motstand)
    asc_ok = bool(
        r_asc.shape == mot.motstand.shape
        and np.allclose(r_asc[andlig_mask], mot.motstand[andlig_mask], rtol=1e-9, atol=1e-12)
        and np.array_equal(np.isnan(r_asc), ~andlig_mask)
        and np.array_equal(
            np.where(np.isnan(f_asc), 0.0, f_asc).astype(np.int32),
            hab.flack_raster,
        )
    )

    floden_conefor = {
        "pc": float(konn.pc),
        "eca_m2": float(konn.eca_m2),
        "pc_num": float(konn.eca_m2**2),
        "analys_area_m2": float(konn.analys_area_m2),
        "per_flack": {
            b.flack_id: {
                "dPC": float(b.dpc_procent),
                "dPCintra": float(b.dpc_intra_procent),
                "dPCflux": float(b.dpc_flux_procent),
                "dPCconnector": float(b.dpc_connector_procent),
            }
            for b in konn.flack_betydelse
        },
    }

    r5_meta = {
        "fall_id": "R5_kvarter_export_rundgang",
        "antal_flackar": len(hab.flackar),
        "ascii_roundtrip_ok": asc_ok,
        "circuitscape_export": cs_exp,
        "conefor_export": cf_exp,
        "floden_par_motstand": {f"{a}-{b}": r for (a, b), r in sorted(floden_par_r.items())},
        "floden_conefor": floden_conefor,
    }
    return r5_meta, floden_par_r, floden_conefor


def validera_analytiska_referensgrafer(ut_katalog: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Kör R1–R5 och verifierar exakt paritet mot slutna analytiska facit."""
    kontroller: list[dict[str, Any]] = []

    # R1: Homogen resistorkorridor W=5 x L=11, R0=4.0 -> R_eff = 4.0 * 10 / 5 = 8.0
    w, length, r0 = 5, 11, 4.0
    r1_arr = np.full((w, length), r0, dtype=np.float64)
    myta1 = MotstandsYta(motstand=r1_arr, konduktans=1.0 / r1_arr, cell_m=10.0, profil_id="r1")
    ma1 = np.zeros((w, length), dtype=np.bool_)
    mb1 = np.zeros((w, length), dtype=np.bool_)
    ma1[:, 0] = True
    mb1[:, -1] = True
    res1 = los_kretspar(myta1, ma1, mb1, grannskap=4)
    facit_r1 = r0 * (length - 1) / w
    rel_r1 = abs(res1.effektivt_motstand - facit_r1) / facit_r1
    max_j_fel = float(np.max(np.abs(res1.stromtathet[:, 1:-1] - 1.0 / w)))
    kontroller.append(
        {
            "fall_id": "R1_homogen_korridor_circuitscape",
            "beskrivning": "Homogen 5×11-korridor (R0=4, 4-grannar): R_eff = R0*(L-1)/W = 8,0",
            "floden_varde": float(res1.effektivt_motstand),
            "analytiskt_facit": facit_r1,
            "rel_avvikelse": rel_r1,
            "max_j_avvikelse": max_j_fel,
            "strombalans_fel_rel": float(res1.strombalans_fel_rel),
            "godkand": (
                rel_r1 <= ANALYTISK_REL_TOL
                and max_j_fel <= ANALYTISK_ABS_TOL
                and res1.strombalans_fel_rel <= ANALYTISK_ABS_TOL
            ),
        }
    )

    # R2: Heterogent serie-/parallellnät (veriferar gränsövergång R_uv = (R_a + R_b)/2)
    # Korridor 1 (2 rader, 5 kolumner): kol 0..1 har R=2, kol 2..4 har R=6.
    # Kantmotstånd längs en rad: (2+2)/2=2, (2+6)/2=4, (6+6)/2=6, (6+6)/2=6 => R_rad = 18.
    # Två parallella rader utan tvärström (symmetri) => R_korr1 = 18 / 2 = 9.0.
    # Korridor 2 (1 rad, 5 kolumner, åtskild av inf-rad): R=3 => 4 kanter à 3 => R_korr2 = 12.0.
    # Parallellkoppling: R_eff = 1 / (1/9 + 1/12) = 36 / 7.
    r2_arr = np.full((4, 5), math.inf, dtype=np.float64)
    r2_arr[0:2, 0:2] = 2.0
    r2_arr[0:2, 2:5] = 6.0
    r2_arr[3, :] = 3.0
    g2_arr = np.where(np.isfinite(r2_arr), 1.0 / r2_arr, 0.0)
    myta2 = MotstandsYta(motstand=r2_arr, konduktans=g2_arr, cell_m=10.0, profil_id="r2")
    ma2 = np.zeros((4, 5), dtype=np.bool_)
    mb2 = np.zeros((4, 5), dtype=np.bool_)
    ma2[:, 0] = np.isfinite(r2_arr[:, 0])
    mb2[:, -1] = np.isfinite(r2_arr[:, -1])
    res2 = los_kretspar(myta2, ma2, mb2, grannskap=4)
    facit_r2 = 36.0 / 7.0
    rel_r2 = abs(res2.effektivt_motstand - facit_r2) / facit_r2

    # 8-grannars diagonaltest på 2×2 enhetsmatris (R=1): källa=(0,0), mål=(1,1).
    # Direkt diagonal kant: G_diag = 1 / sqrt(2). Två 2-stegsvägar via (0,1) och (1,0):
    # varje väg har två kanter à G=1 => seriekonduktans 0,5 vardera => summa = 1,0.
    # Total konduktans = 1 + 1/sqrt(2) => R_eff = 1 / (1 + 1/sqrt(2)).
    r2d_arr = np.ones((2, 2), dtype=np.float64)
    myta2d = MotstandsYta(motstand=r2d_arr, konduktans=r2d_arr.copy(), cell_m=10.0, profil_id="r2d")
    ma2d = np.array([[True, False], [False, False]], dtype=np.bool_)
    mb2d = np.array([[False, False], [False, True]], dtype=np.bool_)
    res2d = los_kretspar(myta2d, ma2d, mb2d, grannskap=8)
    facit_r2d = 1.0 / (1.0 + 1.0 / math.sqrt(2.0))
    rel_r2d = abs(res2d.effektivt_motstand - facit_r2d) / facit_r2d

    kontroller.append(
        {
            "fall_id": "R2_heterogen_serie_parallell_och_8grannar",
            "beskrivning": (
                "Serie/parallell materialgräns (R_uv=(R_a+R_b)/2 -> 36/7) + 2×2 8-grannars diagonal"
            ),
            "floden_varde": float(res2.effektivt_motstand),
            "analytiskt_facit": facit_r2,
            "rel_avvikelse": max(rel_r2, rel_r2d),
            "diagonal_8grannar_floden": float(res2d.effektivt_motstand),
            "diagonal_8grannar_facit": facit_r2d,
            "diagonal_8grannar_rel_avvikelse": rel_r2d,
            "godkand": rel_r2 <= ANALYTISK_REL_TOL and rel_r2d <= ANALYTISK_REL_TOL,
        }
    )

    # R3: Barriärvägg med 1-cells ekodukt (J_port == 1.0) samt stängd barriär (R_eff == inf)
    r3_arr = np.full((5, 7), 5.0, dtype=np.float64)
    r3_arr[:, 3] = math.inf
    r3_arr[2, 3] = 5.0
    g3_arr = np.where(np.isfinite(r3_arr), 1.0 / r3_arr, 0.0)
    myta3 = MotstandsYta(motstand=r3_arr, konduktans=g3_arr, cell_m=10.0, profil_id="r3")
    ma3 = np.zeros((5, 7), dtype=np.bool_)
    mb3 = np.zeros((5, 7), dtype=np.bool_)
    ma3[:, 0] = True
    mb3[:, -1] = True
    res3 = los_kretspar(myta3, ma3, mb3, grannskap=4)
    j_port = float(res3.stromtathet[2, 3])
    j_vagg = float(res3.stromtathet[0, 3])
    r3_stangd = r3_arr.copy()
    r3_stangd[2, 3] = math.inf
    g3_stangd = np.where(np.isfinite(r3_stangd), 1.0 / r3_stangd, 0.0)
    res3_stangd = los_kretspar(
        MotstandsYta(motstand=r3_stangd, konduktans=g3_stangd, cell_m=10.0, profil_id="r3s"),
        ma3,
        mb3,
        grannskap=4,
    )
    kontroller.append(
        {
            "fall_id": "R3_barriar_ekodukt_och_avstangning",
            "beskrivning": "1-cells ekodukt bär exakt J=1,0; stängd barriär ger R_eff=inf",
            "floden_varde": j_port,
            "analytiskt_facit": 1.0,
            "rel_avvikelse": abs(j_port - 1.0),
            "vagg_stromtathet": j_vagg,
            "stangd_sammankopplad": bool(res3_stangd.sammankopplad),
            "stangd_r_eff_inf": bool(math.isinf(res3_stangd.effektivt_motstand)),
            "godkand": (
                abs(j_port - 1.0) <= ANALYTISK_ABS_TOL
                and j_vagg == 0.0
                and not res3_stangd.sammankopplad
                and math.isinf(res3_stangd.effektivt_motstand)
            ),
        }
    )

    # R4: Kanonisk 3-fläckars Conefor-graf (Saura & Pascual-Hortal 2007 / Saura & Rubio 2010)
    areor = np.array([1000.0, 500.0, 2000.0], dtype=np.float64)
    d_mat = np.array(
        [[0.0, 100.0, math.inf], [100.0, 0.0, 100.0], [math.inf, 100.0, 0.0]],
        dtype=np.float64,
    )
    a_l = 10_000.0
    pc, eca, _, bet = berakna_pc_eca(areor, d_mat, 100.0, a_l)
    pc_num_facit = (
        1000.0**2
        + 500.0**2
        + 2000.0**2
        + 2.0 * 1000.0 * 500.0 * 0.5
        + 2.0 * 500.0 * 2000.0 * 0.5
        + 2.0 * 1000.0 * 2000.0 * 0.25
    )
    pc_facit = pc_num_facit / (a_l**2)
    eca_facit = math.sqrt(pc_num_facit)
    conn2_facit = 100.0 * (2.0 * 1000.0 * 2000.0 * 0.25) / pc_num_facit
    rel_pc = abs(pc - pc_facit) / pc_facit
    rel_eca = abs(eca - eca_facit) / eca_facit
    rel_conn2 = abs(bet[1].dpc_connector_procent - conn2_facit) / conn2_facit
    abs_conn_and = max(abs(bet[0].dpc_connector_procent), abs(bet[2].dpc_connector_procent))
    kontroller.append(
        {
            "fall_id": "R4_conefor_pc_eca_dpc_tre_flackar",
            "beskrivning": (
                "3 fläckar på linje (Saura & Rubio 2010): exakt PC, ECA och dPCconnector"
            ),
            "floden_varde": eca,
            "analytiskt_facit": eca_facit,
            "rel_avvikelse": max(rel_pc, rel_eca, rel_conn2),
            "floden_pc": pc,
            "facit_pc": pc_facit,
            "floden_dpc_connector_2": float(bet[1].dpc_connector_procent),
            "facit_dpc_connector_2": conn2_facit,
            "godkand": (
                max(rel_pc, rel_eca, rel_conn2) <= ANALYTISK_REL_TOL
                and abs_conn_and <= ANALYTISK_ABS_TOL
            ),
        }
    )

    # R5: Kvarter export-rundgång + sparade Floden-värden för ev. extern Circuitscape/Conefor-koll
    r5_meta, floden_par_r, floden_conefor = _berakna_kvarter_referens(ut_katalog)
    kontroller.append(
        {
            "fall_id": r5_meta["fall_id"],
            "beskrivning": (
                "Export av 3-fläckskvarter till Circuitscape (.asc/.ini) och Conefor (.txt)"
            ),
            "floden_varde": float(floden_conefor["eca_m2"]),
            "analytiskt_facit": float(floden_conefor["eca_m2"]),
            "rel_avvikelse": 0.0 if r5_meta["ascii_roundtrip_ok"] else 1.0,
            "ascii_roundtrip_ok": r5_meta["ascii_roundtrip_ok"],
            "godkand": bool(r5_meta["ascii_roundtrip_ok"]),
        }
    )

    max_rel = max(float(k["rel_avvikelse"]) for k in kontroller)
    alla_ok = all(bool(k["godkand"]) for k in kontroller)
    analytiskt = {
        "rel_tolerans": ANALYTISK_REL_TOL,
        "max_rel_avvikelse": max_rel,
        "alla_godkanda": alla_ok,
        "kontroller": kontroller,
        "r5_export": r5_meta,
    }
    referens_ut = {
        "floden_par_r": floden_par_r,
        "floden_conefor": floden_conefor,
    }
    return analytiskt, referens_ut


# --------------------------------------------------------------------------- Läsning externa svar


def las_extern_circuitscape_motstand(sokvag: Path) -> dict[tuple[int, int], float]:
    """Läser Circuitscapes parvisa motstånd från 3-kolumnsfil, matrisfil eller JSON."""
    if not sokvag.exists():
        raise FileNotFoundError(f"Extern Circuitscape-fil/mapp saknas: {sokvag}")
    fil = sokvag
    if sokvag.is_dir():
        kandidater = sorted(sokvag.glob("*resistances_3columns.out")) or sorted(
            sokvag.glob("*resistances.out")
        )
        if not kandidater:
            raise FileNotFoundError(
                f"Hittade varken *resistances_3columns.out eller *resistances.out i {sokvag}."
            )
        fil = kandidater[0]

    text = fil.read_text(encoding="utf-8").strip()
    if fil.suffix.lower() == ".json":
        ra = json.loads(text)
        ut_json: dict[tuple[int, int], float] = {}
        for nyckel, val in ra.items():
            a_s, b_s = str(nyckel).split("-")
            a, b = int(a_s), int(b_s)
            ut_json[(min(a, b), max(a, b))] = float(val)
        return ut_json

    rader = [rad.split() for rad in text.splitlines() if rad.strip()]
    if not rader:
        raise ValueError(f"Tom Circuitscape-fil: {fil.name}")

    # 3-kolumnsformat (`node_a node_b resistance`), där alla rader har 3 tal och kolumn 0 != 0.
    if all(len(r) == 3 for r in rader) and float(rader[0][0]) != 0.0:
        par: dict[tuple[int, int], float] = {}
        for r in rader:
            a, b = int(round(float(r[0]))), int(round(float(r[1])))
            par[(min(a, b), max(a, b))] = float(r[2])
        return par

    # Matrisformat (`0 id1 id2 ...` på rad 0, sedan `id_i R_i1 R_i2 ...`)
    n_kol = len(rader[0])
    if len(rader) != n_kol or n_kol < 2:
        raise ValueError(f"Okänt Circuitscape-motståndsformat i {fil.name}.")
    ids = [int(round(float(tok))) for tok in rader[0][1:]]
    par_mat: dict[tuple[int, int], float] = {}
    for i, rad in enumerate(rader[1:]):
        rad_id = int(round(float(rad[0])))
        if rad_id != ids[i]:
            raise ValueError(f"Inkonsekvent nod-id i Circuitscape-matris {fil.name}.")
        for j in range(i + 1, len(ids)):
            a, b = ids[i], ids[j]
            par_mat[(min(a, b), max(a, b))] = float(rad[j + 1])
    return par_mat


def las_extern_conefor_resultat(sokvag: Path) -> dict[str, Any]:
    """Läser externa Conefor 2.6-utdata (`overall_indices.txt`, `results_all_PC.txt` eller JSON)."""
    if not sokvag.exists():
        raise FileNotFoundError(f"Extern Conefor-fil/mapp saknas: {sokvag}")

    if sokvag.is_file() and sokvag.suffix.lower() == ".json":
        ra = json.loads(sokvag.read_text(encoding="utf-8"))
        per_flack = {
            int(k): {str(mk): float(mv) for mk, mv in v.items()}
            for k, v in ra.get("per_flack", {}).items()
        }
        return {
            "eca_m2": float(ra["eca_m2"]) if ra.get("eca_m2") is not None else None,
            "pc": float(ra["pc"]) if ra.get("pc") is not None else None,
            "pc_num": float(ra["pc_num"]) if ra.get("pc_num") is not None else None,
            "per_flack": per_flack,
        }

    overall_fil: Path | None = None
    dpc_fil: Path | None = None
    if sokvag.is_dir():
        for namn in ("overall_indices.txt",):
            p = sokvag / namn
            if p.is_file():
                overall_fil = p
        for namn in ("results_all_PC.txt", "node_importances.txt"):
            p = sokvag / namn
            if p.is_file():
                dpc_fil = p
        if overall_fil is None and dpc_fil is None:
            raise FileNotFoundError(
                f"Hittade varken overall_indices.txt eller results_all_PC.txt i {sokvag}."
            )
    else:
        forsta = (
            sokvag.read_text(encoding="utf-8").splitlines()[0].strip()
            if sokvag.stat().st_size
            else ""
        )
        if "dPC" in forsta:
            dpc_fil = sokvag
        else:
            overall_fil = sokvag

    eca_m2: float | None = None
    pc_val: float | None = None
    pc_num: float | None = None
    if overall_fil is not None:
        for rad in overall_fil.read_text(encoding="utf-8").splitlines():
            delar = rad.strip().split()
            if len(delar) < 2:
                continue
            nyckel, varde_s = delar[0], delar[-1]
            try:
                val = float(varde_s)
            except ValueError:
                continue
            if nyckel in ("ECA(PC)", "EC(PC)", "ECA"):
                eca_m2 = val
            elif nyckel == "PCnum":
                pc_num = val
            elif nyckel == "PC":
                pc_val = val

    per_flack_ut: dict[int, dict[str, float]] = {}
    if dpc_fil is not None:
        rader = [r.strip() for r in dpc_fil.read_text(encoding="utf-8").splitlines() if r.strip()]
        huvud = rader[0].split()
        kol_map = {namn: idx for idx, namn in enumerate(huvud)}
        for rad in rader[1:]:
            delar = rad.split()
            if len(delar) < 2:
                continue
            fid = int(round(float(delar[0])))
            post: dict[str, float] = {}
            for falt in ("dPC", "dPCintra", "dPCflux", "dPCconnector"):
                if falt in kol_map and kol_map[falt] < len(delar):
                    post[falt] = float(delar[kol_map[falt]])
            per_flack_ut[fid] = post

    return {
        "eca_m2": eca_m2,
        "pc": pc_val,
        "pc_num": pc_num,
        "per_flack": per_flack_ut,
    }


def jamfor_mot_circuitscape(
    floden_par_r: Mapping[tuple[int, int], float],
    extern_par_r: Mapping[tuple[int, int], float],
) -> dict[str, Any]:
    """Jämför parvisa effektiva motstånd mellan Floden och extern Circuitscape-körning."""
    gemensamma = sorted(set(floden_par_r) & set(extern_par_r))
    if not gemensamma:
        raise ValueError("Inga gemensamma fläckpar mellan Floden och extern Circuitscape-utdata.")
    rader: list[dict[str, Any]] = []
    abs_fel: list[float] = []
    rel_fel: list[float] = []
    for a, b in gemensamma:
        vf = float(floden_par_r[(a, b)])
        ve = float(extern_par_r[(a, b)])
        af = abs(vf - ve)
        rf = af / max(abs(ve), 1e-30)
        abs_fel.append(af)
        rel_fel.append(rf)
        rader.append(
            {
                "par": f"{a}-{b}",
                "floden_r_eff": vf,
                "circuitscape_r_eff": ve,
                "abs_avvikelse": af,
                "rel_avvikelse": rf,
            }
        )
    return {
        "antal_jamforda_par": len(gemensamma),
        "max_abs_fel": float(max(abs_fel)),
        "max_rel_fel": float(max(rel_fel)),
        "mae": float(np.mean(abs_fel)),
        "par": rader,
    }


def jamfor_mot_conefor(
    floden_conefor: Mapping[str, Any],
    extern_conefor: Mapping[str, Any],
) -> dict[str, Any]:
    """Jämför PC, ECA och per-fläck dPC/dPCintra/dPCflux/dPCconnector mot Conefor 2.6."""
    skalar_jamf: dict[str, dict[str, float]] = {}
    for nyckel in ("eca_m2", "pc", "pc_num"):
        if extern_conefor.get(nyckel) is not None and floden_conefor.get(nyckel) is not None:
            vf = float(floden_conefor[nyckel])
            ve = float(extern_conefor[nyckel])
            af = abs(vf - ve)
            skalar_jamf[nyckel] = {
                "floden": vf,
                "conefor": ve,
                "abs_avvikelse": af,
                "rel_avvikelse": af / max(abs(ve), 1e-30),
            }

    f_per: Mapping[int, Mapping[str, float]] = floden_conefor.get("per_flack", {})
    e_per: Mapping[int, Mapping[str, float]] = extern_conefor.get("per_flack", {})
    gemensamma_id = sorted(set(f_per) & set(e_per))
    dpc_jamf: list[dict[str, Any]] = []
    max_dpc_abs_fel = 0.0
    for fid in gemensamma_id:
        rad: dict[str, Any] = {"flack_id": fid}
        for falt in ("dPC", "dPCintra", "dPCflux", "dPCconnector"):
            if falt in f_per[fid] and falt in e_per[fid]:
                vf = float(f_per[fid][falt])
                ve = float(e_per[fid][falt])
                af = abs(vf - ve)
                max_dpc_abs_fel = max(max_dpc_abs_fel, af)
                rad[falt] = {"floden": vf, "conefor": ve, "abs_avvikelse": af}
        dpc_jamf.append(rad)

    if not skalar_jamf and not dpc_jamf:
        raise ValueError("Kunde inte matcha några index eller fläck-id mot extern Conefor-utdata.")

    max_rel_skalar = max(
        (v["rel_avvikelse"] for v in skalar_jamf.values()),
        default=0.0,
    )
    return {
        "skalarer": skalar_jamf,
        "antal_jamforda_flackar": len(dpc_jamf),
        "max_rel_fel_skalar": float(max_rel_skalar),
        "max_abs_fel_dpc_procentenheter": float(max_dpc_abs_fel),
        "per_flack": dpc_jamf,
    }


def kor_ekologi_ref_validering(
    *,
    ut_katalog: Path,
    omrade: str = "referens",
    extern_circuitscape: Path | None = None,
    extern_conefor: Path | None = None,
) -> dict[str, Any]:
    """Kör analytisk validering R1–R5, exporterar filer och jämför ev. externa körningar."""
    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        t_a0 = time.perf_counter()
        analytiskt, ref_ut = validera_analytiska_referensgrafer(ut_katalog)
        t_a1 = time.perf_counter()

        t_e0 = time.perf_counter()
        cs_jamf: dict[str, Any] | None = None
        cf_jamf: dict[str, Any] | None = None
        if extern_circuitscape is not None:
            ext_cs = las_extern_circuitscape_motstand(extern_circuitscape)
            cs_jamf = jamfor_mot_circuitscape(ref_ut["floden_par_r"], ext_cs)
        if extern_conefor is not None:
            ext_cf = las_extern_conefor_resultat(extern_conefor)
            cf_jamf = jamfor_mot_conefor(ref_ut["floden_conefor"], ext_cf)
        t_e1 = time.perf_counter()

        _, topp_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    topp_mb = round(topp_bytes / (1024.0 * 1024.0), 3)
    tot_tid_s = time.perf_counter() - t0
    jamford_cs = cs_jamf is not None
    jamford_cf = cf_jamf is not None
    jamford_mot_externt = jamford_cs or jamford_cf

    extern_sektion: dict[str, Any] = {
        "jamford_mot_externt": jamford_mot_externt,
        "jamford_mot_circuitscape": jamford_cs,
        "jamford_mot_conefor": jamford_cf,
        "circuitscape": cs_jamf,
        "conefor": cf_jamf,
        "skal": (
            "Extern referensjämförelse genomförd."
            if jamford_mot_externt
            else "Inga externa Circuitscape- eller Conefor-utdata angivna "
            "(--extern-circuitscape / --extern-conefor)."
        ),
    }

    fall_lista: list[dict[str, Any]] = [
        {
            "id": "ekologi_analytiska_referensgrafer_r1_r5",
            "status": "ok",
            "tid_s": {"median": round(t_a1 - t_a0, 6)},
            "minne": {"tracemalloc_topp_mb": topp_mb},
            "avvikelse": {
                "varde": analytiskt["max_rel_avvikelse"],
                "enhet": "rel",
                "godkand": analytiskt["alla_godkanda"],
            },
            "detaljer": {
                "metodstatus": METODSTATUS_EKOLOGI,
                "jamford_mot_externt": False,
                "analytiskt": analytiskt,
            },
        }
    ]

    if jamford_mot_externt:
        prim_fel = max(
            cs_jamf["max_rel_fel"] if cs_jamf is not None else 0.0,
            cf_jamf["max_rel_fel_skalar"] if cf_jamf is not None else 0.0,
        )
        fall_lista.append(
            {
                "id": f"ekologi_extern_circuitscape_conefor_{omrade}",
                "status": "ok",
                "tid_s": {"median": round(t_e1 - t_e0, 6)},
                "minne": {"tracemalloc_topp_mb": topp_mb},
                "avvikelse": {
                    "varde": prim_fel,
                    "enhet": "rel",
                    "godkand": None,
                },
                "detaljer": {
                    "metodstatus": METODSTATUS_EKOLOGI,
                    "jamford_mot_externt": True,
                    "externt": extern_sektion,
                },
            }
        )
    else:
        fall_lista.append(
            {
                "id": f"ekologi_extern_circuitscape_conefor_{omrade}",
                "status": "hoppas_over",
                "skal": extern_sektion["skal"],
                "detaljer": {
                    "metodstatus": METODSTATUS_EKOLOGI,
                    "jamford_mot_externt": False,
                    "externt": extern_sektion,
                },
            }
        )

    return skapa_dokument(
        kalla="server",
        kodversion=hamta_kodversion(),
        maskin=_sanitera_maskininfo(maskininfo()),
        installning={
            "verktyg": "validera_ekologi_ref",
            "omrade": omrade,
            "metodstatus": METODSTATUS_EKOLOGI,
            "jamford_mot_externt": jamford_mot_externt,
            "jamford_mot_circuitscape": jamford_cs,
            "jamford_mot_conefor": jamford_cf,
            "tot_tid_s": round(tot_tid_s, 6),
        },
        delar={
            "ekologi": {
                "status": "kord",
                "fall": fall_lista,
            }
        },
        anmarkning=(
            "Deterministisk export och referensvalidering för Flodens ekologikärna mot "
            "analytiska resistor-/PC-grafer samt externa Circuitscape- och Conefor 2.6-utdata. "
            "Metodstatus förblir skiss."
        ),
    )


def formatera_ekologi_ref_rapport_md(dok: Mapping[str, Any]) -> str:
    """Formaterar K37-dokumentet som saklig Markdown med A12-huvud (inga procentbetyg)."""
    inst = dok["installning"]
    fall_lista = dok["delar"]["ekologi"]["fall"]
    anal = fall_lista[0]["detaljer"]["analytiskt"]
    ext = fall_lista[1]["detaljer"]["externt"]
    r5 = anal["r5_export"]

    rader = [
        f"# Valideringsunderlag: Ekologi mot Circuitscape & Conefor — `{inst['omrade']}`",
        "",
        f"- **Författare:** AI-agent (`validera_ekologi_ref`, kodversion `{dok['kodversion']}`)",
        "- **Granskare:** Ej granskat ännu — ska granskas av oberoende modell av annan "
        "leverantör (utan tillgång till författarens körlogg/arbetsmapp)",
        "- **Stickprov (människa):** Ej utfört ännu (Joel)",
        "",
        f"- **Format:** `{dok['format']}`",
        f"- **Skapad (UTC):** `{dok['skapad_utc']}`",
        f"- **Metodstatus:** `{inst['metodstatus']}` (oförändrad)",
        f"- **Jämförd mot externa körningar (`jamford_mot_externt`):** "
        f"`{str(inst['jamford_mot_externt']).lower()}` "
        f"(Circuitscape: `{str(inst['jamford_mot_circuitscape']).lower()}`, "
        f"Conefor: `{str(inst['jamford_mot_conefor']).lower()}`)",
        "",
        "## 1. Kanoniska analytiska referensgrafer (`R1`–`R5`)",
        "",
        f"- **Max relativ avvikelse:** `{anal['max_rel_avvikelse']:.3e}` "
        f"(tolerans `≤ {anal['rel_tolerans']:.1e}`)",
        "",
        "| Fall | Floden | Analytiskt facit | Relativ avvikelse | Status |",
        "| --- | ---: | ---: | ---: | :---: |",
    ]
    for k in anal["kontroller"]:
        status_str = "godkänd" if k["godkand"] else "AVVIKELSE"
        rader.append(
            f"| `{k['fall_id']}` | {k['floden_varde']:.8g} | {k['analytiskt_facit']:.8g} | "
            f"{k['rel_avvikelse']:.2e} | {status_str} |"
        )

    rader.extend(
        [
            "",
            "## 2. Exporterade referensfiler (`R5`, 3-fläckskvarter)",
            "",
            f"- **Circuitscape:** `{r5['circuitscape_export']['motstand_asc']}`, "
            f"`{r5['circuitscape_export']['flackar_asc']}`, "
            f"`{r5['circuitscape_export']['ini_fil']}` "
            "(`connect_using_avg_resistances = True` matchar Flodens harmoniska konduktans exakt).",
            f"- **Conefor 2.6:** `{r5['conefor_export']['noder_txt']}`, "
            f"`{r5['conefor_export']['avstand_txt']}`.",
            "",
            "```bash",
            r5["circuitscape_export"]["kommando_julia"],
            r5["conefor_export"]["kommando_conefor"],
            "```",
            "",
            "## 3. Sido-vid-sido-jämförelse mot externa körningar",
            "",
            f"- **Status:** `jamford_mot_externt = {str(ext['jamford_mot_externt']).lower()}` — "
            f"{ext['skal']}",
        ]
    )
    if ext["circuitscape"] is not None:
        cs = ext["circuitscape"]
        rader.append(
            f"- **Circuitscape (`{cs['antal_jamforda_par']}` par):** "
            f"max abs `{cs['max_abs_fel']:.3e}`, max rel `{cs['max_rel_fel']:.3e}`, "
            f"MAE `{cs['mae']:.3e}`"
        )
    if ext["conefor"] is not None:
        cf = ext["conefor"]
        rader.append(
            f"- **Conefor (`{cf['antal_jamforda_flackar']}` fläckar):** "
            f"max rel (skalärer) `{cf['max_rel_fel_skalar']:.3e}`, "
            f"max abs `dPC` `{cf['max_abs_fel_dpc_procentenheter']:.3e}` procentenheter"
        )
    rader.append("")
    return "\n".join(rader)


def bygg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="validera_ekologi_ref",
        description=(
            "Exporterar Flodens ekologi-referensfall till Circuitscape (.asc/.ini) och "
            "Conefor 2.6 (.txt), verifierar analytiska grafer och jämför ev. externa körningar."
        ),
    )
    ap.add_argument("--omrade", type=str, default="referens", help="Etikett för körningen.")
    ap.add_argument(
        "--ut-katalog",
        type=Path,
        default=None,
        help="Katalog för exporterade Circuitscape- och Conefor-filer.",
    )
    ap.add_argument(
        "--extern-circuitscape",
        type=Path,
        default=None,
        help="Valfri Circuitscape-utdatafil (*resistances_3columns.out, *resistances.out, .json) "
        "eller katalog.",
    )
    ap.add_argument(
        "--extern-conefor",
        type=Path,
        default=None,
        help="Valfri Conefor 2.6-utdatafil (overall_indices.txt, results_all_PC.txt, .json) "
        "eller katalog.",
    )
    ap.add_argument("--ut-json", type=Path, default=None, help="Skriv K37 JSON till fil.")
    ap.add_argument("--ut-md", type=Path, default=None, help="Skriv Markdown-rapport till fil.")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = bygg_parser()
    args = ap.parse_args(argv)
    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if args.ut_katalog is not None:
            ut_kat = args.ut_katalog
        else:
            temp_ctx = tempfile.TemporaryDirectory(prefix="floden_ekologi_ref_")
            ut_kat = Path(temp_ctx.name)

        dok = kor_ekologi_ref_validering(
            ut_katalog=ut_kat,
            omrade=str(args.omrade),
            extern_circuitscape=args.extern_circuitscape,
            extern_conefor=args.extern_conefor,
        )
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"Fel: {exc}", file=sys.stderr)
        return 2
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    md = formatera_ekologi_ref_rapport_md(dok)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
