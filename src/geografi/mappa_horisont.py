# ruff: noqa: E501
"""Horisontförberäkning (GPU/CPU), Euklidiskt grannurval och NMD-inbränning i K1-markslag.

Utbruten ur `geografi.mappa` (A18 `< 2 000` rader) så att både `geografi.mappa` och
`geografi.stadsbatch` delar exakt samma Euklidiska dagsljusgranngeometri (`< paverkansradie_m`),
samma `horisont.json`-kontrakt (`form_dimensioner: [K, H, W]`) och samma fysiska NMD-mappning
där NMD-kod `41` (öppen mark utan vegetation / hällmark) alltid mappas till `BERG = 6`
(`ksat = 0,1 mm/h`), aldrig `GRUS = 7`.
"""

from __future__ import annotations

import json
import math
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np

from geografi.modell import GeografiFel, lagra

Bbox3011 = tuple[float, float, float, float]
Skriv = Callable[[str], None]


def rut_kantavstand_m(a: Bbox3011, b: Bbox3011) -> float:
    """Euklidiskt kortaste kantavstånd (m) mellan två axelparallella rutor i EPSG:3011.

    Identiskt med `karna.rutscenario.Ruta.avstand_m`: returnerar `0.0` när rutorna
    överlappar eller nuddar varandra (kant eller hörn).
    """
    dx = max(0.0, max(b[0] - a[2], a[0] - b[2]))
    dy = max(0.0, max(b[1] - a[3], a[1] - b[3]))
    return float(math.hypot(dx, dy))


def dagsljus_paverkansradie_med_cell_m(
    hojd_max_m: float,
    h_min_grader: float,
    cellstorlek_m: float,
) -> float:
    """Konservativ dagsljuspåverkansradie inklusive celldiagonal marginal (`floden_losare.py:429`).

    Matchar exakt `_DagsljusLosare.paverkansradie_m`: `H / tan(h_min) + sqrt(2) * cellstorlek_m`.
    """
    from karna.paverkan import dagsljus_paverkansradie_m

    radie_m = dagsljus_paverkansradie_m(float(hojd_max_m), float(h_min_grader))
    return radie_m + math.sqrt(2.0) * float(cellstorlek_m)


def hitta_dagsljus_grannrutor_euklidiskt(
    egen_id: str,
    egen_bbox_3011: Bbox3011,
    alla_rutor_bbox: Mapping[str, Bbox3011],
    paverkansradie_m: float,
) -> list[str]:
    """Returnerar sorterade grann-`rut_id` med strikt Euklidiskt kantavstånd `< paverkansradie_m`.

    På ett 500 m-rutnät vid standardradien `687,22 m` (`hojd_max_m=60`, `h_min_grader=5°`,
    `cell=1 m`) väljs exakt 20 grannrutor — de 4 yttre diagonalhörnen på `707,11 m`
    exkluderas exakt som i `karna.rutscenario.RutScenario.grannar` och `dagsljus.floden_losare`.
    """
    radie = float(paverkansradie_m)
    if radie <= 0.0:
        return []
    traffar = [
        gid
        for gid, g_bbox in alla_rutor_bbox.items()
        if gid != egen_id and rut_kantavstand_m(egen_bbox_3011, g_bbox) < radie
    ]
    traffar.sort()
    return traffar


