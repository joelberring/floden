"""Delade opaque-box hjälpmedel för `tests/surrogat_e2e/`."""

from __future__ import annotations

import ast
import json
import os
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

from gemensamt.hash import sha256_fil
from surrogat import MotorIndata
from testsvit.k1_io import (
    EPSG_SWEREF99_1800,
    GeoTransformInfo,
    skriv_geotiff,
    skriv_k1_recept,
)

REPO_ROT = Path(__file__).resolve().parents[2]

SKYDDADE_BASLINJE_SHA256: dict[str, str] = {
    "docs/DATAKONTRAKT.md": "1d30cbc7674b136899bd3a4edf21cf3b5ea88379a76659c35cd33ce18e0eb288",
    "docs/BESLUT.md": "501494ca618c2e061fff23c893b4f2e9eebf7e44e6c9f703d8050ae06c0b5506",
    "data/mcp/metodstatus.toml": "60f1116bda44081b880ff96d0082251c75a037383f42f7968a9595990dc5fd72",
    "pyproject.toml": "529a062b8ab58694b06c5c46781e1da41b3b82f655c2eca0bdcc7b86b301c4dd",
}

A1_INDATA_MAPP = REPO_ROT / "testsvit" / "A1_enkel_sanka" / "indata"
A1_FACIT_FIL = REPO_ROT / "testsvit" / "A1_enkel_sanka" / "facit" / "facit.json"
GULDHEDEN_MANIFEST_FIL = (
    REPO_ROT / "data" / "lokal" / "geo" / "goteborg-guldheden" / "v2" / "manifest.json"
)
GULDHEDEN_RUTA_NAMN = "mm_-209500_6412000"


def guldheden_tile_dir() -> Path | None:
    """Returnerar sökväg till `goteborg-guldheden@v2` `mm_-209500_6412000` om den finns lokalt."""
    if not GULDHEDEN_MANIFEST_FIL.is_file():
        return None
    try:
        manifest = json.loads(GULDHEDEN_MANIFEST_FIL.read_text(encoding="utf-8"))
        k1_sha = manifest["lager"]["k1_rutnat"]["sha256"]
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(k1_sha, str) or not k1_sha.strip():
        return None
    ruta_mapp = REPO_ROT / "data" / "lokal" / "geo" / "_lager" / k1_sha / GULDHEDEN_RUTA_NAMN
    if not ruta_mapp.is_dir():
        return None
    for filnamn in ("mark.tif", "osakerhet.tif", "markslag.tif"):
        if not (ruta_mapp / filnamn).is_file():
            return None
    return ruta_mapp


def lokal_geo_tillganglig() -> bool:
    """Returnerar `True` endast när `goteborg-guldheden@v2` `mm_-209500_6412000` finns på disk."""
    return guldheden_tile_dir() is not None


def hamta_paketmoduler(paketnamn: str) -> set[str]:
    """Returnerar paketnamn och alla dess `.py`-undermoduler under `src/<paketnamn>/`."""
    paketmapp = REPO_ROT / "src" / paketnamn
    moduler = {paketnamn}
    if not paketmapp.is_dir():
        return moduler
    for pyfil in paketmapp.rglob("*.py"):
        if pyfil.name == "__init__.py":
            continue
        rel = pyfil.relative_to(REPO_ROT / "src").with_suffix("")
        moduler.add(".".join(rel.parts))
    return moduler


def skanna_otillatna_importer(
    malmapp: Path = REPO_ROT / "src" / "surrogat",
    forbjudna_paket: Sequence[str] = ("webb", "floden_mcp"),
) -> list[str]:
    """AST-skannar `.py`-filer efter importer från förbjudna toppaket."""
    forbjudna_rot = frozenset(forbjudna_paket)
    overtramp: list[str] = []
    for pyfil in sorted(malmapp.rglob("*.py")):
        trad = ast.parse(pyfil.read_text(encoding="utf-8"), filename=str(pyfil))
        rel = pyfil.relative_to(REPO_ROT).as_posix()
        for nod in ast.walk(trad):
            if isinstance(nod, ast.Import):
                for alias in nod.names:
                    rot = alias.name.split(".", 1)[0]
                    if rot in forbjudna_rot:
                        overtramp.append(f"{rel}:{nod.lineno} import {alias.name}")
            elif isinstance(nod, ast.ImportFrom) and nod.module:
                rot = nod.module.split(".", 1)[0]
                if rot in forbjudna_rot:
                    overtramp.append(f"{rel}:{nod.lineno} from {nod.module} import ...")
    return overtramp


def verifiera_skyddade_baslinjehashar() -> dict[str, tuple[str, str]]:
    """Returnerar `{relpath: (forvantad_sha256, faktisk_sha256)}` för alla avvikande filer."""
    avvikelser: dict[str, tuple[str, str]] = {}
    for rel, forvantad in SKYDDADE_BASLINJE_SHA256.items():
        fil = REPO_ROT / rel
        faktisk = sha256_fil(fil) if fil.is_file() else "<SAKNAS>"
        if faktisk != forvantad:
            avvikelser[rel] = (forvantad, faktisk)
    return avvikelser


