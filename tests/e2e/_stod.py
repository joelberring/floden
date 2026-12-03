"""Delade hjälpmedel för den kravdrivna E2E-sviten (M-E2E-0)."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from dagsljus.horisont import skriv_horisont_profil
from gemensamt.hash import sha256_bytes, sha256_fil
from gemensamt.manifest import FilPost, hamta_kodversion, skapa_manifest, skriv_manifest
from markmodell.brytlinjer import Brytlinje, brann_in_brytlinjer, fast_losa_andar
from markmodell.byggnadsregister import (
    ByggnadsKandidat,
    ByggnadsPost,
    hojdsatt_byggnader,
    kandidat_fran_byggnad,
    skriv_byggnader_gpkg,
)
from markmodell.hinder_oppningar import (
    HARDGJORT,
    Byggnad,
    Oppning,
    brann_in_byggnader,
    brann_in_oppningar,
)
from markmodell.k1_skrivare import (
    skriv_brytlinjer_gpkg,
    skriv_geotiff,
    skriv_oppningar_gpkg,
)
from markmodell.recept import KONTRAKT_K1_V2, KallPost, MarkmodellRecept, skriv_recept
from markmodell.rutnat import Ruta
from testsvit.k1_io import BrytlinjePost, OppningPost
from webb.vy3d_format import packa_upp

REPO_ROT = Path(__file__).resolve().parents[2]
A18_MAX_RADER = 2000

_SUBPROC_WRAPPER = """
import json
import os
import sys
import time
from benchmark.matare import rss_topp_mb

_fd = int(sys.argv[1])
_kod = sys.argv[2]
_t0 = time.perf_counter()
try:
    exec(compile(_kod, "<resursbudget>", "exec"), {"__name__": "__main__"})
finally:
    _tid = time.perf_counter() - _t0
    _rss = float(rss_topp_mb())
    with os.fdopen(_fd, "w", encoding="utf-8") as _fh:
        _fh.write(json.dumps({"rss_topp_mb": _rss, "tid_barn_s": _tid}))