def nmd_till_gronyte_markslag(nmd_koder: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """Översätter NMD 2018-basskiktets natur- och öppenmarksklasser till K1-markslag.

    Matchar `kommuner.k1_filpaket.nmd_till_k1_markslag`:
    - 2 (öppen våtmark), 3 (åkermark), 42 (övrig öppen mark med vegetation) -> `GRAS` (4)
    - 111–118, 121–128 (skog, inkl. på våtmark) -> `SKOG` (5)
    - 41 (övrig öppen mark utan vegetation / hällmark / berg) -> `BERG` (6, ksat=0,1 mm/h)
    Övriga NMD-koder ger `0` (lämnar befintligt markslag orört).
    """
    from markmodell.hinder_oppningar import BERG, GRAS, SKOG

    arr = np.asarray(nmd_koder, dtype=np.uint8)
    ut = np.zeros(arr.shape, dtype=np.uint8)
    ut[(arr == 2) | (arr == 3) | (arr == 42)] = np.uint8(GRAS)
    ut[((arr >= 111) & (arr <= 118)) | ((arr >= 121) & (arr <= 128))] = np.uint8(SKOG)
    ut[arr == 41] = np.uint8(BERG)
    return ut


def brann_in_nmd_i_ruta_markslag(rut_mapp: Path, nmd_fil: Path) -> int:
    """Bränner in NMD-klasser (`4` gräs, `5` skog, `6` berg/hällmark) i en K1-rutas
    `markslag.tif` på alla celler som inte redan är byggnad (`9`), vatten (`8`) eller berg (`6`).

    Uppdaterar även `markslag.tif`:s SHA-256 i rutans `run.json` om filen finns.
    Returnerar antal celler vars markslag ändrades.
    """
    import rasterio
    from affine import Affine
    from rasterio.warp import Resampling, reproject, transform_bounds
    from rasterio.windows import from_bounds

    from data_inlasning.nmd import EPSG_NMD, las_crs_epsg
    from gemensamt.hash import sha256_fil
    from markmodell.hinder_oppningar import BERG, BYGGNAD, VATTEN
    from testsvit.k1_io import las_geotiff, skriv_geotiff

    markslag_fil = rut_mapp / "markslag.tif"
    if not markslag_fil.is_file() or not nmd_fil.is_file():
        return 0

    slag_ra, geo = las_geotiff(markslag_fil)
    slag = np.asarray(slag_ra, dtype=np.uint8).copy()
    h, b = slag.shape
    e0 = float(geo.x_min)
    n1 = float(geo.y_max)
    e1 = e0 + b * float(geo.pixelstorlek_x)
    n0 = n1 - h * float(geo.pixelstorlek_y)

    with rasterio.open(nmd_fil) as ds:
        src_epsg = las_crs_epsg(ds.crs) or EPSG_NMD
        sb = transform_bounds(3011, src_epsg, e0, n0, e1, n1, densify_pts=21)
        marg = 2.0 * max(abs(float(ds.res[0])), abs(float(ds.res[1])))
        fonster = from_bounds(sb[0] - marg, sb[1] - marg, sb[2] + marg, sb[3] + marg, ds.transform)
        fonster = fonster.round_offsets().round_lengths()
        data = ds.read(1, window=fonster, boundless=True, fill_value=0)
        src_transform = ds.window_transform(fonster)
        nmd_proj = np.zeros((h, b), dtype=np.uint8)
        dst_transform = Affine(
            float(geo.pixelstorlek_x),
            0.0,
            e0,
            0.0,
            -float(geo.pixelstorlek_y),
            n1,
        )
        reproject(
            source=data.astype(np.uint8),
            destination=nmd_proj,
            src_transform=src_transform,
            src_crs=ds.crs if ds.crs is not None else f"EPSG:{src_epsg}",
            dst_transform=dst_transform,
            dst_crs="EPSG:3011",
            resampling=Resampling.nearest,
            src_nodata=None,
            dst_nodata=0,
        )

    gronyta = nmd_till_gronyte_markslag(nmd_proj)
    skrivbar = (slag != BYGGNAD) & (slag != VATTEN) & (slag != BERG) & (gronyta != 0)
    andrade_mask = skrivbar & (slag != gronyta)
    antal_andrade = int(np.count_nonzero(andrade_mask))
    if antal_andrade == 0:
        return 0

    slag[andrade_mask] = gronyta[andrade_mask]
    skriv_geotiff(
        markslag_fil,
        slag,
        x_min=e0,
        y_max=n1,
        pixelstorlek=float(geo.pixelstorlek_x),
    )

    run_fil = rut_mapp / "run.json"
    if run_fil.is_file():
        try:
            run_data = json.loads(run_fil.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            run_data = None
        if isinstance(run_data, dict) and isinstance(run_data.get("utdata"), list):
            ny_sha = sha256_fil(markslag_fil)
            uppdaterad = False
            for post in run_data["utdata"]:
                if isinstance(post, dict) and post.get("fil") == "markslag.tif":
                    post["sha256"] = ny_sha
                    uppdaterad = True
            if uppdaterad:
                run_fil.write_text(
                    json.dumps(run_data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
    return antal_andrade


def brann_in_nmd_i_k1_markslag(k1_mapp: Path, nmd_fil: Path) -> dict[str, int]:
    """Bränner in NMD-klasser (`4`/`5`/`6`) i `markslag.tif` för alla K1-rutor i `k1_mapp`."""
    rutor = [p for p in sorted(k1_mapp.iterdir()) if p.is_dir() and (p / "markslag.tif").is_file()]
    if not rutor and (k1_mapp / "markslag.tif").is_file():
        rutor = [k1_mapp]
    ut: dict[str, int] = {}
    for rut_mapp in rutor:
        ut[rut_mapp.name] = brann_in_nmd_i_ruta_markslag(rut_mapp, nmd_fil)
    return ut


def berakna_horisont_for_ruta(
    egen_ruta: Any,
    grannar: Sequence[Any],
    ut_mapp: Path,
    *,
    azimutriktningar: int = 64,
    hojd_max_m: float = 60.0,
    h_min_grader: float = 5.0,
    cellstorlek_m: float = 1.0,
    omsampling: str = "medel",
    vegetation: bool = False,
    enhet: Literal["auto", "cuda", "cpu"] = "auto",
    xp: Any | None = None,
    enhet_namn: Literal["cpu", "cuda"] | None = None,
) -> dict[str, Any]:
    """Beräknar och skriver komprimerad `horisont.npz` + `horisont.json` för en enskild K1-ruta.

    Stöder GPU (`enhet="auto"|"cuda"`, laddar upp `mosaik.falt.z_m` en gång till VRAM och kör
    `horisont_riktning_ruta_pa_enhet` över alla `K` riktningar) och faller rent tillbaka till CPU.
    Partiella `NaN`-luckor maskeras utan gissning (100 % `NaN` i egen ruta ger `RutaFel`).
    """
    from dagsljus.floden_losare import _dsm_sha256, _k1_dsm_sha256_for_ruta
    from dagsljus.horisont import (
        HORISONT_PROFIL_FIL,
        horisont_riktning_ruta,
        horisont_riktning_ruta_pa_enhet,
        riktningar_rad,
        skriv_horisont_profil,
    )
    from dagsljus.ruta import bygg_mosaik, fonster_koordinater
    from gemensamt.gpu import ar_gpu_backend, berakningsplats, hamta_backend, till_enhet
    from karna.paverkan import dagsljus_paverkansradie_m

    if enhet not in ("auto", "cuda", "cpu"):
        raise GeografiFel(f"Ogiltig enhet {enhet!r}; ange 'auto', 'cuda' eller 'cpu'.")
    if xp is None or enhet_namn is None:
        xp, enhet_namn = hamta_backend(enhet)
    pa_gpu = ar_gpu_backend(xp)
    plats = berakningsplats(enhet_namn, np.float32)

    antal_k = int(azimutriktningar)
    radie_m = dagsljus_paverkansradie_m(float(hojd_max_m), float(h_min_grader))
    phi_rad_alla = riktningar_rad(antal_k)

    mosaik = bygg_mosaik(
        egen_ruta.mapp,
        tuple(g.mapp for g in grannar),
        float(cellstorlek_m),
        omsampling,  # type: ignore[arg-type]
        vegetation=vegetation,
        radie_m=radie_m,
        nan_policy="maskera",
    )
    r0, r1, c0, c1 = mosaik.fonster
    h_rad = np.zeros((antal_k, r1 - r0, c1 - c0), dtype=np.float32)
    h0_rad = (
        np.zeros((antal_k, r1 - r0, c1 - c0), dtype=np.float32)
        if mosaik.falt_utan_standard is not None
        else None
    )

    if pa_gpu:
        z_xp = till_enhet(mosaik.falt.z_m, xp, dtype=np.float32)
        z0_xp = (
            till_enhet(mosaik.falt_utan_standard.z_m, xp, dtype=np.float32)
            if mosaik.falt_utan_standard is not None
            else None
        )
        try:
            for idx_k, phi in enumerate(phi_rad_alla):
                h_k, _ = horisont_riktning_ruta_pa_enhet(
                    mosaik.falt,
                    z_xp,
                    float(phi),
                    radie_m,
                    fonster=mosaik.fonster,
                    xp=xp,
                )
                h_rad[idx_k] = h_k
                if z0_xp is not None and mosaik.falt_utan_standard is not None and h0_rad is not None:
                    h0_k, _ = horisont_riktning_ruta_pa_enhet(
                        mosaik.falt_utan_standard,
                        z0_xp,
                        float(phi),
                        radie_m,
                        fonster=mosaik.fonster,
                        xp=xp,
                    )
                    h0_rad[idx_k] = h0_k
        finally:
            del z_xp, z0_xp
    else:
        for idx_k, phi in enumerate(phi_rad_alla):
            h_k, _ = horisont_riktning_ruta(
                mosaik.falt, float(phi), radie_m, fonster=mosaik.fonster
            )
            h_rad[idx_k] = h_k
            if mosaik.falt_utan_standard is not None and h0_rad is not None:
                h0_k, _ = horisont_riktning_ruta(
                    mosaik.falt_utan_standard, float(phi), radie_m, fonster=mosaik.fonster
                )
                h0_rad[idx_k] = h0_k

    ut_mapp.mkdir(parents=True, exist_ok=True)
    skriv_horisont_profil(ut_mapp / HORISONT_PROFIL_FIL, h_rad, h0_rad=h0_rad)

    x_min, y_max = fonster_koordinater(mosaik)
    dsm_sha = _dsm_sha256(mosaik.falt)
    dsm0_sha = "" if mosaik.falt_utan_standard is None else _dsm_sha256(mosaik.falt_utan_standard)
    k1_rutor_sha = {
        t.ruta_id: _k1_dsm_sha256_for_ruta(Path(t.mapp), vegetation=vegetation)
        for t in (egen_ruta, *grannar)
    }
    egen_nan_celler = (
        int(np.count_nonzero(mosaik.egen_nan_mask)) if mosaik.egen_nan_mask is not None else 0
    )
    form_dim = [int(h_rad.shape[0]), int(h_rad.shape[1]), int(h_rad.shape[2])]
    rut_json = {
        "kontrakt": "dagsljus-horisont/v1",
        "enhet": "0,01 grader (uint16) + float32 radianer i komprimerad .npz",
        "berakningsplats": plats,
        "form": ["riktning", "rad", "kolumn"],
        "form_dimensioner": form_dim,
        "azimutriktningar": antal_k,
        "azimut": "phi_k = 2 pi k / K, norr = 0, medurs",
        "x_min_m": x_min,
        "y_max_m": y_max,
        "cellstorlek_m": mosaik.falt.cell_m,
        "omsampling": omsampling,
        "vegetation": vegetation,
        "epsg": 3011,
        "max_avstand_m": radie_m,
        "fonster": list(mosaik.fonster),
        "dsm_sha256": dsm_sha,
        "dsm0_sha256": dsm0_sha,
        "har_standardhojd": h0_rad is not None,
        "k1_rutor_sha256": k1_rutor_sha,
        "egen_nan_celler": egen_nan_celler,
        "buffert_nan_celler": int(mosaik.buffert_nan_antal),
    }
    (ut_mapp / "horisont.json").write_text(
        json.dumps(rut_json, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return {
        "fil": f"{egen_ruta.ruta_id}/{HORISONT_PROFIL_FIL}",
        "dsm_sha256": dsm_sha,
        "dsm0_sha256": dsm0_sha,
        "fonster": list(mosaik.fonster),
        "form": form_dim,
        "x_min_m": x_min,
        "y_max_m": y_max,
        "har_standardhojd": h0_rad is not None,
        "k1_rutor_sha256": k1_rutor_sha,
        "egen_nan_celler": egen_nan_celler,
        "buffert_nan_celler": int(mosaik.buffert_nan_antal),
    }


def forberakna_horisont_lager(
    geo_rot: Path,
    bygge: Path,
    *,
    k1_mapp: Path,
    k1_sha256: str,
    karna_3011: tuple[float, float, float, float] | None = None,
    azimutriktningar: int = 64,
    hojd_max_m: float = 60.0,
    h_min_grader: float = 5.0,
    cellstorlek_m: float | None = None,
    omsampling: str = "medel",
    vegetation: bool = False,
    enhet: Literal["auto", "cuda", "cpu"] = "auto",
    skriv: Skriv = print,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Förberäknar komprimerade horisontprofiler per K1-ruta i `_lager/<sha>/` (A20, GPU/CPU)."""
    from dagsljus.horisont import (
        HORISONT_META_FIL,
        KONTRAKT_HORISONT_LAGER,
    )
    from gemensamt.gpu import berakningsplats, hamta_backend
    from karna.paverkan import dagsljus_paverkansradie_m
    from karna.rutscenario import _las_ruta
    from testsvit.k1_io import las_geotiff

    if enhet not in ("auto", "cuda", "cpu"):
        raise GeografiFel(f"Ogiltig enhet {enhet!r}; ange 'auto', 'cuda' eller 'cpu'.")

    k1_rutor_mappar = [
        p for p in sorted(k1_mapp.iterdir()) if p.is_dir() and (p / "terrang.tif").is_file()
    ]
    if not k1_rutor_mappar and (k1_mapp / "terrang.tif").is_file():
        k1_rutor_mappar = [k1_mapp]
    if not k1_rutor_mappar:
        raise GeografiFel("Kan inte förberäkna horisontprofiler: inga K1 v2-rutor med terrang.tif hittades.")

    alla_rutor = tuple(_las_ruta(m, ruta_id=m.name) for m in k1_rutor_mappar)
    if cellstorlek_m is None:
        _, g0 = las_geotiff(k1_rutor_mappar[0] / "terrang.tif")
        eff_cell_m = float(g0.pixelstorlek_x)
    else:
        eff_cell_m = float(cellstorlek_m)

    radie_m = dagsljus_paverkansradie_m(float(hojd_max_m), float(h_min_grader))
    paverkansradie_m = dagsljus_paverkansradie_med_cell_m(hojd_max_m, h_min_grader, eff_cell_m)

    if karna_3011 is None:
        mal_rutor = alla_rutor
    else:
        kx0, ky0, kx1, ky1 = karna_3011
        mal_rutor = tuple(
            r for r in alla_rutor if r.x_max > kx0 and r.x_min < kx1 and r.y_max > ky0 and r.y_min < ky1
        )
        if not mal_rutor:
            mal_rutor = alla_rutor

    hor_bygge = bygge / "horisont"
    if hor_bygge.exists():
        shutil.rmtree(hor_bygge)
    hor_bygge.mkdir(parents=True, exist_ok=True)

    antal_k = int(azimutriktningar)
    xp, enhet_namn = hamta_backend(enhet)
    plats = berakningsplats(enhet_namn, np.float32)
    rutor_meta: dict[str, dict[str, Any]] = {}
    ruta_per_id = {a.ruta_id: a for a in alla_rutor}
    bbox_per_id: dict[str, Bbox3011] = {
        a.ruta_id: (a.x_min, a.y_min, a.x_max, a.y_max) for a in alla_rutor
    }

    for r in mal_rutor:
        grann_ids = hitta_dagsljus_grannrutor_euklidiskt(
            r.ruta_id,
            bbox_per_id[r.ruta_id],
            bbox_per_id,
            paverkansradie_m,
        )
        grannar = tuple(ruta_per_id[gid] for gid in grann_ids)
        rutor_meta[r.ruta_id] = berakna_horisont_for_ruta(
            r,
            grannar,
            hor_bygge / r.ruta_id,
            azimutriktningar=antal_k,
            hojd_max_m=hojd_max_m,
            h_min_grader=h_min_grader,
            cellstorlek_m=eff_cell_m,
            omsampling=omsampling,
            vegetation=vegetation,
            enhet=enhet,
            xp=xp,
            enhet_namn=enhet_namn,
        )

    meta_payload: dict[str, Any] = {
        "kontrakt": KONTRAKT_HORISONT_LAGER,
        "k1_sha256": k1_sha256,
        "berakningsplats": plats,
        "azimutriktningar": antal_k,
        "hojd_max_m": float(hojd_max_m),
        "h_min_grader": float(h_min_grader),
        "max_avstand_m": radie_m,
        "cellstorlek_m": eff_cell_m,
        "omsampling": omsampling,
        "vegetation": vegetation,
        "rutor": rutor_meta,
    }
    (hor_bygge / HORISONT_META_FIL).write_text(
        json.dumps(meta_payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    lager_hor = lagra(geo_rot, hor_bygge)
    skriv(
        f"Förberäknade lager.horisont ({len(rutor_meta)} rutor, K={antal_k}, "
        f"cell={eff_cell_m:g} m, plats={plats}, sha256 {lager_hor.sha256[:12]})."
    )
    lager_post = {
        "horisont": {
            "sha256": lager_hor.sha256,
            "k1_sha256": k1_sha256,
            "berakningsplats": plats,
            "azimutriktningar": antal_k,
            "cellstorlek_m": eff_cell_m,
            "max_avstand_m": round(radie_m, 3),
            "rutor": sorted(rutor_meta),
            "filer": [{"fil": f, "sha256": s} for f, s in lager_hor.filer],
        }
    }
    forb_post = {
        "horisont": {
            "forberaknad": True,
            "lager_sha256": lager_hor.sha256,
            "k1_sha256": k1_sha256,
            "berakningsplats": plats,
            "azimutriktningar": antal_k,
            "cellstorlek_m": eff_cell_m,
            "max_avstand_m": round(radie_m, 3),
            "antal_rutor": len(rutor_meta),
            "rutor": sorted(rutor_meta),
        }
    }
    return lager_post, forb_post


__all__ = [
    "Bbox3011",
    "berakna_horisont_for_ruta",
    "brann_in_nmd_i_k1_markslag",
    "brann_in_nmd_i_ruta_markslag",
    "dagsljus_paverkansradie_med_cell_m",
    "forberakna_horisont_lager",
    "hitta_dagsljus_grannrutor_euklidiskt",
    "nmd_till_gronyte_markslag",
    "rut_kantavstand_m",
]