def bygg_syntetisk_motor_indata(
    *,
    bredd: int = 16,
    hojd: int = 16,
    pixelstorlek_m: float = 1.0,
    x_min: float = 150000.0,
    y_max: float = 6576016.0,
    mark_z: NDArray[np.float32] | None = None,
    osakerhet_z: NDArray[np.float32] | None = None,
    markslag: NDArray[np.uint8] | None = None,
    k1_mapp: Path | None = None,
) -> MotorIndata:
    """Bygger en deterministisk syntetisk `MotorIndata` (default: sluttande sänka i EPSG:3011)."""
    if mark_z is None:
        rader = np.arange(hojd, dtype=np.float32)[:, np.newaxis]
        kols = np.arange(bredd, dtype=np.float32)[np.newaxis, :]
        # Sluttande plan mot centrum med en tydlig sänka i mitten
        z = 11.0 + 0.02 * (rader + kols)
        c_r0, c_r1 = hojd // 2 - 2, hojd // 2 + 2
        c_k0, c_k1 = bredd // 2 - 2, bredd // 2 + 2
        z[c_r0:c_r1, c_k0:c_k1] = 10.0
        z_arr = z.astype(np.float32)
    else:
        z_arr = np.asarray(mark_z, dtype=np.float32)

    osak_arr = (
        np.full(z_arr.shape, 0.03, dtype=np.float32)
        if osakerhet_z is None
        else np.asarray(osakerhet_z, dtype=np.float32)
    )
    slag_arr = (
        np.full(z_arr.shape, 1, dtype=np.uint8)
        if markslag is None
        else np.asarray(markslag, dtype=np.uint8)
    )
    geo = GeoTransformInfo(
        bredd=int(z_arr.shape[1]),
        hojd=int(z_arr.shape[0]),
        x_min=float(x_min),
        y_max=float(y_max),
        pixelstorlek_x=float(pixelstorlek_m),
        pixelstorlek_y=float(pixelstorlek_m),
        epsg=EPSG_SWEREF99_1800,
        dtype="float32",
    )
    return MotorIndata(
        mark_z=z_arr,
        osakerhet_z=osak_arr,
        markslag=slag_arr,
        geo=geo,
        k1_mapp=k1_mapp,
    )


def skriv_syntetisk_k1_v1_mapp(
    mapp: Path,
    *,
    mark_z: NDArray[np.float32] | None = None,
    osakerhet_z: NDArray[np.float32] | None = None,
    markslag: NDArray[np.uint8] | None = None,
    x_min: float = 150000.0,
    y_max: float = 6576016.0,
    pixelstorlek_m: float = 1.0,
) -> Path:
    """Skriver en komplett syntetisk `K1/v1`-katalog i `tmp_path` med GeoTIFF och `recept.json`."""
    indata = bygg_syntetisk_motor_indata(
        mark_z=mark_z,
        osakerhet_z=osakerhet_z,
        markslag=markslag,
        x_min=x_min,
        y_max=y_max,
        pixelstorlek_m=pixelstorlek_m,
    )
    mal = Path(mapp)
    mal.mkdir(parents=True, exist_ok=True)
    mark_fil = skriv_geotiff(
        mal / "mark.tif",
        indata.mark_z,
        x_min=indata.geo.x_min,
        y_max=indata.geo.y_max,
        pixelstorlek=indata.geo.pixelstorlek_x,
    )
    osak_fil = skriv_geotiff(
        mal / "osakerhet.tif",
        indata.osakerhet_z,
        x_min=indata.geo.x_min,
        y_max=indata.geo.y_max,
        pixelstorlek=indata.geo.pixelstorlek_x,
    )
    slag_fil = skriv_geotiff(
        mal / "markslag.tif",
        indata.markslag,
        x_min=indata.geo.x_min,
        y_max=indata.geo.y_max,
        pixelstorlek=indata.geo.pixelstorlek_x,
    )
    ruta_id = f"mm_{int(round(indata.geo.x_min))}_{int(round(indata.geo.y_min))}"
    skriv_k1_recept(
        mal / "recept.json",
        ruta_id=ruta_id,
        filer_for_checksum={"mark": mark_fil, "osakerhet": osak_fil, "markslag": slag_fil},
        parametrar={"syntetisk": True, "upplosning_m": float(indata.geo.pixelstorlek_x)},
    )
    return mal