""".strip()


def lokal_geo_tillganglig(namn: str = "goteborg-test") -> bool:
    """Returnerar True om `manifest.json` finns under `data/lokal/geo/<namn>/v*`."""
    geo_mapp = REPO_ROT / "data" / "lokal" / "geo" / namn
    if not geo_mapp.is_dir():
        return False
    return any(
        (ver / "manifest.json").is_file()
        for ver in geo_mapp.iterdir()
        if ver.is_dir() and ver.name.startswith("v")
    )


def grupp_n_tillganglig() -> bool:
    """Returnerar True om lokala Nord2000 grupp N-testfall (`testsvit/N_nord2000`) finns."""
    return (REPO_ROT / "testsvit" / "N_nord2000").is_dir()


def radiance_tillganglig() -> bool:
    """Returnerar True om `rtrace`+`oconv` finns på PATH eller lokal Radiance-Docker-image."""
    if shutil.which("rtrace") is not None and shutil.which("oconv") is not None:
        return True
    if shutil.which("docker") is None:
        return False
    try:
        res = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if res.returncode != 0:
            return False
        img = subprocess.run(
            ["docker", "image", "inspect", "ladybugtools/radiance:latest"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return img.returncode == 0


def smhi_raster_tillganglig() -> Path | None:
    """Returnerar sökväg till lokalt SMHI 2026 10 m-raster om det finns, annars `None`."""
    env_sokvag = os.environ.get("FLODEN_SMHI_10M_RASTER", "").strip()
    if env_sokvag:
        kandidat = Path(env_sokvag).expanduser()
        if kandidat.is_file():
            return kandidat
        return None

    fasta_kandidater = (
        REPO_ROT / "data" / "lokal" / "smhi" / "smhi_2026_10m.tif",
        REPO_ROT / "data" / "lokal" / "smhi_10m.tif",
        REPO_ROT / "data" / "referens" / "smhi_2026_10m.tif",
    )
    for kandidat in fasta_kandidater:
        if kandidat.is_file():
            return kandidat

    lokal_smhi = REPO_ROT / "data" / "lokal" / "smhi"
    if lokal_smhi.is_dir():
        traffar = sorted(lokal_smhi.glob("*.tif"))
        if traffar:
            return traffar[0]
    return None


def _normalisera_brytlinjer(
    brytlinjer: Sequence[Brytlinje | BrytlinjePost],
) -> tuple[Brytlinje, ...]:
    ut: list[Brytlinje] = []
    for b in brytlinjer:
        if isinstance(b, Brytlinje):
            ut.append(b)
        elif isinstance(b, BrytlinjePost):
            ut.append(
                Brytlinje(
                    typ=b.typ,
                    hojd_m=b.hojd_m,
                    punkter=b.koordinater,
                    z_kron_rh2000=b.z_kron_rh2000,
                    z_botten_rh2000=b.z_botten_rh2000,
                    tvarfall=b.tvarfall,
                    kalla=b.kalla or "okand",
                    osakerhet_m=b.osakerhet_m,
                )
            )
        else:
            raise TypeError(f"Ostödd brytlinjetyp: {type(b).__name__}")
    return tuple(ut)


def _normalisera_oppningar(
    oppningar: Sequence[Oppning | OppningPost | Mapping[str, Any]],
) -> tuple[Oppning, ...]:
    ut: list[Oppning] = []
    for o in oppningar:
        if isinstance(o, Oppning):
            ut.append(o)
        elif isinstance(o, OppningPost):
            ut.append(
                Oppning(
                    typ=o.typ,
                    bredd_m=o.bredd_m,
                    botten_rh2000=o.botten_rh2000,
                    kalla=o.kalla,
                    linje=o.koordinater,
                )
            )
        elif isinstance(o, Mapping):
            linje_raw = o.get("linje")
            if linje_raw is None:
                linje_raw = o.get("koordinater")
            if linje_raw is None:
                raise ValueError("Öppningsdict måste ange 'linje' eller 'koordinater'.")
            linje = tuple((float(p[0]), float(p[1])) for p in linje_raw)
            ut.append(
                Oppning(
                    typ=str(o["typ"]),
                    bredd_m=float(o["bredd_m"]),
                    botten_rh2000=float(o["botten_rh2000"]),
                    kalla=str(o.get("kalla", "syntetisk")),
                    linje=linje,
                )
            )
        else:
            raise TypeError(f"Ostödd öppningstyp: {type(o).__name__}")
    return tuple(ut)


def skriv_syntetisk_k1_v2_ruta(
    mapp: Path,
    *,
    storlek: int = 32,
    upplosning_m: float = 1.0,
    origo_x: float = -210000.0,
    origo_y: float = 6413500.0,
    mark_z: NDArray[Any] | None = None,
    terrang_z: NDArray[Any] | None = None,
    markslag: NDArray[Any] | None = None,
    osakerhet: NDArray[Any] | None = None,
    recipient_mask: NDArray[Any] | None = None,
    byggnader: Sequence[ByggnadsPost | ByggnadsKandidat | Byggnad] = (),
    oppningar: Sequence[Oppning | OppningPost | Mapping[str, Any]] = (),
    brytlinjer: Sequence[Brytlinje | BrytlinjePost] = (),
) -> Path:
    """Skriver en komplett syntetisk K1 v2-rutkatalog i EPSG:3011 (med valfri `recipient.tif`)."""
    mal = Path(mapp)
    mal.mkdir(parents=True, exist_ok=True)
    if storlek <= 0:
        raise ValueError(f"storlek måste vara > 0, fick {storlek}.")

    ruta = Ruta(
        e_min_m=float(origo_x),
        n_min_m=float(origo_y),
        storlek_m=float(storlek) * float(upplosning_m),
        overlapp_m=0.0,
        upplosning_m=float(upplosning_m),
    )
    form = ruta.form_rc

    if terrang_z is not None:
        terr32 = np.array(terrang_z, dtype=np.float32, copy=True)
        if terr32.shape != form:
            raise ValueError(f"terrang_z har form {terr32.shape}, förväntade {form}.")
    elif mark_z is not None:
        terr32 = np.array(mark_z, dtype=np.float32, copy=True)
        if terr32.shape != form:
            raise ValueError(f"mark_z har form {terr32.shape}, förväntade {form}.")
    else:
        terr32 = np.full(form, 10.0, dtype=np.float32)

    if markslag is not None:
        slag = np.array(markslag, dtype=np.uint8, copy=True)
        if slag.shape != form:
            raise ValueError(f"markslag har form {slag.shape}, förväntade {form}.")
    else:
        slag = np.full(form, HARDGJORT, dtype=np.uint8)

    if osakerhet is not None:
        osak32 = np.array(osakerhet, dtype=np.float32, copy=True)
        if osak32.shape != form:
            raise ValueError(f"osakerhet har form {osak32.shape}, förväntade {form}.")
    else:
        osak32 = np.full(form, 0.05, dtype=np.float32)

    mark32_override: NDArray[np.float32] | None = None
    if terrang_z is not None and mark_z is not None:
        mark32_kandidat = np.array(mark_z, dtype=np.float32, copy=True)
        if mark32_kandidat.shape != form:
            raise ValueError(
                f"mark_z har form {mark32_kandidat.shape}, förväntade {form}."
            )
        mark32_override = mark32_kandidat

    bryt_norm = _normalisera_brytlinjer(brytlinjer)
    opp_norm = _normalisera_oppningar(oppningar)
    snappade_linjer, _ = fast_losa_andar(bryt_norm, tolerans_m=0.25)

    if mark32_override is None and snappade_linjer:
        terr32 = brann_in_brytlinjer(terr32, ruta, snappade_linjer, snappa=False)

    kandidater: list[ByggnadsKandidat] = []
    direkt_poster: list[ByggnadsPost] = []
    for b in byggnader:
        if isinstance(b, ByggnadsPost):
            direkt_poster.append(b)
        elif isinstance(b, ByggnadsKandidat):
            kandidater.append(b)
        elif isinstance(b, Byggnad):
            kandidater.append(kandidat_fran_byggnad(b))
        else:
            raise TypeError(f"Ostödd byggnadstyp: {type(b).__name__}")

    hojd_poster: tuple[ByggnadsPost, ...] = ()
    if kandidater:
        hojd_poster, _ = hojdsatt_byggnader(
            kandidater,
            terr32,
            ruta,
            byggnadshojd_fran_laser=False,
        )
    bygg_poster = tuple(sorted([*direkt_poster, *hojd_poster], key=lambda p: p.byggnad_id))

    if mark32_override is not None:
        mark32 = mark32_override
        _, slag_med_bygg = brann_in_byggnader(
            mark32, slag, ruta, [p.till_byggnad() for p in bygg_poster]
        )
        _, slag = brann_in_oppningar(mark32, slag_med_bygg, ruta, opp_norm)
    else:
        z_med_bygg, slag_med_bygg = brann_in_byggnader(
            terr32, slag, ruta, [p.till_byggnad() for p in bygg_poster]
        )
        mark32, slag = brann_in_oppningar(z_med_bygg, slag_med_bygg, ruta, opp_norm)

    mark_tif = skriv_geotiff(mal / "mark.tif", mark32, ruta, nodata=-9999.0)
    terrang_tif = skriv_geotiff(mal / "terrang.tif", terr32, ruta, nodata=-9999.0)
    markslag_tif = skriv_geotiff(mal / "markslag.tif", slag, ruta, nodata=0)
    osakerhet_tif = skriv_geotiff(mal / "osakerhet.tif", osak32, ruta, nodata=-9999.0)
    byggnader_gpkg = skriv_byggnader_gpkg(mal / "byggnader.gpkg", bygg_poster, ruta.yttre_bbox)
    brytlinjer_gpkg = skriv_brytlinjer_gpkg(mal / "brytlinjer.gpkg", snappade_linjer, ruta)
    oppningar_gpkg = skriv_oppningar_gpkg(mal / "oppningar.gpkg", opp_norm, ruta)

    recipient_tif: Path | None = None
    recipient_fil = mal / "recipient.tif"
    if recipient_mask is not None:
        rec_arr = np.asarray(recipient_mask, dtype=np.bool_)
        if rec_arr.shape != form:
            raise ValueError(f"recipient_mask har form {rec_arr.shape}, förväntade {form}.")
        recipient_tif = skriv_geotiff(
            recipient_fil, rec_arr.astype(np.uint8), ruta, nodata=255
        )
    else:
        recipient_fil.unlink(missing_ok=True)

    kodver = hamta_kodversion()
    installningar: dict[str, Any] = {
        "storlek_m": ruta.storlek_m,
        "overlapp_m": ruta.overlapp_m,
        "upplosning_m": ruta.upplosning_m,
        "k1_version": 2,
        "syntetisk": True,
    }
    kallor = (
        KallPost(
            roll="grundraster",
            kalla="minne:syntetisk_k1_v2",
            sha256=sha256_bytes(np.ascontiguousarray(terr32, dtype=np.float32).tobytes()),
        ),
    )
    recept = MarkmodellRecept(
        kontrakt=KONTRAKT_K1_V2,
        ruta_namn=ruta.namn,
        yttre_bbox=ruta.yttre_bbox,
        upplosning_m=ruta.upplosning_m,
        kodversion=kodver,
        kallor=kallor,
        installningar=installningar,
    )
    recept_fil = skriv_recept(recept, mal / "recept.json")

    utdata_poster = [
        FilPost(roll="mark", fil="mark.tif", sha256=sha256_fil(mark_tif)),
        FilPost(roll="terrang", fil="terrang.tif", sha256=sha256_fil(terrang_tif)),
        FilPost(roll="markslag", fil="markslag.tif", sha256=sha256_fil(markslag_tif)),
        FilPost(roll="osakerhet", fil="osakerhet.tif", sha256=sha256_fil(osakerhet_tif)),
        FilPost(roll="byggnader", fil="byggnader.gpkg", sha256=sha256_fil(byggnader_gpkg)),
        FilPost(roll="brytlinjer", fil="brytlinjer.gpkg", sha256=sha256_fil(brytlinjer_gpkg)),
        FilPost(roll="oppningar", fil="oppningar.gpkg", sha256=sha256_fil(oppningar_gpkg)),
        FilPost(roll="recept", fil="recept.json", sha256=sha256_fil(recept_fil)),
    ]
    if recipient_tif is not None:
        utdata_poster.append(
            FilPost(roll="recipient", fil="recipient.tif", sha256=sha256_fil(recipient_tif))
        )
    indata_poster = [FilPost(roll=k.roll, fil=k.kalla, sha256=k.sha256) for k in recept.kallor]
    manifest = skapa_manifest(
        "markmodell",
        indata=indata_poster,
        parametrar={**installningar, "ruta": ruta.namn, "recept_sha256": recept.recept_sha256()},
        utdata=utdata_poster,
        matvarden={
            "antal_celler": int(mark32.size),
            "antal_byggnader": len(bygg_poster),
            "har_recipient": recipient_tif is not None,
        },
        kodversion=kodver,
    )
    skriv_manifest(manifest, mal / "run.json")
    return mal


def skriv_syntetisk_horisont_npz(
    sokvag: Path,
    *,
    k: int = 180,
    hojd: int = 32,
    bredd: int = 32,
    horisont_rad: float | NDArray[Any] = 0.0,
) -> Path:
    """Skriver en produktionskompatibel `horisont.npz` (`h_rad` + `h_centideg`)."""
    mal = Path(sokvag)
    arr_in = np.asarray(horisont_rad, dtype=np.float32)
    if arr_in.ndim == 0:
        kub = np.full((k, hojd, bredd), float(arr_in), dtype=np.float32)
    elif arr_in.shape == (hojd, bredd):
        kub = np.broadcast_to(arr_in[np.newaxis, :, :], (k, hojd, bredd)).copy()
    elif arr_in.shape == (k, hojd, bredd):
        kub = np.ascontiguousarray(arr_in, dtype=np.float32)
    else:
        raise ValueError(
            f"horisont_rad har ogiltig form {arr_in.shape}; "
            f"förväntade skalär, ({hojd}, {bredd}) eller ({k}, {hojd}, {bredd})."
        )
    return skriv_horisont_profil(mal, kub, lagra_exakt_f32=True)


def mat_resursbudget_subproc(
    kod: str,
    *,
    cwd: Path | None = None,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Kör `kod` i en ren Python-barnprocess och mäter väggtid och `rss_topp_mb`."""
    arbetskatalog = Path(cwd) if cwd is not None else REPO_ROT
    env = os.environ.copy()
    pythonpath_delar = [str(REPO_ROT / "src"), str(REPO_ROT)]
    if env.get("PYTHONPATH"):
        pythonpath_delar.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pythonpath_delar)

    r_fd, w_fd = os.pipe()
    rss_mb: float | None = None
    tid_barn_s: float | None = None
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _SUBPROC_WRAPPER, str(w_fd), kod],
            cwd=str(arbetskatalog),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            pass_fds=(w_fd,),
        )
    finally:
        tid_s = time.perf_counter() - t0
        os.close(w_fd)
        raw_bytes = bytearray()
        try:
            while True:
                chunk = os.read(r_fd, 4096)
                if not chunk:
                    break
                raw_bytes.extend(chunk)
        finally:
            os.close(r_fd)

    if raw_bytes:
        meta = json.loads(raw_bytes.decode("utf-8"))
        rss_mb = float(meta["rss_topp_mb"])
        tid_barn_s = float(meta["tid_barn_s"])

    return {
        "tid_s": tid_s,
        "tid_barn_s": tid_barn_s,
        "rss_topp_mb": rss_mb,
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


def packa_upp_fl3d(data: bytes) -> tuple[dict[str, Any], dict[str, NDArray[Any]]]:
    """Packar upp ett binärt `floden-3d/v1`-svar (`FL3D`) till `(huvud, delar)`."""
    return packa_upp(data)


def las_radantal(fil: Path) -> int:
    """Räknar antal textrader i en källkodsfil (samma mått som A18-kontrollen)."""
    return len(Path(fil).read_text(encoding="utf-8").splitlines())


def _las_bool_konstant(pyfil: Path, namn: str) -> bool | None:
    trad = ast.parse(pyfil.read_text(encoding="utf-8"), filename=pyfil.name)
    for nod in trad.body:
        if isinstance(nod, ast.Assign):
            for mal in nod.targets:
                if (
                    isinstance(mal, ast.Name)
                    and mal.id == namn
                    and isinstance(nod.value, ast.Constant)
                    and isinstance(nod.value.value, bool)
                ):
                    return nod.value.value
        elif (
            isinstance(nod, ast.AnnAssign)
            and isinstance(nod.target, ast.Name)
            and nod.target.id == namn
            and isinstance(nod.value, ast.Constant)
            and isinstance(nod.value.value, bool)
        ):
            return nod.value.value
    return None


def kontrollera_a18_och_sparrar(repo_rot: Path = REPO_ROT) -> dict[str, Any]:
    """Kontrollerar A18-radgräns (< 2 000) samt låsta bullerspärrar och `metodstatus.toml`."""
    rot = Path(repo_rot)
    api_filer = sorted((rot / "src" / "webb").glob("api*.py"))
    ts_filer = sorted((rot / "webb" / "src").rglob("*.ts"))

    api_rader = {f.relative_to(rot).as_posix(): las_radantal(f) for f in api_filer}
    ts_rader = {f.relative_to(rot).as_posix(): las_radantal(f) for f in ts_filer}
    overtramp_api = [(k, v) for k, v in api_rader.items() if v >= A18_MAX_RADER]
    overtramp_ts = [(k, v) for k, v in ts_rader.items() if v >= A18_MAX_RADER]

    losare_k21 = rot / "src" / "buller" / "losare_k21.py"
    nord2000_konform = _las_bool_konstant(losare_k21, "NORD2000_KONFORM")
    rapport_sparrad = _las_bool_konstant(losare_k21, "RAPPORT_SPARRAD")

    metod_fil = rot / "data" / "mcp" / "metodstatus.toml"
    toml_data = tomllib.loads(metod_fil.read_text(encoding="utf-8"))
    defaults_post = toml_data.get("defaults", {})
    defaults_status = defaults_post.get("status") if isinstance(defaults_post, dict) else None
    metod_statusar: dict[str, str | None] = {}
    for nyckel, post in toml_data.items():
        if nyckel != "defaults" and isinstance(post, dict):
            metod_statusar[nyckel] = post.get("status")

    alla_skiss = (
        defaults_status == "skiss"
        and bool(metod_statusar)
        and all(v == "skiss" for v in metod_statusar.values())
    )

    return {
        "a18_max_rader": A18_MAX_RADER,
        "a18_ok": not overtramp_api and not overtramp_ts,
        "api_py_rader": api_rader,
        "webb_ts_rader": ts_rader,
        "overtramp_api": overtramp_api,
        "overtramp_ts": overtramp_ts,
        "nord2000_konform": nord2000_konform,
        "rapport_sparrad": rapport_sparrad,
        "metodstatus_defaults": defaults_status,
        "metodstatusar": metod_statusar,
        "alla_metoder_skiss": alla_skiss,
        "sparrar_ok": (
            nord2000_konform is False and rapport_sparrad is False and alla_skiss
        ),
    }