def skriv_esri_ascii_max(
    fil: Path,
    matris: NDArray[Any],
    geo: GeoTransformInfo,
    *,
    nodata_varde: float = -9999.0,
    ll_typ: Literal["corner", "center"] = "corner",
    varde_format: str = "{:.4f}",
) -> Path:
    """Skriver en syntetisk ESRI ASCII `.max`-fil för LISFLOOD-FP-lästester."""
    arr = np.asarray(matris, dtype=np.float64)
    if arr.shape != (geo.hojd, geo.bredd):
        raise ValueError(f"matris har form {arr.shape}, förväntade ({geo.hojd}, {geo.bredd}).")
    if ll_typ == "corner":
        x_rad = f"xllcorner     {geo.x_min:.6f}"
        y_rad = f"yllcorner     {geo.y_min:.6f}"
    else:
        x_rad = f"xllcenter     {geo.x_min + 0.5 * geo.pixelstorlek_x:.6f}"
        y_rad = f"yllcenter     {geo.y_min + 0.5 * geo.pixelstorlek_y:.6f}"
    rader = [
        f"ncols         {geo.bredd}",
        f"nrows         {geo.hojd}",
        x_rad,
        y_rad,
        f"cellsize      {geo.pixelstorlek_x:.6f}",
        f"NODATA_value  {nodata_varde:.4f}",
    ]
    for r in range(geo.hojd):
        rader.append(" ".join(varde_format.format(float(v)) for v in arr[r, :]))
    mal = Path(fil)
    mal.parent.mkdir(parents=True, exist_ok=True)
    mal.write_text("\n".join(rader) + "\n", encoding="utf-8")
    return mal


def skapa_mock_lisflood_skript(
    mapp: Path,
    *,
    namn: str = "lisflood",
    max_matris: NDArray[Any] | None = None,
    geo: GeoTransformInfo | None = None,
    nodata_varde: float = -9999.0,
    sov_s: float = 0.0,
    returncode: int = 0,
    stderr_text: str = "",
    verror_m3: float = 0.0,
    vol_m3: float = 10.0,
    skriv_max: bool = True,
    skriv_mass: bool = True,
) -> Path:
    """Skapar en körbar mock-`lisflood`-binär (`chmod +x`) i `tmp_path`."""
    mapp.mkdir(parents=True, exist_ok=True)
    skript = mapp / namn
    payload: dict[str, Any] = {
        "sov_s": float(sov_s),
        "returncode": int(returncode),
        "stderr_text": stderr_text,
        "verror_m3": float(verror_m3),
        "vol_m3": float(vol_m3),
        "skriv_max": bool(skriv_max),
        "skriv_mass": bool(skriv_mass),
        "nodata_varde": float(nodata_varde),
    }
    if max_matris is not None and geo is not None:
        arr = np.asarray(max_matris, dtype=np.float64)
        payload["header"] = [
            f"ncols         {geo.bredd}",
            f"nrows         {geo.hojd}",
            f"xllcorner     {geo.x_min:.6f}",
            f"yllcorner     {geo.y_min:.6f}",
            f"cellsize      {geo.pixelstorlek_x:.6f}",
            f"NODATA_value  {nodata_varde:.4f}",
        ]
        payload["rader"] = [
            " ".join(f"{float(v):.4f}" for v in arr[r, :]) for r in range(geo.hojd)
        ]

    konfig_json = json.dumps(payload)
    kod = f"""#!{sys.executable}
import json
import sys
import time
from pathlib import Path

CFG = json.loads({konfig_json!r})
if CFG["sov_s"] > 0.0:
    time.sleep(CFG["sov_s"])

if CFG["stderr_text"]:
    sys.stderr.write(CFG["stderr_text"] + "\\n")

if CFG["returncode"] != 0:
    sys.exit(CFG["returncode"])

par_fil = Path(sys.argv[-1])
par_rader = dict(
    rad.split(None, 1)
    for rad in par_fil.read_text(encoding="utf-8").splitlines()
    if len(rad.split(None, 1)) == 2
)
dirroot = Path(par_rader.get("dirroot", "utdata"))
resroot = par_rader.get("resroot", "res")
dirroot.mkdir(parents=True, exist_ok=True)

if CFG["skriv_max"]:
    if "header" in CFG and "rader" in CFG:
        linjer = CFG["header"] + CFG["rader"]
    else:
        dem_linjer = Path(par_rader["DEMfile"]).read_text(encoding="utf-8").splitlines()
        linjer = dem_linjer[:6]
        ncols = int(dem_linjer[0].split()[1])
        nrows = int(dem_linjer[1].split()[1])
        for _ in range(nrows):
            linjer.append(" ".join(["0.1000"] * ncols))
    (dirroot / f"{{resroot}}.max").write_text("\\n".join(linjer) + "\\n", encoding="utf-8")

if CFG["skriv_mass"]:
    mass_txt = (
        "Time Vol Verror\\n"
        f"60.0 {{CFG['vol_m3']:.6f}} {{CFG['verror_m3']:.8f}}\\n"
    )
    (dirroot / f"{{resroot}}.mass").write_text(mass_txt, encoding="utf-8")
"""
    skript.write_text(kod, encoding="utf-8")
    skript.chmod(skript.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return skript


def rensa_lisflood_env(monkeypatch: Any) -> None:
    """Rensar `FLODEN_LISFLOOD_BIN` och `PATH` från eventuella `lisflood`-binärer."""
    monkeypatch.delenv("FLODEN_LISFLOOD_BIN", raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join(["/nonexistent_lisflood_bin"]))
