# ruff: noqa: E501
"""Kravdrivna E2E-tester för M-E2E-2 (Features F5–F7, Nivå 1 & Nivå 2).

F5: Spår 2 — 8–10 färgblindsäkra steg i `figurer.py` & `resultatlager.py`,
    `p2–p98`-kontrast mot fast stresskala, vattenyta (`markslag == 8`) på
    samtliga temakartor och maskning av vatten ur marksolstatistik.
F6: Spår 2 — UTCI med förberäknad GPU-horisont (`K=180`), 4-stegs dygnsprofil
    (`09, 12, 15, 18` + `utci_dygn_max_c`), deterministisk `< 1e-12 °C`-paritet
    och exporterade GeoTIFF-lager (`utci_c.tif`, `t_mrt_c.tif` i EPSG:3011).
F7: Spår 2 — Komplett flerdomänspaket av kartor (`_PRIMAR_KARTROLL`,
    `skissrapport._kartor()`, `samlad.py`, PDF/DOCX-export, weblager).
"""

from __future__ import annotations

import json
import math
import os
import shutil
from collections.abc import Callable, Mapping
from io import BytesIO
from pathlib import Path
from typing import Any

import docx
import numpy as np
import pytest
import rasterio
from numpy.typing import NDArray
from PIL import Image

from dagsljus.horisont import (
    HORISONT_META_FIL,
    HORISONT_PROFIL_FIL,
    HorisontFel,
    las_horisont_profil,
)
from dagsljus.matt import svf_fran_horisont
from data_inlasning.nmd import NmdLager, skriv_nmd
from floden_mcp.karna_api import FlodenFel, FlodenTjanst
from geografi.mappa_horisont import forberakna_horisont_lager
from geografi.modell import KONTRAKT_GEOGRAFI, lager_mapp, lagra, skriv_manifest
from karna.analyslosare import LosarFel, LosarKontext, hamta_losare
from karna.rutscenario import RutScenario, _las_ruta
from markmodell.byggnadsregister import ByggnadsKandidat
from markmodell.hinder_oppningar import BYGGNAD, HARDGJORT, VATTEN
from mikroklimat import UTCI_KLASS_OGILTIG, berakna_utci, berakna_varmestress
from rapport.figurer import (
    FARG_VATTEN,
    FIGURSTILAR,
    FigurFel,
    FigurStil,
    hamta_figurstil,
    klassificera_raster,
    spara_kartfigur,
)
from rapport.skissrapport import _PRIMAR_KARTROLL, RapportFel, RapportTjanst
from rapport.webbflode import pastaenden_for
from tests.e2e._stod import REPO_ROT
from tests.konto.conftest import ANNA, ORIGIN, Miljo, Webblasare
from testsvit.k1_io import GeoTransformInfo, K1FormatFel, las_geotiff
from webb.api import FlodenApiApp
from webb.projektkalla import KONTRAKT_PROJEKT
from webb.resultatlager import (
    PALETTER,
    LagerFel,
    rita_bild,
    sammanfoga,
    teckenforklaring,
)

# ---------------------------------------------------------------------------
# Deterministiska testbyggare och HTTP/rapport-hjälpare (100 % offline)
# ---------------------------------------------------------------------------


def _geo(hojd: int = 32, bredd: int = 32, cell_m: float = 2.0) -> GeoTransformInfo:
    return GeoTransformInfo(
        bredd=bredd,
        hojd=hojd,
        x_min=-210000.0,
        y_max=6414000.0,
        pixelstorlek_x=cell_m,
        pixelstorlek_y=cell_m,
        epsg=3011,
        dtype="float32",
    )


def _http_raw(
    app: FlodenApiApp,
    webb: Webblasare | None,
    metod: str,
    sokvag: str,
    kropp: Any = None,
) -> tuple[int, dict[str, str], bytes]:
    rub: dict[str, str] = {}
    if webb is not None:
        rub["Cookie"] = "; ".join(f"{k}={v}" for k, v in webb.kakor.items())
        if metod != "GET":
            rub["Origin"] = ORIGIN
            rub.update(webb.csrf_headers())
    if isinstance(kropp, bytes):
        data = kropp
    elif kropp is None:
        data = b""
    else:
        data = json.dumps(kropp).encode("utf-8")
    status, hdrs, raw = app.hantera_http(metod, sokvag, rub, lambda: data)
    return status, {k.lower(): v for k, v in hdrs}, raw


def _http_json(
    app: FlodenApiApp,
    webb: Webblasare | None,
    metod: str,
    sokvag: str,
    kropp: Any = None,
) -> tuple[int, dict[str, Any]]:
    status, _, raw = _http_raw(app, webb, metod, sokvag, kropp)
    return status, json.loads(raw.decode("utf-8")) if raw else {}


def _logga_in_anna(e2e_miljo: Miljo) -> tuple[str, str, Webblasare]:
    cachad: tuple[str, str, Webblasare] | None = e2e_miljo.__dict__.get("_e2e_m2_anna")
    if cachad is not None:
        return cachad
    reg = e2e_miljo.register
    org = reg.skapa_organisation("E2E-M2-Kommun")
    anna_id = reg.forbered_konto("anna@example.test")
    reg.gor_organisationsadmin(anna_id, org)
    w_anna = e2e_miljo.webblasare()
    assert w_anna.logga_in(e2e_miljo.idp, ANNA)[0] == 302
    ut = (org, anna_id, w_anna)
    e2e_miljo.__dict__["_e2e_m2_anna"] = ut
    return ut


def _skapa_k46_projekt_med_horisont(
    app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    *,
    storlek: int = 24,
    upplosning_m: float = 2.0,
    med_byggnad: bool = True,
    med_spira: bool = False,
    med_vatten: bool = False,
    med_nan_hal: bool = False,
    med_nmd: bool = False,
    med_horisont_k: int | None = 180,
    korrupt_horisont: bool = False,
    projekt_namn: str = "M2 E2E Projekt",
) -> dict[str, Any]:
    """Bygger ett komplett K46-geografiprojekt i `app` med valfri `lager.horisont` (K=180)."""
    org, anna_id, w_anna = _logga_in_anna(e2e_miljo)
    anvanda_namn: set[str] = e2e_miljo.__dict__.setdefault("_e2e_m2_proj_namn", set())
    eff_namn = projekt_namn
    if eff_namn in anvanda_namn:
        nr = 2
        while f"{projekt_namn} #{nr}" in anvanda_namn:
            nr += 1
        eff_namn = f"{projekt_namn} #{nr}"
    anvanda_namn.add(eff_namn)
    pid, _ = e2e_miljo.register.registrera_projekt_for_konto(anna_id, org, eff_namn)

    origo_x = -210000.0
    origo_y = 6413500.0
    sida_m = storlek * upplosning_m

    terr = np.full((storlek, storlek), 10.0, dtype=np.float32)
    slag = np.full((storlek, storlek), HARDGJORT, dtype=np.uint8)
    vatten_mask = np.zeros((storlek, storlek), dtype=bool)
    if med_vatten:
        v_r0, v_r1 = 2, max(4, storlek // 4)
        slag[v_r0:v_r1, 1 : storlek - 1] = VATTEN
        vatten_mask[v_r0:v_r1, 1 : storlek - 1] = True
        terr[vatten_mask] = 9.2
    if med_nan_hal:
        terr[storlek - 4 : storlek - 2, storlek - 4 : storlek - 2] = np.nan

    byggnader: list[ByggnadsKandidat] = []
    if med_spira:
        # En enda smal spira (1×1 cell) som ger ~1 % extrema skuggceller för p2–p98-testning
        kol_s = storlek // 2
        rad_fran_soder = max(4, storlek // 4)
        cx0 = origo_x + kol_s * upplosning_m + 0.05 * upplosning_m
        cx1 = origo_x + (kol_s + 1) * upplosning_m - 0.05 * upplosning_m
        cy0 = origo_y + rad_fran_soder * upplosning_m + 0.05 * upplosning_m
        cy1 = origo_y + (rad_fran_soder + 1) * upplosning_m - 0.05 * upplosning_m
        byggnader.append(
            ByggnadsKandidat(
                byggnad_id="b_m2_spira",
                polygon=((cx0, cy0), (cx1, cy0), (cx1, cy1), (cx0, cy1), (cx0, cy0)),
                kalla="k1_laser",
                hojd_m=10.0,
                takform="platt",
                vaningar=3,
                andamal="ovrigt",
            )
        )
    elif med_byggnad:
        cx0 = origo_x + 0.35 * sida_m
        cy0 = origo_y + 0.35 * sida_m
        cx1 = origo_x + 0.60 * sida_m
        cy1 = origo_y + 0.60 * sida_m
        byggnader.append(
            ByggnadsKandidat(
                byggnad_id="b_m2_1",
                polygon=((cx0, cy0), (cx1, cy0), (cx1, cy1), (cx0, cy1), (cx0, cy0)),
                kalla="k1_laser",
                hojd_m=16.0,
                takform="platt",
                vaningar=5,
                andamal="bostad",
            )
        )

    k1_bas = tmp_path / f"k1_bygge_{pid[:8]}"
    ruta_namn = f"mm_{int(round(origo_x))}_{int(round(origo_y))}"
    syntetisk_k1_ruta_fabrik(
        mapp=k1_bas / ruta_namn,
        storlek=storlek,
        upplosning_m=upplosning_m,
        origo_x=origo_x,
        origo_y=origo_y,
        terrang_z=terr,
        markslag=slag,
        byggnader=byggnader,
    )

    geo_rot = app.geomapp
    geo_rot.mkdir(parents=True, exist_ok=True)
    k1_lager = lagra(geo_rot, k1_bas)
    k1_lagrad_ruta = lager_mapp(geo_rot, k1_lager.sha256) / ruta_namn

    karna = [
        origo_x + upplosning_m,
        origo_y + upplosning_m,
        origo_x + sida_m - upplosning_m,
        origo_y + sida_m - upplosning_m,
    ]
    lager_poster: dict[str, Any] = {"k1_rutnat": {"sha256": k1_lager.sha256}}
    hor_npz_sokvag: Path | None = None

    if med_nmd:
        nmd_tmp = tmp_path / f"nmd_bygge_{pid[:8]}"
        nmd_tmp.mkdir(parents=True, exist_ok=True)
        nmd_arr = np.full((storlek, storlek), 42, dtype=np.uint8)
        nmd_arr[1 : storlek // 3, 1 : storlek // 2] = 111
        nmd_arr[storlek // 2 : storlek - 1, storlek // 2 : storlek - 1] = 116
        skriv_nmd(
            NmdLager(nmd_arr, origo_x, origo_y + sida_m, upplosning_m),
            nmd_tmp / "nmd.tif",
        )
        (nmd_tmp / "nmd.json").write_text(
            json.dumps({"epsg": 3011, "cell_m": upplosning_m, "buffert_m": 0.0}),
            encoding="utf-8",
        )
        nmd_lager = lagra(geo_rot, nmd_tmp)
        lager_poster["nmd"] = {"sha256": nmd_lager.sha256}

    if med_horisont_k is not None:
        hor_bygge = tmp_path / f"hor_bygge_{pid[:8]}"
        hor_bygge.mkdir(parents=True, exist_ok=True)
        lp, _ = forberakna_horisont_lager(
            geo_rot,
            hor_bygge,
            k1_mapp=lager_mapp(geo_rot, k1_lager.sha256),
            k1_sha256=k1_lager.sha256,
            azimutriktningar=med_horisont_k,
            hojd_max_m=60.0,
            h_min_grader=5.0,
            cellstorlek_m=upplosning_m,
            enhet="cpu",
            skriv=lambda _s: None,
        )
        lager_poster.update(lp)
        hor_dir = lager_mapp(geo_rot, lp["horisont"]["sha256"])
        hor_npz_sokvag = hor_dir / ruta_namn / HORISONT_PROFIL_FIL
        if korrupt_horisont and hor_npz_sokvag.is_file():
            hor_npz_sokvag.write_bytes(b"KORRUPT_NPZ_BYTES_12345")

    geo_id = f"m2e2e-{pid[:8]}"
    _, manifest_sha = skriv_manifest(
        geo_rot,
        {
            "kontrakt": KONTRAKT_GEOGRAFI,
            "id": geo_id,
            "version": "v1",
            "kommun": "goteborg",
            "karna_3011": karna,
            "gransen_3011": [origo_x, origo_y, origo_x + sida_m, origo_y + sida_m],
            "lager": lager_poster,
            "kallor": {
                "hojd": {"licens": "CC0-1.0", "kalla": "Syntetisk E2E"},
                "byggnader": {"licens": "CC0-1.0", "kalla": "Syntetisk E2E"},
            },
            "oppen_for_mcp": True,
        },
    )

    proj_slug = f"m2-proj-{pid[:8]}"
    assert app.kartverktyg.projektrot is not None
    pmapp = app.kartverktyg.projektrot / proj_slug
    fdir = pmapp / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    (pmapp / "oppenhet.toml").write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    (pmapp / "projekt.json").write_text(
        json.dumps(
            {
                "kontrakt": KONTRAKT_PROJEKT,
                "projekt_id": proj_slug,
                "register_id": pid,
                "namn": projekt_namn,
                "kommun": "goteborg",
                "geografi": f"{geo_id}@v1",
                "geografi_manifest_sha256": manifest_sha,
                "avgransning_3011": karna,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    k1_bas_rel = Path(
        os.path.relpath(lager_mapp(geo_rot, k1_lager.sha256).resolve(), fdir.resolve())
    ).as_posix()
    (fdir / "skyfall.toml").write_text(
        'kontrakt = "K20/v1"\n'
        f'fraga_id = "{proj_slug}-skyfall"\n'
        'beskrivning = "Bas-skyfall för E2E-projekt"\n\n'
        f'[scenarier.bas]\nbas = "{k1_bas_rel}"\n\n'
        '[[analyser]]\nid = "skyfall"\nlosare = "vatten.statisk_fyllning"\n'
        "parametrar = { regn_mm = 50.0 }\n",
        encoding="utf-8",
    )

    return {
        "pid": pid,
        "slug": proj_slug,
        "pmapp": pmapp,
        "fdir": fdir,
        "w_anna": w_anna,
        "k1_ruta": k1_lagrad_ruta,
        "k1_rot": lager_mapp(geo_rot, k1_lager.sha256),
        "nmd_fil": (
            lager_mapp(geo_rot, lager_poster["nmd"]["sha256"]) / "nmd.tif"
            if med_nmd
            else None
        ),
        "horisont_npz": hor_npz_sokvag,
        "horisont_meta": (
            hor_npz_sokvag.parent.parent / HORISONT_META_FIL
            if hor_npz_sokvag is not None
            else None
        ),
        "vatten_mask": vatten_mask,
        "geo": _geo(storlek, storlek, upplosning_m),
        "origo": (origo_x, origo_y, sida_m),
    }


def _kor_losare_i_mapp(
    losare_namn: str,
    ruta_mapp: Path,
    utmapp: Path,
    *,
    parametrar: Mapping[str, Any] | None = None,
    indata: Mapping[str, Path] | None = None,
) -> Any:
    utmapp.mkdir(parents=True, exist_ok=True)
    losare = hamta_losare(losare_namn)
    val = losare.validera_parametrar(dict(parametrar or {}))
    ruta = _las_ruta(ruta_mapp)
    scenario = RutScenario(id="bas", nyckel=ruta.hash, rutor=(ruta,))
    kontext = LosarKontext(
        utmapp=utmapp,
        scenario=scenario,
        parametrar=val,
        indata=dict(indata or {}),
        beroenden={},
        ruta=ruta,
        grannar=(),
    )
    return losare.kor(kontext)


def _bygg_sol_projekt_k1_json(
    fdir: Path,
    k1_rot: Path,
    *,
    fraga_id: str,
    analyser: list[dict[str, Any]],
) -> None:
    rel_k1 = Path(os.path.relpath(k1_rot.resolve(), fdir.resolve())).as_posix()
    k20 = {
        "kontrakt": "K20/v1",
        "fraga_id": fraga_id,
        "beskrivning": f"E2E-fråga {fraga_id}",
        "scenarier": {"bas": {"bas": rel_k1}},
        "analyser": analyser,
        "jamforelser": [],
    }
    (fdir / f"{fraga_id}.json").write_text(
        json.dumps(k20, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _hitta_geotiff_filer_for_varmestress(
    vs_svar: Mapping[str, Any],
    pmapp: Path,
) -> dict[str, Path]:
    """Hittar exporterade `utci_c.tif` och `t_mrt_c.tif` via JSON-svar eller analys_resultat."""
    traffar: dict[str, Path] = {}
    for roll_namn, post in (vs_svar.get("lager") or {}).items():
        if not isinstance(post, Mapping):
            continue
        gt = post.get("geotiff") or post.get("geotiff_fil")
        if isinstance(gt, str) and Path(gt).is_file():
            traffar[roll_namn] = Path(gt)
    for filnamn in ("utci_c.tif", "t_mrt_c.tif"):
        kandidater = sorted(pmapp.rglob(filnamn))
        if kandidater and filnamn not in traffar:
            traffar[filnamn] = kandidater[-1]
    return traffar


# ===========================================================================
# F5: Spår 2 — 8–10 Step Colorblind-Safe Ramps, Water Layer & p2–p98 Toggle
# ===========================================================================


def _verifiera_figurstil_ramp(
    stil: FigurStil,
    raster_spann: NDArray[np.float64],
    *,
    min_klasser: int,
    max_klasser: int | None = None,
    min_bredd: float = 1e-6,
) -> list[float]:
    """Verifierar att en `FigurStil` har sammanhängande intervall utan degenererade klasser."""
    assert len(stil.klasser) >= min_klasser
    if max_klasser is not None:
        assert len(stil.klasser) <= max_klasser
    assert len({k.farg for k in stil.klasser}) == len(stil.klasser)

    for k in stil.klasser:
        if k.min_varde is not None and k.max_varde is not None:
            assert k.min_varde < k.max_varde, f"Degenererad klass {k} i {stil.namn}"
            assert (k.max_varde - k.min_varde) >= min_bredd, (
                f"För smal klassbredd i {stil.namn}: {k}"
            )

    for k0, k1 in zip(stil.klasser, stil.klasser[1:], strict=False):
        assert k0.max_varde is not None and k1.min_varde is not None, (
            f"Lucka/oändlig mittgräns i {stil.namn}: {k0} -> {k1}"
        )
        assert k0.max_varde == pytest.approx(k1.min_varde, abs=1e-9), (
            f"Ej sammanhängande klassgräns i {stil.namn}: {k0.max_varde} != {k1.min_varde}"
        )

    granser = [
        float(v)
        for k in stil.klasser
        for v in (k.min_varde, k.max_varde)
        if v is not None
    ]
    unika_granser = sorted(set(granser))
    assert all(a < b for a, b in zip(unika_granser, unika_granser[1:], strict=False))

    rgb = klassificera_raster(raster_spann, stil)
    unika_rgb = {tuple(int(c) for c in px) for px in rgb.reshape(-1, 3)}
    klass_farger = {k.farg for k in stil.klasser}
    assert unika_rgb == klass_farger, (
        f"{stil.namn} producerade {len(unika_rgb)}/{len(klass_farger)} klassfärger "
        f"(saknade: {klass_farger - unika_rgb}, extra: {unika_rgb - klass_farger})"
    )
    return unika_granser


@pytest.mark.tier1
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t1_dagsljus_soltimmar_8_10_stopp_och_png(tmp_path: Path) -> None:
    """`FIGURSTILAR["dagsljus_soltimmar"]` har 8–10 sammanhängande klasser upp till >= 13 h."""
    stil = FIGURSTILAR["dagsljus_soltimmar"]
    raster = np.linspace(0.0, 16.0, 50 * 50, dtype=np.float64).reshape((50, 50))
    granser = _verifiera_figurstil_ramp(
        stil, raster, min_klasser=8, max_klasser=10, min_bredd=0.25
    )
    assert stil.klasser[0].min_varde == pytest.approx(0.0)
    assert stil.klasser[-1].min_varde is not None and stil.klasser[-1].min_varde >= 13.0
    assert stil.klasser[-1].max_varde is None
    assert granser[-1] >= 13.0
    sluttna = [
        k for k in stil.klasser if k.min_varde is not None and k.max_varde is not None
    ]
    assert sluttna and all(
        (k.max_varde - k.min_varde) <= 3.0 + 1e-9 for k in sluttna if k.min_varde is not None and k.max_varde is not None
    ), f"För bred klass (> 3,0 h) i dagsljus_soltimmar: {sluttna}"
    klasser_2_13 = [
        k
        for k in stil.klasser
        if (k.min_varde is None or k.min_varde < 13.0 - 1e-9)
        and (k.max_varde is None or k.max_varde > 2.0 + 1e-9)
    ]
    assert len(klasser_2_13) >= 5, f"För få soltimmar-klasser i [2, 13] h: {klasser_2_13}"
    assert 5.0 in granser or len(klasser_2_13) >= 6, (
        f"Saknar 5,0 h-gräns eller finare progression i [2, 13] h: {granser}"
    )

    ut_png = spara_kartfigur(
        raster,
        "dagsljus_soltimmar",
        tmp_path / "soltimmar_9steg.png",
        titel="Soltimmar på mark (8–10 steg)",
        geo=_geo(50, 50),
    )
    assert ut_png.is_file()
    raw = ut_png.read_bytes()
    assert raw.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(BytesIO(raw)) as img:
        assert img.mode == "RGB" and img.width > 200 and img.height > 180


@pytest.mark.tier1
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t1_mikroklimat_utci_9_10_stopp_och_png(tmp_path: Path) -> None:
    """`FIGURSTILAR["mikroklimat_utci"]` har 9–10 sammanhängande klasser (<0..>=38 °C)."""
    stil = FIGURSTILAR["mikroklimat_utci"]
    raster = np.linspace(-10.0, 48.0, 50 * 50, dtype=np.float64).reshape((50, 50))
    granser = _verifiera_figurstil_ramp(
        stil, raster, min_klasser=9, max_klasser=10, min_bredd=1.0
    )
    assert stil.klasser[0].min_varde is None
    assert stil.klasser[0].max_varde is not None and stil.klasser[0].max_varde <= 0.0
    assert stil.klasser[-1].min_varde is not None and stil.klasser[-1].min_varde >= 38.0
    assert stil.klasser[-1].max_varde is None
    assert {26.0, 32.0, 38.0}.issubset(set(granser)), (
        f"Saknar UTCI-värmestressgränser {{26, 32, 38}} i {granser}"
    )
    assert (
        {9.0, 18.0}.issubset(set(granser)) or any(g <= 0.0 for g in granser)
    ), f"Saknar kalla/neutrala UTCI-gränser i {granser}"
    klasser_18_38 = [
        k
        for k in stil.klasser
        if (k.min_varde is None or k.min_varde < 38.0 - 1e-9)
        and (k.max_varde is None or k.max_varde > 18.0 + 1e-9)
    ]
    assert len(klasser_18_38) >= 4, f"För få UTCI-klasser i [18, 38] °C: {klasser_18_38}"
    sluttna_18_38 = [
        k for k in klasser_18_38 if k.min_varde is not None and k.max_varde is not None
    ]
    assert sluttna_18_38 and all(
        (k.max_varde - k.min_varde) <= 6.0 + 1e-9
        for k in sluttna_18_38
        if k.min_varde is not None and k.max_varde is not None
    ), f"För bred UTCI-klass (> 6,0 °C) i [18, 38] °C: {sluttna_18_38}"

    ut_png = spara_kartfigur(
        raster,
        "mikroklimat_utci",
        tmp_path / "utci_10steg.png",
        titel="Termisk stress (UTCI)",
        geo=_geo(50, 50),
    )
    assert ut_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.tier1
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t1_buller_dba_8_10_stopp_och_png(tmp_path: Path) -> None:
    """`FIGURSTILAR["buller_dba"]` har 8–10 klasser med 2,5–5 dB kring 55/60/65 dBA."""
    stil = FIGURSTILAR["buller_dba"]
    raster = np.linspace(35.0, 75.0, 50 * 50, dtype=np.float64).reshape((50, 50))
    granser = _verifiera_figurstil_ramp(
        stil, raster, min_klasser=8, max_klasser=10, min_bredd=1.0
    )
    for krav in (55.0, 60.0, 65.0):
        assert krav in granser
    steg_mellan_55_65 = [
        b - a
        for a, b in zip(granser, granser[1:], strict=False)
        if a >= 55.0 - 1e-9 and b <= 65.0 + 1e-9
    ]
    assert steg_mellan_55_65
    assert all(2.0 <= s <= 5.0 for s in steg_mellan_55_65)
    assert min(steg_mellan_55_65) <= 2.5

    ut_png = spara_kartfigur(
        raster,
        "buller_dba",
        tmp_path / "buller_9steg.png",
        titel="Ekvivalent ljudnivå (dBA)",
        geo=_geo(50, 50),
    )
    assert ut_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.tier1
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t1_nya_stilar_vsc_gyf_no2_och_png(tmp_path: Path) -> None:
    """Nya stilar `dagsljus_vsc_fasad`, `ekologi_gyf`, `luft_no2` har rätt trösklar och ritar PNG."""
    specs: tuple[tuple[str, int, tuple[float, float], set[float]], ...] = (
        ("dagsljus_vsc_fasad", 4, (0.0, 45.0), {5.0, 15.0, 27.0}),
        ("ekologi_gyf", 5, (0.0, 1.0), set()),
        ("luft_no2", 5, (0.0, 60.0), {40.0}),
    )
    for stilnamn, min_klasser, intervall, krav_granser in specs:
        assert stilnamn in FIGURSTILAR, f"Saknar figurstil {stilnamn}"
        stil = hamta_figurstil(stilnamn)
        lo, hi = intervall
        raster = np.linspace(lo, hi, 50 * 50, dtype=np.float64).reshape((50, 50))
        granser = _verifiera_figurstil_ramp(
            stil, raster, min_klasser=min_klasser, min_bredd=0.05
        )
        assert krav_granser.issubset(set(granser)), (
            f"{stilnamn} saknar tröskelgränser {krav_granser - set(granser)} i {granser}"
        )
        if stilnamn == "ekologi_gyf":
            assert stil.klasser[0].min_varde is None or stil.klasser[0].min_varde <= 0.0
            assert stil.klasser[-1].max_varde is None or stil.klasser[-1].max_varde >= 1.0
            assert all(0.0 <= g <= 1.5 for g in granser)
        elif stilnamn == "luft_no2":
            assert stil.klasser[0].min_varde is None or stil.klasser[0].min_varde <= 0.0
            assert max(granser) >= 40.0

        ut = spara_kartfigur(
            raster,
            stilnamn,
            tmp_path / f"{stilnamn}.png",
            titel=f"Karta {stilnamn}",
            geo=_geo(50, 50),
        )
        assert ut.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.tier1
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t1_webb_varme_palett_8_stopp_och_p2_p98_vs_fast_skala(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`PALETTER["varme"]` har >= 8 unika stopp och webben klipper ~1 % extremceller under `p2_p98`."""
    assert len(PALETTER["varme"]) >= 8
    assert len({f.strip().lower() for f in PALETTER["varme"]}) >= 8, (
        f"PALETTER['varme'] saknar 8 unika hex-färger: {PALETTER['varme']}"
    )
    tf = teckenforklaring("varme", 20.0, 38.0)
    assert tf["typ"] == "kontinuerlig"
    assert len(tf["stopp"]) >= 8

    def _stopp_farg(s: Any) -> Any:
        val = (
            s.get("farg") or s.get("color")
            if isinstance(s, Mapping)
            else s[1]
            if isinstance(s, list | tuple) and len(s) >= 2
            else s
        )
        return val.strip().lower() if isinstance(val, str) else val

    assert len({_stopp_farg(s) for s in tf["stopp"]}) >= 8, (
        f"teckenforklaring('varme')['stopp'] saknar 8 unika färger: {tf['stopp']}"
    )

    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=24,
        upplosning_m=2.0,
        med_byggnad=True,
        med_spira=True,
        med_horisont_k=180,
    )
    bas_payload = {
        "omrade_id": info["pid"],
        "t_luft_c": 29.5,
        "relativ_fuktighet_pct": 45.0,
        "vind_10m_m_s": 1.5,
        "sol_direkt_w_m2": 750.0,
        "sol_diffus_w_m2": 120.0,
        "solhojd_grad": 55.0,
        "solazimut_grad": 180.0,
    }
    st_p2, vs_p2 = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {**bas_payload, "kontrast": "p2_p98"},
    )
    st_fast, vs_fast = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {**bas_payload, "kontrast": "fast"},
    )
    assert st_p2 == 200 and st_fast == 200
    sk_p2 = vs_p2["lager"]["utci_c_fore"]["skala"]
    sk_fast = vs_fast["lager"]["utci_c_fore"]["skala"]
    assert vs_p2["utci_max_c"] - vs_p2["utci_min_c"] > 2.0
    assert (sk_p2["min"] > vs_p2["utci_min_c"] + 0.1) or (
        sk_p2["max"] < vs_p2["utci_max_c"] - 0.1
    )
    assert (sk_p2["max"] - sk_p2["min"]) < (vs_p2["utci_max_c"] - vs_p2["utci_min_c"])
    assert (sk_p2["max"] - sk_p2["min"]) < (sk_fast["max"] - sk_fast["min"])
    assert sk_fast["max"] - sk_fast["min"] >= 30.0


@pytest.mark.tier1
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t1_vatten_pa_sol_utci_ekologi_kartor_och_solstatistik_maskar_vatten(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`FARG_VATTEN` ritas end-to-end på sol-/UTCI-/ekologikartor och vatten maskas ur marksolstatistik."""
    # 1. Direkt `markslag == 8` maskas ur `dagsljus.soltimmar_mark` markstatistik
    storlek = 16
    ruta_utan = syntetisk_k1_ruta_fabrik(
        mapp=tmp_path / "k1_utan_vatten" / "mm_utan",
        storlek=storlek,
        upplosning_m=2.0,
        terrang_z=np.full((storlek, storlek), 10.0, dtype=np.float32),
        markslag=np.full((storlek, storlek), HARDGJORT, dtype=np.uint8),
        byggnader=[
            ByggnadsKandidat(
                byggnad_id="b_skugga",
                polygon=(
                    (-209996.0, 6413506.0),
                    (-209980.0, 6413506.0),
                    (-209980.0, 6413514.0),
                    (-209996.0, 6413514.0),
                    (-209996.0, 6413506.0),
                ),
                kalla="k1_laser",
                hojd_m=20.0,
            )
        ],
    )
    slag_med = np.full((storlek, storlek), HARDGJORT, dtype=np.uint8)
    # Skuggad remsa direkt norr om byggnaden markeras som vatten (markslag = 8)
    slag_med[4:7, 2:14] = VATTEN
    ruta_med = syntetisk_k1_ruta_fabrik(
        mapp=tmp_path / "k1_med_vatten" / "mm_med",
        storlek=storlek,
        upplosning_m=2.0,
        terrang_z=np.full((storlek, storlek), 10.0, dtype=np.float32),
        markslag=slag_med,
        byggnader=[
            ByggnadsKandidat(
                byggnad_id="b_skugga",
                polygon=(
                    (-209996.0, 6413506.0),
                    (-209980.0, 6413506.0),
                    (-209980.0, 6413514.0),
                    (-209996.0, 6413514.0),
                    (-209996.0, 6413506.0),
                ),
                kalla="k1_laser",
                hojd_m=20.0,
            )
        ],
    )
    sol_param = {
        "datum": ["2026-06-21"],
        "steg_min": 60.0,
        "azimutriktningar": 36,
        "cellstorlek_m": 2.0,
    }
    ut_utan = _kor_losare_i_mapp(
        "dagsljus.soltimmar_mark", ruta_utan, tmp_path / "ut_utan", parametrar=sol_param
    )
    ut_med = _kor_losare_i_mapp(
        "dagsljus.soltimmar_mark", ruta_med, tmp_path / "ut_med", parametrar=sol_param
    )
    sol_arr_utan, _ = las_geotiff(tmp_path / "ut_utan" / "soltimmar.tif")
    slag_disk, _ = las_geotiff(ruta_med / "markslag.tif")
    forvantad_ej_vatten = float(np.nanmean(sol_arr_utan[slag_disk != VATTEN]))
    forvantad_enbart_mark = float(
        np.nanmean(sol_arr_utan[(slag_disk != VATTEN) & (slag_disk != BYGGNAD)])
    )
    omaskad_ej_byggnad = float(np.nanmean(sol_arr_utan[slag_disk != BYGGNAD]))

    actual_medel = float(ut_med.matvarden["soltimmar_medel_h"])
    assert (
        abs(actual_medel - forvantad_ej_vatten) < 1e-4
        or abs(actual_medel - forvantad_enbart_mark) < 1e-4
    ), (
        f"soltimmar_medel_h={actual_medel} matchade varken {forvantad_ej_vatten} (~VATTEN) "
        f"eller {forvantad_enbart_mark} (~VATTEN & ~BYGGNAD)"
    )
    assert actual_medel != pytest.approx(ut_utan.matvarden["soltimmar_medel_h"], abs=1e-3)
    assert actual_medel != pytest.approx(omaskad_ej_byggnad, abs=1e-3)

    # 2. FARG_VATTEN ritas end-to-end på soltimmar-, ekologi- och UTCI-kartor via FlodenTjanst / skissrapport
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=20,
        upplosning_m=2.0,
        med_byggnad=True,
        med_vatten=True,
        med_nmd=True,
        med_horisont_k=180,
    )
    assert info["nmd_fil"] is not None
    rel_nmd = Path(os.path.relpath(info["nmd_fil"].resolve(), info["fdir"].resolve())).as_posix()
    _bygg_sol_projekt_k1_json(
        info["fdir"],
        info["k1_rot"],
        fraga_id="m2-vatten-kartor",
        analyser=[
            {
                "id": "sol",
                "losare": "dagsljus.soltimmar_mark",
                "parametrar": {
                    "datum": ["2026-06-21"],
                    "steg_min": 60.0,
                    "azimutriktningar": 36,
                    "cellstorlek_m": 2.0,
                },
            },
            {
                "id": "ekologi",
                "losare": "ekologi.konnektivitet",
                "parametrar": {"natverk": "barrskog-nacka"},
                "indata": {"nmd": rel_nmd},
            },
        ],
    )
    st_k, _ = e2e_api_app.fragor.kor_synkront("m2-vatten-kartor", "k-m2-vatten", projekt_id=info["pid"])
    assert st_k["status"] == "klar"
    st_vs, vs_svar = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"]},
    )
    assert st_vs == 200, vs_svar

    tjanst = FlodenTjanst(e2e_api_app, rot=REPO_ROT, mcp_mapp=tmp_path / "mcp_vatten")
    vatten_rgb = np.array(FARG_VATTEN, dtype=np.uint8)
    for analys_id, roll in (("sol", "soltimmar"), ("ekologi", "stromtathet")):
        png_b, _ = tjanst.karta("k-m2-vatten", analys_id, typ="bas", roll=roll)
        arr_rgb = np.asarray(Image.open(BytesIO(png_b)).convert("RGB"))
        assert int(np.all(arr_rgb == vatten_rgb, axis=-1).sum()) > 50

    rt = RapportTjanst(tjanst, rapportmapp=e2e_api_app.rapportmapp)
    rapport = rt.skapa(
        projekt=info["pid"],
        amne="samlad",
        korningar=["k-m2-vatten"],
        ai_stod=False,
        av="test",
    )
    utci_kartor = [
        k
        for k in rapport.kartor
        if "utci" in str(k.meta.get("roll") or k.analys).lower()
    ]
    assert utci_kartor, f"Saknar renderad UTCI-karta i {[k.kart_id for k in rapport.kartor]}"
    utci_png_fil = rt.arkiv.rapportmapp(rapport.rapport_id) / utci_kartor[0].fil
    assert utci_png_fil.is_file()
    utci_rgb = np.asarray(Image.open(utci_png_fil).convert("RGB"))
    assert int(np.all(utci_rgb == vatten_rgb, axis=-1).sum()) > 50


@pytest.mark.tier2
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t2_platt_raster_under_p2_p98_ingen_division_med_noll(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Platt raster (`min == max`) under `p2–p98` delar aldrig med noll eller ger NaN-PNG."""
    platt = np.full((12, 12), 29.8, dtype=np.float32)
    bild = rita_bild(platt, "varme", lo=29.8, hi=29.8)
    rgba = np.asarray(Image.open(BytesIO(bild.png)).convert("RGBA"))
    assert rgba.shape == (12, 12, 4)
    assert bool(np.all(rgba[..., 3] == 255))

    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=16,
        upplosning_m=2.0,
        med_byggnad=False,
        med_horisont_k=180,
    )
    st, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"], "kontrast": "p2_p98"},
    )
    assert st == 200, vs
    lag = vs["lager"]["utci_c_fore"]
    assert (
        vs.get("kontrast") == "p2_p98"
        or lag.get("kontrast") == "p2_p98"
        or (lag.get("teckenforklaring") or {}).get("kontrast") == "p2_p98"
    )
    assert math.isfinite(lag["skala"]["min"]) and math.isfinite(lag["skala"]["max"])
    assert lag["skala"]["min"] <= lag["skala"]["max"]
    st_png, _, png_b = _http_raw(e2e_api_app, info["w_anna"], "GET", lag["png"])
    assert st_png == 200 and png_b.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.tier2
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t2_enbart_vatten_eller_nan_solstatistik_gracios_hantering(
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Enbart vatten (`markslag == 8`) och enbart `NaN`-terräng hanteras graciöst utan krasch."""
    storlek = 12
    sol_param = {
        "datum": ["2026-06-21"],
        "steg_min": 60.0,
        "azimutriktningar": 36,
        "cellstorlek_m": 2.0,
    }

    ruta_vatten = syntetisk_k1_ruta_fabrik(
        mapp=tmp_path / "k1_bara_vatten" / "mm_vatten",
        storlek=storlek,
        upplosning_m=2.0,
        terrang_z=np.full((storlek, storlek), 5.0, dtype=np.float32),
        markslag=np.full((storlek, storlek), VATTEN, dtype=np.uint8),
    )
    try:
        ut = _kor_losare_i_mapp(
            "dagsljus.soltimmar_mark",
            ruta_vatten,
            tmp_path / "ut_bara_vatten",
            parametrar=sol_param,
        )
    except LosarFel:
        pass
    else:
        assert ut.matvarden["soltimmar_medel_h"] is None
        assert ut.matvarden["soltimmar_min_h"] is None
        assert ut.matvarden["soltimmar_max_h"] is None

    ruta_nan = syntetisk_k1_ruta_fabrik(
        mapp=tmp_path / "k1_bara_nan" / "mm_nan",
        storlek=storlek,
        upplosning_m=2.0,
        terrang_z=np.full((storlek, storlek), np.nan, dtype=np.float32),
        markslag=np.full((storlek, storlek), HARDGJORT, dtype=np.uint8),
    )
    try:
        ut_nan = _kor_losare_i_mapp(
            "dagsljus.soltimmar_mark",
            ruta_nan,
            tmp_path / "ut_bara_nan",
            parametrar=sol_param,
        )
    except LosarFel:
        pass
    else:
        assert ut_nan.matvarden["soltimmar_medel_h"] is None
        assert ut_nan.matvarden["soltimmar_min_h"] is None
        assert ut_nan.matvarden["soltimmar_max_h"] is None


@pytest.mark.tier2
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t2_extrema_varden_utci_och_sol_mappas_till_andklasser() -> None:
    """Extrema UTCI (`-35 °C`, `+55 °C`) och sol (`0 h`, `18 h`) hamnar i lägsta/högsta klass."""
    utci_stil = FIGURSTILAR["mikroklimat_utci"]
    sol_stil = FIGURSTILAR["dagsljus_soltimmar"]
    assert len(utci_stil.klasser) >= 9
    assert len(sol_stil.klasser) >= 8

    utci_rgb = klassificera_raster(np.array([[-35.0, 55.0]], dtype=np.float64), utci_stil)
    assert tuple(utci_rgb[0, 0]) == utci_stil.klasser[0].farg
    assert tuple(utci_rgb[0, 1]) == utci_stil.klasser[-1].farg

    sol_rgb = klassificera_raster(np.array([[0.0, 18.0]], dtype=np.float64), sol_stil)
    assert tuple(sol_rgb[0, 0]) == sol_stil.klasser[0].farg
    assert tuple(sol_rgb[0, 1]) == sol_stil.klasser[-1].farg


@pytest.mark.tier2
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t2_p2_p98_kontrast_mot_fast_skala_pa_smalt_band(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Smalbandigt UTCI-intervall med ~1 % utstickare klipps av p2–p98 och skiljs från fast skala."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=24,
        upplosning_m=2.0,
        med_byggnad=True,
        med_spira=True,
        med_horisont_k=180,
    )
    payload = {
        "omrade_id": info["pid"],
        "t_luft_c": 27.5,
        "relativ_fuktighet_pct": 45.0,
        "vind_10m_m_s": 1.5,
        "sol_direkt_w_m2": 500.0,
        "sol_diffus_w_m2": 100.0,
        "solhojd_grad": 55.0,
        "solazimut_grad": 180.0,
    }
    st_p2, vs_p2 = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {**payload, "kontrast": "p2_p98"},
    )
    st_fast, vs_fast = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {**payload, "kontrast": "fast"},
    )
    assert st_p2 == 200 and st_fast == 200
    sk_p2 = vs_p2["lager"]["utci_c_fore"]["skala"]
    sk_fast = vs_fast["lager"]["utci_c_fore"]["skala"]
    assert vs_p2["utci_max_c"] - vs_p2["utci_min_c"] > 2.0
    assert (sk_p2["min"] > vs_p2["utci_min_c"] + 0.1) or (
        sk_p2["max"] < vs_p2["utci_max_c"] - 0.1
    )
    assert (sk_p2["max"] - sk_p2["min"]) < (vs_p2["utci_max_c"] - vs_p2["utci_min_c"])
    assert sk_p2["max"] - sk_p2["min"] < 15.0
    assert sk_fast["max"] - sk_fast["min"] >= 30.0

    _, _, png_p2 = _http_raw(
        e2e_api_app, info["w_anna"], "GET", vs_p2["lager"]["utci_c_fore"]["png"]
    )
    _, _, png_fast = _http_raw(
        e2e_api_app, info["w_anna"], "GET", vs_fast["lager"]["utci_c_fore"]["png"]
    )
    assert png_p2 != png_fast


@pytest.mark.tier2
@pytest.mark.feature("F5")
@pytest.mark.target_milestone("M2")
def test_f5_t2_ogiltig_stil_eller_kontrastlage_ger_explicit_fel(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Ogiltig figurstil/palett eller ogiltigt kontrastläge ger explicit fel (FigurFel/LagerFel/400)."""
    with pytest.raises(FigurFel):
        hamta_figurstil("ogiltig_figurstil_xyz")
    with pytest.raises(LagerFel):
        rita_bild(np.ones((4, 4), dtype=np.float32), "ogiltig_palett_xyz", lo=0.0, hi=1.0)

    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=16,
        upplosning_m=2.0,
        med_byggnad=False,
        med_horisont_k=180,
    )
    st, svar = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"], "kontrast": "ogiltigt_lage_xyz"},
    )
    assert st in (400, 422), svar
    assert "fel" in svar


# ===========================================================================
# F6: Spår 2 — UTCI with GPU Horizon (K=180) & 4-Step Diurnal Profile + GeoTIFFs
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_f6_t1_gyf_utci_anvander_forberaknad_horisont_k180(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`gyf_utci` laddar och använder förberäknad `horisont.npz` (`K=180`)."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=20,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=180,
    )
    assert info["horisont_npz"] is not None and info["horisont_npz"].is_file()
    h_rad, _ = las_horisont_profil(info["horisont_npz"])
    assert h_rad.shape[0] == 180

    st, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"]},
    )
    assert st == 200, vs
    assert vs["parametrar"]["antal_riktningar"] == 180

    # Kontrollera att SVF kommer från 180-riktningsprofilen och inte 16-riktnings CPU-loop
    svf_k180 = svf_fran_horisont(h_rad.astype(np.float64), axel=0)
    # Aktiv fönster-mask i K1-rutan (utan byggnad och 1 cell marginal från karna_3011)
    ruta_mapp = info["k1_ruta"]
    slag, _ = las_geotiff(ruta_mapp / "markslag.tif")
    aktiv_ref = (slag[1:-1, 1:-1] != BYGGNAD)
    svf_ref_medel = float(np.mean(svf_k180[1:-1, 1:-1][aktiv_ref]))
    assert vs["geometri"]["svf_medel_fore"] == pytest.approx(svf_ref_medel, abs=1e-6)


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_f6_t1_dygnsprofil_4_steg_09_12_15_18_och_dygn_max(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Dygnsprofilen beräknar alla 4 fasta sommarstegen (`09, 12, 15, 18`) + `utci_dygn_max_c`."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=20,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=180,
    )
    st, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"], "forval": "sommardag_dygnsprofil"},
    )
    assert st == 200, vs
    dygn = vs.get("dygnsprofil")
    assert isinstance(dygn, Mapping), vs
    steg = dygn.get("steg")
    assert isinstance(steg, list) and len(steg) == 4
    timmar = [int(s["timme"]) for s in steg]
    assert timmar == [9, 12, 15, 18]
    assert "utci_dygn_max_c" in vs or "utci_dygn_max_c" in dygn
    for s in steg:
        assert s["utci_medel_c"] is not None and math.isfinite(s["utci_medel_c"])
        assert s["utci_max_c"] >= s["utci_medel_c"]


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_f6_t1_deterministisk_paritet_k180_mot_berakna_varmestress(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Deterministisk `< 1e-12 °C`-paritet mellan K=180-pipeline och `berakna_varmestress`."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=16,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=180,
    )
    assert info["horisont_npz"] is not None
    h_rad, _ = las_horisont_profil(info["horisont_npz"])
    assert h_rad.shape[0] == 180

    # Välj en enda fri markcell som projektavgränsning för exakt enpunktsjämförelse i float64
    ox, oy, _ = info["origo"]
    pt_x0, pt_y0 = ox + 4.0, oy + 4.0
    p_fil = info["pmapp"] / "projekt.json"
    pdok = json.loads(p_fil.read_text(encoding="utf-8"))
    pdok["avgransning_3011"] = [pt_x0, pt_y0, pt_x0 + 2.0, pt_y0 + 2.0]
    p_fil.write_text(json.dumps(pdok, indent=2), encoding="utf-8")

    t_luft = 30.0
    rh = 45.0
    vind = 1.5
    sol_dir = 750.0
    sol_diff = 120.0
    solh_grad = 50.0
    solaz_grad = 180.0

    st, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {
            "omrade_id": info["pid"],
            "t_luft_c": t_luft,
            "relativ_fuktighet_pct": rh,
            "vind_10m_m_s": vind,
            "sol_direkt_w_m2": sol_dir,
            "sol_diffus_w_m2": sol_diff,
            "solhojd_grad": solh_grad,
            "solazimut_grad": solaz_grad,
        },
    )
    assert st == 200, vs
    assert vs["parametrar"]["antal_riktningar"] == 180

    # Hitta samma cell (rad, kol) i 16x16-rutan (cellmitt (ox+5, oy+5) -> kol=2, rad=16-3=13)
    kol = int(math.floor((pt_x0 + 1.0 - ox) / 2.0))
    rad = int(math.floor((oy + 32.0 - (pt_y0 + 1.0)) / 2.0))
    h_pt = h_rad[:, rad, kol].astype(np.float64)
    svf_ref = float(1.0 - np.mean(np.sin(h_pt) ** 2))
    solh_rad = math.radians(solh_grad)
    solaz_rad = math.radians(solaz_grad) % (2.0 * math.pi)
    pos = solaz_rad * (180.0 / (2.0 * math.pi))
    i0 = int(math.floor(pos)) % 180
    i1 = (i0 + 1) % 180
    f = pos - math.floor(pos)
    h_sol = h_pt[i0] * (1.0 - f) + h_pt[i1] * f
    skugga_ref = 1.0 if solh_rad > h_sol else 0.0

    ref = berakna_varmestress(
        svf=svf_ref,
        skuggmask=skugga_ref,
        solhojd_rad=solh_rad,
        sol_direkt_w_m2=sol_dir,
        sol_diffus_w_m2=sol_diff,
        t_luft_c=t_luft,
        relativ_fuktighet_pct=rh,
        vind_10m_m_s=vind,
    )
    assert abs(float(vs["utci_medel_c"]) - float(ref.utci.utci_c)) < 1e-12


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_f6_t1_exporterar_utci_och_tmrt_geotiff_epsg3011_float32(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Exporterar giltiga `utci_c.tif` och `t_mrt_c.tif` (`EPSG:3011`, `float32`)."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=18,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=180,
    )
    st, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"]},
    )
    assert st == 200, vs

    geotiff_filer = _hitta_geotiff_filer_for_varmestress(vs, info["pmapp"])
    assert "utci_c.tif" in geotiff_filer, f"Hittade inte utci_c.tif i {info['pmapp']}"
    assert "t_mrt_c.tif" in geotiff_filer, f"Hittade inte t_mrt_c.tif i {info['pmapp']}"

    for namn in ("utci_c.tif", "t_mrt_c.tif"):
        with rasterio.open(geotiff_filer[namn]) as ds:
            assert ds.crs is not None and ds.crs.to_epsg() == 3011
            assert ds.dtypes[0] == "float32"
            arr = ds.read(1)
            assert int(np.count_nonzero(np.isfinite(arr))) > 0


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_f6_t1_webb_api_varmestress_dygnssteg_och_lagerreferenser(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`POST /api/analys/varmestress` returnerar dygnsstegsmetadata samt PNG/GeoTIFF-referenser."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=18,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=180,
    )
    st, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"], "forval": "sommardag_dygnsprofil"},
    )
    assert st == 200, vs
    dygn = vs["dygnsprofil"]
    assert len(dygn["steg"]) == 4
    for s in dygn["steg"]:
        assert isinstance(s.get("png"), str) and s["png"].endswith(".png")
        st_p, _, png_b = _http_raw(e2e_api_app, info["w_anna"], "GET", s["png"])
        assert st_p == 200 and png_b.startswith(b"\x89PNG\r\n\x1a\n")

    geotiff_filer = _hitta_geotiff_filer_for_varmestress(vs, info["pmapp"])
    assert "utci_c.tif" in geotiff_filer and "t_mrt_c.tif" in geotiff_filer
    for post in vs["lager"].values():
        if isinstance(post, Mapping):
            assert post.get("geotiff") or post.get("geotiff_url")


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("baseline")
def test_f6_t2_vind_utanfor_intervall_ger_nan_och_ogiltig_klass() -> None:
    """Vind `< 0,5 m/s` eller `> 17 m/s` utan extrapolering ger `UTCI_KLASS_OGILTIG` och `NaN`."""
    res = berakna_utci(
        t_luft_c=30.0,
        t_mrt_c=45.0,
        vind_10m_m_s=np.array([0.2, 2.0, 20.0], dtype=np.float64),
        relativ_fuktighet_pct=45.0,
        tillat_extrapolering=False,
    )
    assert np.isnan(res.utci_c[0]) and res.klass_id[0] == UTCI_KLASS_OGILTIG
    assert np.isfinite(res.utci_c[1]) and res.klass_id[1] != UTCI_KLASS_OGILTIG
    assert np.isnan(res.utci_c[2]) and res.klass_id[2] == UTCI_KLASS_OGILTIG
    assert bool(res.utanfor_giltighetsomrade[0]) and bool(res.utanfor_giltighetsomrade[2])
    assert not bool(res.utanfor_giltighetsomrade[1])
    assert res.varningar


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_f6_t2_nan_byggnad_vatten_forblir_nan_i_utci_och_tmrt_geotiff(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`NaN`-, byggnads- och vattenpixlar förblir `NaN` i exporterade `utci_c.tif` / `t_mrt_c.tif`."""
    storlek = 20
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=storlek,
        upplosning_m=2.0,
        med_byggnad=True,
        med_vatten=True,
        med_nan_hal=True,
        med_horisont_k=180,
    )
    st, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"]},
    )
    assert st == 200, vs
    geotiff_filer = _hitta_geotiff_filer_for_varmestress(vs, info["pmapp"])
    assert "utci_c.tif" in geotiff_filer and "t_mrt_c.tif" in geotiff_filer

    slag_raw, _ = las_geotiff(info["k1_ruta"] / "markslag.tif")
    terr_raw, _ = las_geotiff(info["k1_ruta"] / "terrang.tif")
    # Projektfönstret klipper bort 1 cell marginal runt om (`karna_3011`)
    slag_win = slag_raw[1:-1, 1:-1]
    terr_win = terr_raw[1:-1, 1:-1]
    bygg_win = slag_win == BYGGNAD
    vatten_win = slag_win == VATTEN
    nan_win = ~np.isfinite(terr_win)
    land_win = (~bygg_win) & (~vatten_win) & np.isfinite(terr_win)

    for namn in ("utci_c.tif", "t_mrt_c.tif"):
        arr, _ = las_geotiff(geotiff_filer[namn])
        assert arr.shape == slag_win.shape
        assert bool(np.all(np.isnan(arr[bygg_win])))
        assert bool(np.all(np.isnan(arr[vatten_win])))
        assert bool(np.all(np.isnan(arr[nan_win])))
        assert bool(np.all(np.isfinite(arr[land_win])))


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_f6_t2_saknad_eller_korrupt_horisont_npz_gracios_hantering(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Korrupt eller saknad `horisont.npz` ger explicit fel eller graciös CPU-fallback."""
    # 1. Korrupt horisont.npz
    info_korrupt = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=16,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=180,
        korrupt_horisont=True,
    )
    assert info_korrupt["horisont_npz"] is not None
    with pytest.raises(HorisontFel):
        las_horisont_profil(info_korrupt["horisont_npz"])

    st_k, vs_k = _http_json(
        e2e_api_app,
        info_korrupt["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info_korrupt["pid"]},
    )
    if st_k == 200:
        assert any("horisont" in w.lower() for w in vs_k.get("varningar", []))
    else:
        assert st_k in (400, 422), vs_k
        assert "horisont" in str(vs_k.get("fel", "")).lower()

    # 2. Saknad horisont.npz (K46-geografi utan lager.horisont)
    info_saknad = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path / "saknad_horisont",
        syntetisk_k1_ruta_fabrik,
        storlek=16,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=None,
    )
    assert info_saknad["horisont_npz"] is None
    st_s, vs_s = _http_json(
        e2e_api_app,
        info_saknad["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info_saknad["pid"]},
    )
    if st_s == 200:
        assert vs_s["utci_medel_c"] is not None and math.isfinite(float(vs_s["utci_medel_c"]))
    else:
        assert st_s in (400, 422), vs_s
        assert "fel" in vs_s


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("M2")
def test_f6_t2_dygn_max_ar_punktvis_storre_an_alla_dygnssteg(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`utci_dygn_max_c >= max(utci_09, utci_12, utci_15, utci_18)` punktvis och i statistik."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=18,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=180,
    )
    st, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"], "forval": "sommardag_dygnsprofil"},
    )
    assert st == 200, vs
    dygn = vs["dygnsprofil"]
    steg_max = max(float(s["utci_max_c"]) for s in dygn["steg"])
    assert float(vs["utci_max_c"]) >= steg_max - 1e-6

    geotiff_filer = _hitta_geotiff_filer_for_varmestress(vs, info["pmapp"])
    assert "utci_c.tif" in geotiff_filer
    dygn_max_arr, _ = las_geotiff(geotiff_filer["utci_c.tif"])

    steg_tifs: list[Path] = []
    for s in dygn["steg"]:
        gt = s.get("geotiff") or s.get("geotiff_fil")
        if isinstance(gt, str) and Path(gt).is_file():
            steg_tifs.append(Path(gt))
    if len(steg_tifs) < 4:
        steg_tifs = sorted(
            p
            for p in info["pmapp"].rglob("utci_*_c.tif")
            if any(f"_{h:02d}" in p.name or f"_{h}_" in p.name for h in (9, 12, 15, 18))
        )
    assert len(steg_tifs) == 4, (
        f"Förväntade 4 dygnsstegs-GeoTIFF (09/12/15/18), hittade {steg_tifs}"
    )
    steg_arrs = [las_geotiff(f)[0] for f in steg_tifs]
    pw_max = np.nanmax(np.stack(steg_arrs, axis=0), axis=0)
    ok = np.isfinite(dygn_max_arr) & np.isfinite(pw_max)
    assert bool(np.any(ok))
    assert bool(np.all(dygn_max_arr[ok] >= pw_max[ok] - 1e-5))


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.target_milestone("baseline")
def test_f6_t2_ogiltig_timme_eller_forval_avvisas_med_400_422(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Ogiltigt förval eller ogiltig solvinkel avvisas med HTTP 400/422."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=14,
        upplosning_m=2.0,
        med_byggnad=False,
        med_horisont_k=None,
    )
    for ogiltig_payload in (
        {"omrade_id": info["pid"], "forval": "ogiltigt_utci_forval"},
        {"omrade_id": info["pid"], "solhojd_grad": 95.0},
        {"omrade_id": info["pid"], "solazimut_grad": -10.0},
    ):
        st, svar = _http_json(
            e2e_api_app,
            info["w_anna"],
            "POST",
            "/api/analys/varmestress",
            ogiltig_payload,
        )
        assert st in (400, 422), (ogiltig_payload, st, svar)
        assert "fel" in svar


# ===========================================================================
# F7: Spår 2 — Complete Multi-Domain Map Pack
# ===========================================================================


def _skapa_flerdoman_korningar_och_tjanst(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
    *,
    med_trafik: bool = True,
    med_extra_sol: bool = True,
) -> tuple[dict[str, Any], RapportTjanst, list[str]]:
    """Skapar projekt med körningar i skyfall, dagsljus, ekologi, UTCI och ev. luft_skiss."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=20,
        upplosning_m=2.0,
        med_byggnad=True,
        med_vatten=True,
        med_nmd=True,
        med_horisont_k=180,
    )
    rel_nmd = Path(
        os.path.relpath(info["nmd_fil"].resolve(), info["fdir"].resolve())
    ).as_posix()

    dagsljus_analyser: list[dict[str, Any]] = [
        {
            "id": "sol",
            "losare": "dagsljus.soltimmar_mark",
            "parametrar": {
                "datum": ["2026-06-21"],
                "steg_min": 60.0,
                "azimutriktningar": 36,
                "cellstorlek_m": 2.0,
            },
        },
        {
            "id": "vsc",
            "losare": "dagsljus.vsc_fasad",
            "parametrar": {
                "azimutriktningar": 16,
                "fasad_steg_m": 4.0,
                "cellstorlek_m": 2.0,
            },
        },
    ]
    if med_extra_sol:
        dagsljus_analyser.extend(
            [
                {
                    "id": "sammanhangande",
                    "losare": "dagsljus.soltimmar_sammanhangande",
                    "parametrar": {
                        "datum": ["2026-06-21"],
                        "steg_min": 60.0,
                        "azimutriktningar": 36,
                        "cellstorlek_m": 2.0,
                    },
                },
                {
                    "id": "svf",
                    "losare": "dagsljus.svf_mark",
                    "parametrar": {"azimutriktningar": 36, "cellstorlek_m": 2.0},
                },
            ]
        )

    _bygg_sol_projekt_k1_json(
        info["fdir"],
        info["k1_rot"],
        fraga_id="m2-skyfall",
        analyser=[
            {
                "id": "skyfall",
                "losare": "vatten.statisk_fyllning",
                "parametrar": {"regn_mm": 60.0},
            }
        ],
    )
    _bygg_sol_projekt_k1_json(
        info["fdir"],
        info["k1_rot"],
        fraga_id="m2-dagsljus",
        analyser=dagsljus_analyser,
    )
    _bygg_sol_projekt_k1_json(
        info["fdir"],
        info["k1_rot"],
        fraga_id="m2-ekologi",
        analyser=[
            {
                "id": "ekologi",
                "losare": "ekologi.konnektivitet",
                "parametrar": {"natverk": "barrskog-nacka"},
                "indata": {"nmd": rel_nmd},
            }
        ],
    )
    kids: list[str] = []
    for fid, kid in (
        ("m2-skyfall", "k-f7-skyfall"),
        ("m2-dagsljus", "k-f7-dagsljus"),
        ("m2-ekologi", "k-f7-ekologi"),
    ):
        st, _ = e2e_api_app.fragor.kor_synkront(fid, kid, projekt_id=info["pid"])
        assert st["status"] == "klar", st
        kids.append(kid)

    # Spara GYF och UTCI i projektets analys_resultat
    st_gyf, gyf_svar = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/gyf",
        {"omrade_id": info["pid"], "profil": "goteborg"},
    )
    assert st_gyf == 200
    st_vs, vs_svar = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        "/api/analys/varmestress",
        {"omrade_id": info["pid"]},
    )
    assert st_vs == 200
    info["gyf_svar"] = gyf_svar
    info["vs_svar"] = vs_svar
    info["luft_svar"] = None

    if med_trafik:
        ox, oy, sida_m = info["origo"]
        vindros = {
            "station_id": "71420",
            "station_namn": "Göteborg A",
            "ar": 2024,
            "medelvind_m_s": 3.5,
            "andel_svag_vind_pct": 10.0,
            "sektorer": [
                {"namn": f"S{i}", "andel_pct": 100.0 / 16.0, "medelvind_m_s": 3.5}
                for i in range(16)
            ],
        }
        st_lu, luft_svar = _http_json(
            e2e_api_app,
            info["w_anna"],
            "POST",
            "/api/analys/luft_skiss",
            {
                "omrade_id": info["pid"],
                "anvand_skiss_schablon": True,
                "vindros": vindros,
                "vagsegment": [
                    {
                        "id": "gata_1",
                        "gatunamn": "Testgatan",
                        "koordinater": [[ox + 4.0, oy + 6.0], [ox + sida_m - 4.0, oy + 6.0]],
                        "adt_fordon_dygn": 8000.0,
                        "hastighet_km_h": 40.0,
                        "andel_tung_pct": 6.0,
                    }
                ],
            },
        )
        assert st_lu == 200, luft_svar
        info["luft_svar"] = luft_svar

    tjanst = FlodenTjanst(e2e_api_app, rot=REPO_ROT, mcp_mapp=tmp_path / "mcp_f7")
    rt = RapportTjanst(tjanst, rapportmapp=e2e_api_app.rapportmapp)
    return info, rt, kids


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_f7_t1_primar_kartroll_och_skissrapport_kartor_inkluderar_alla_domaner(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`_PRIMAR_KARTROLL` och `skissrapport._kartor()` täcker skyfall, sol, VSC, UTCI, GYF och luft."""
    assert "max_djup" in _PRIMAR_KARTROLL.get("skyfall", ())
    dl_roller = set(_PRIMAR_KARTROLL.get("dagsljus", ()))
    assert "soltimmar" in dl_roller
    assert "vsc_fasad" in dl_roller or "vsc" in dl_roller
    assert "sammanhangande_soltimmar" in dl_roller
    assert "svf" in dl_roller
    eko_roller = set(_PRIMAR_KARTROLL.get("ekologi", ()))
    assert "stromtathet" in eko_roller
    assert "gyf" in eko_roller

    info, rt, kids = _skapa_flerdoman_korningar_och_tjanst(
        e2e_api_app, e2e_miljo, tmp_path, syntetisk_k1_ruta_fabrik, med_trafik=True
    )
    r = rt.skapa(
        projekt=info["pid"],
        amne="samlad",
        korningar=kids,
        ai_stod=False,
        av="test",
    )
    roller = {str(k.meta.get("roll") or k.analys) for k in r.kartor}
    assert "max_djup" in roller
    assert "soltimmar" in roller
    assert "stromtathet" in roller
    assert any("utci" in x for x in roller), f"Saknar UTCI-karta i {roller}"
    assert any("vsc" in x for x in roller), f"Saknar VSC-fasadkarta i {roller}"
    assert any("gyf" in x for x in roller), f"Saknar GYF-karta i {roller}"
    assert any("luft" in x or "no2" in x for x in roller), f"Saknar luft_skiss-karta i {roller}"


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_f7_t1_sammanhangande_soltimmar_och_svf_inkluderas_nar_tillgangliga(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`sammanhangande_soltimmar` och `svf` inkluderas i dagsljusrapport när de finns."""
    info, rt, kids = _skapa_flerdoman_korningar_och_tjanst(
        e2e_api_app, e2e_miljo, tmp_path, syntetisk_k1_ruta_fabrik, med_extra_sol=True
    )
    dagsljus_kid = kids[1]
    r = rt.skapa(
        projekt=info["pid"],
        amne="dagsljus",
        korningar=[dagsljus_kid],
        ai_stod=False,
        av="test",
    )
    roller = {str(k.meta.get("roll") or "") for k in r.kartor}
    assert "soltimmar" in roller
    assert "sammanhangande_soltimmar" in roller
    assert "svf" in roller


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_f7_t1_samlad_rapport_samlar_kartor_over_alla_aktiva_domaner(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`samlad.py` samlar kartor över alla aktiva domäner och `amne_for_karta` mappar dem."""
    from rapport.samlad import aktiva_amnen, amne_for_karta

    info, rt, kids = _skapa_flerdoman_korningar_och_tjanst(
        e2e_api_app, e2e_miljo, tmp_path, syntetisk_k1_ruta_fabrik, med_trafik=True
    )
    r = rt.skapa(
        projekt=info["pid"],
        amne="samlad",
        korningar=kids,
        ai_stod=False,
        av="test",
    )
    aktiva = set(aktiva_amnen(r))
    assert {"skyfall", "dagsljus", "ekologi"}.issubset(aktiva)
    karta_amnen = {amne_for_karta(r, k) for k in r.kartor}
    assert {"skyfall", "dagsljus", "ekologi", "luft"}.issubset(karta_amnen)
    for k in r.kartor:
        fil = rt.arkiv.rapportmapp(r.rapport_id) / k.fil
        assert fil.is_file() and fil.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_f7_t1_skissrapport_pdf_och_docx_baddar_in_flerdomans_kartfigurer(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`skissrapport` PDF- och DOCX-export bäddar in de genererade flerdomänskartorna."""
    info, rt, kids = _skapa_flerdoman_korningar_och_tjanst(
        e2e_api_app, e2e_miljo, tmp_path, syntetisk_k1_ruta_fabrik, med_trafik=True
    )
    r = rt.skapa(
        projekt=info["pid"],
        amne="samlad",
        korningar=kids,
        ai_stod=False,
        av="test",
    )
    for kw in pastaenden_for(rt, r):
        rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)

    kontroll = rt.kontrollera(r.rapport_id, av="test")
    assert kontroll["godkand"], kontroll

    pdf_fil = Path(rt.exportera(r.rapport_id, "pdf", av="test"))
    docx_fil = Path(rt.exportera(r.rapport_id, "word", av="test"))
    pdf_bytes = pdf_fil.read_bytes()
    assert pdf_bytes.startswith(b"%PDF")
    assert pdf_bytes.count(b"/Subtype /Image") >= len(r.kartor)
    assert docx_fil.read_bytes().startswith(b"PK")

    doc = docx.Document(str(docx_fil))
    assert len(r.kartor) >= 6
    assert len(doc.inline_shapes) >= len(r.kartor)


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_f7_t1_weblager_exponerar_alla_aktiva_domanroller(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Webbens resultat-API exponerar alla aktiva domänroller med PNG/vektor och teckenförklaring."""
    info, _, kids = _skapa_flerdoman_korningar_och_tjanst(
        e2e_api_app, e2e_miljo, tmp_path, syntetisk_k1_ruta_fabrik, med_trafik=True
    )
    exponerade_roller: set[str] = set()

    def _har_stil_eller_legend(obj: Mapping[str, Any]) -> bool:
        if obj.get("teckenforklaring") or obj.get("stil"):
            return True
        geo = obj.get("geojson")
        if isinstance(geo, Mapping) and _har_stil_eller_legend(geo):
            return True
        feats = obj.get("features")
        if isinstance(feats, list) and feats:
            for feat in feats:
                if not isinstance(feat, Mapping):
                    continue
                props = feat.get("properties")
                if isinstance(props, Mapping) and any(
                    props.get(k) is not None
                    for k in ("farg", "bre_klass", "no2_klass", "klass_farg", "stil")
                ):
                    return True
        return False

    def _iter_lager_poster(
        obj: Any, fallback_roll: str | None = None
    ) -> list[tuple[str, Mapping[str, Any]]]:
        if obj is None:
            return []
        if isinstance(obj, Mapping):
            har_payload = any(
                bool(obj.get(k))
                for k in ("png", "png_url", "bild_url", "vektor_url", "geojson", "features", "url")
            )
            if obj.get("roll") or (fallback_roll and har_payload):
                return [(str(obj.get("roll") or fallback_roll), obj)]
            ut: list[tuple[str, Mapping[str, Any]]] = []
            for nyckel, varde in obj.items():
                if nyckel in (
                    "teckenforklaring",
                    "stil",
                    "skala",
                    "utbredning",
                    "synlig_utbredning",
                    "geotiff",
                ):
                    continue
                ny_fallback = (
                    str(nyckel)
                    if isinstance(nyckel, str) and not isinstance(varde, list | tuple)
                    else None
                )
                ut.extend(_iter_lager_poster(varde, ny_fallback))
            return ut
        if isinstance(obj, list | tuple):
            ut = []
            for elem in obj:
                ut.extend(_iter_lager_poster(elem, fallback_roll))
            return ut
        return []

    def _samla_lager(svar: Any) -> None:
        if isinstance(svar, Mapping) and ("lager" in svar or "vektorlager" in svar):
            poster = _iter_lager_poster(svar.get("lager")) + _iter_lager_poster(
                svar.get("vektorlager")
            )
        else:
            poster = _iter_lager_poster(svar)
        for roll, lag in poster:
            exponerade_roller.add(roll)
            har_raster = any(bool(lag.get(k)) for k in ("png", "png_url", "bild_url"))
            har_vektor = any(
                bool(lag.get(k)) for k in ("vektor_url", "geojson", "features", "url")
            )
            assert har_raster or har_vektor, (
                f"Lager {roll!r} saknar både raster- och vektorreferens: {lag}"
            )
            har_stil = _har_stil_eller_legend(lag)
            if not har_stil and har_vektor:
                v_url = lag.get("vektor_url") or lag.get("url")
                if isinstance(v_url, str) and v_url.startswith("/"):
                    st_v, v_dok = _http_json(e2e_api_app, info["w_anna"], "GET", v_url)
                    har_stil = st_v == 200 and _har_stil_eller_legend(v_dok)
            assert har_stil, (
                f"Lager {roll!r} saknar teckenförklaring eller stilmetadata: {lag}"
            )

    for kid in kids:
        st, res = _http_json(
            e2e_api_app, info["w_anna"], "GET", f"/api/korningar/{kid}/resultat"
        )
        assert st == 200, res
        _samla_lager(res)

    if not any("vsc" in r for r in exponerade_roller):
        st_vsc, vsc_dok = _http_json(
            e2e_api_app,
            info["w_anna"],
            "GET",
            f"/api/korningar/{kids[1]}/vektor/bas/vsc.json",
        )
        if st_vsc == 200 and isinstance(vsc_dok, Mapping) and _har_stil_eller_legend(vsc_dok):
            exponerade_roller.add("vsc_fasad")

    st_vs, vs = _http_json(
        e2e_api_app,
        info["w_anna"],
        "GET",
        f"/api/analys/varmestress?omrade_id={info['pid']}",
    )
    assert st_vs == 200, vs
    _samla_lager(vs)

    st_gyf, gyf_get = _http_json(
        e2e_api_app,
        info["w_anna"],
        "GET",
        f"/api/analys/gyf?omrade_id={info['pid']}",
    )
    assert st_gyf == 200, gyf_get
    _samla_lager(gyf_get)
    if isinstance(info.get("gyf_svar"), Mapping):
        _samla_lager(info["gyf_svar"])

    if isinstance(info.get("luft_svar"), Mapping):
        _samla_lager(info["luft_svar"])
    st_lu_get, luft_get = _http_json(
        e2e_api_app,
        info["w_anna"],
        "GET",
        f"/api/analys/luft_skiss?omrade_id={info['pid']}",
    )
    if st_lu_get == 200:
        _samla_lager(luft_get)

    assert {
        "max_djup",
        "soltimmar",
        "sammanhangande_soltimmar",
        "svf",
        "stromtathet",
        "utci_c",
        "t_mrt_c",
    }.issubset(exponerade_roller)
    assert any("vsc" in r for r in exponerade_roller), (
        f"Saknar VSC-fasad-weblager i {sorted(exponerade_roller)}"
    )
    assert any("gyf" in r for r in exponerade_roller), (
        f"Saknar GYF-weblager via /api/analys/gyf i {sorted(exponerade_roller)}"
    )
    assert any("luft" in r or "no2" in r for r in exponerade_roller), (
        f"Saknar luft_skiss/NO2-weblager i {sorted(exponerade_roller)}"
    )


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_f7_t2_luft_skiss_karta_utlamnas_graciost_utan_trafiklankar(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """`luft_skiss`-karta utelämnas graciöst (ingen krasch) när noll trafiklänkar finns."""
    assert "luft_skiss" in _PRIMAR_KARTROLL.get("luft", ())
    info, rt, kids = _skapa_flerdoman_korningar_och_tjanst(
        e2e_api_app, e2e_miljo, tmp_path, syntetisk_k1_ruta_fabrik, med_trafik=False
    )
    r = rt.skapa(
        projekt=info["pid"],
        amne="samlad",
        korningar=kids,
        ai_stod=False,
        av="test",
    )
    roller = {str(k.meta.get("roll") or k.analys) for k in r.kartor}
    assert "luft_skiss" not in roller
    for kw in pastaenden_for(rt, r):
        rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)
    assert rt.kontrollera(r.rapport_id, av="test")["godkand"]


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("M2")
def test_f7_t2_saknade_valfria_svf_och_sammanhangande_soltimmar_degraderar_graciost(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Saknade valfria `svf`/`sammanhangande_soltimmar` degraderar graciöst i dagsljusrapport."""
    dl_roller = set(_PRIMAR_KARTROLL.get("dagsljus", ()))
    assert {"soltimmar", "sammanhangande_soltimmar", "svf"}.issubset(dl_roller)

    info, rt, kids = _skapa_flerdoman_korningar_och_tjanst(
        e2e_api_app, e2e_miljo, tmp_path, syntetisk_k1_ruta_fabrik, med_extra_sol=False
    )
    r = rt.skapa(
        projekt=info["pid"],
        amne="dagsljus",
        korningar=[kids[1]],
        ai_stod=False,
        av="test",
    )
    roller = {str(k.meta.get("roll") or "") for k in r.kartor}
    assert "soltimmar" in roller
    assert "sammanhangande_soltimmar" not in roller
    assert "svf" not in roller


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("baseline")
def test_f7_t2_endomansrapport_enbart_skyfall_kraver_inte_utci(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Enämnesrapport med enbart `skyfall` lyckas utan att kräva `utci_c`."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=16,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=None,
    )
    _bygg_sol_projekt_k1_json(
        info["fdir"],
        info["k1_rot"],
        fraga_id="m2-bara-skyfall",
        analyser=[
            {"id": "skyfall", "losare": "vatten.statisk_fyllning", "parametrar": {"regn_mm": 50.0}}
        ],
    )
    st, _ = e2e_api_app.fragor.kor_synkront("m2-bara-skyfall", "k-bara-skyfall", projekt_id=info["pid"])
    assert st["status"] == "klar"

    tjanst = FlodenTjanst(e2e_api_app, rot=REPO_ROT, mcp_mapp=tmp_path / "mcp_bara_skyfall")
    rt = RapportTjanst(tjanst, rapportmapp=e2e_api_app.rapportmapp)
    r = rt.skapa(
        projekt=info["pid"],
        amne="skyfall",
        korningar=["k-bara-skyfall"],
        ai_stod=False,
        av="test",
    )
    roller = {str(k.meta.get("roll") or "") for k in r.kartor}
    assert "max_djup" in roller
    assert "utci_c" not in roller
    for kw in pastaenden_for(rt, r):
        rt.lagg_till_pastaende(r.rapport_id, forfattare="referensflode", av="test", **kw)
    kontroll = rt.kontrollera(r.rapport_id, av="test")
    assert kontroll["godkand"], kontroll
    assert Path(rt.exportera(r.rapport_id, "pdf", av="test")).read_bytes().startswith(b"%PDF")


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("baseline")
def test_f7_t2_korrupt_eller_tomt_raster_i_en_doman_ger_tydligt_fel(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Korrupt/tomt raster i en domän ger explicit fel i stället för tyst blank karta."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=16,
        upplosning_m=2.0,
        med_byggnad=True,
        med_horisont_k=None,
    )
    _bygg_sol_projekt_k1_json(
        info["fdir"],
        info["k1_rot"],
        fraga_id="m2-korrupt-skyfall",
        analyser=[
            {"id": "skyfall", "losare": "vatten.statisk_fyllning", "parametrar": {"regn_mm": 50.0}}
        ],
    )
    st, _ = e2e_api_app.fragor.kor_synkront("m2-korrupt-skyfall", "k-korrupt", projekt_id=info["pid"])
    assert st["status"] == "klar"

    # Skriv över max_djup.tif med ogiltig data och rensa eventuell cache
    kmapp = e2e_api_app.fragor.korningsmapp / "k-korrupt"
    webb_dir = kmapp / "webb"
    if webb_dir.exists():
        shutil.rmtree(webb_dir)
    for tif in kmapp.rglob("max_djup.tif"):
        tif.write_bytes(b"INTE_EN_GEOTIFF")

    with pytest.raises((LagerFel, K1FormatFel)):
        sammanfoga(list(kmapp.rglob("max_djup.tif")))
    with pytest.raises(FigurFel):
        klassificera_raster(np.empty((0, 0), dtype=np.float64), FIGURSTILAR["skyfall_djup"])

    tjanst = FlodenTjanst(e2e_api_app, rot=REPO_ROT, mcp_mapp=tmp_path / "mcp_korrupt")
    with pytest.raises((FlodenFel, LagerFel, K1FormatFel)):
        tjanst.karta("k-korrupt", "skyfall", typ="bas", roll="max_djup")


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.target_milestone("baseline")
def test_f7_t2_tom_korningslista_ger_strukturerat_fel(
    e2e_api_app: FlodenApiApp,
    e2e_miljo: Miljo,
    tmp_path: Path,
    syntetisk_k1_ruta_fabrik: Callable[..., Path],
) -> None:
    """Tom körningslista ger strukturerat fel (`RapportFel` / HTTP 400–422), inte ohanterat fel."""
    info = _skapa_k46_projekt_med_horisont(
        e2e_api_app,
        e2e_miljo,
        tmp_path,
        syntetisk_k1_ruta_fabrik,
        storlek=14,
        upplosning_m=2.0,
        med_byggnad=False,
        med_horisont_k=None,
    )
    tjanst = FlodenTjanst(e2e_api_app, rot=REPO_ROT, mcp_mapp=tmp_path / "mcp_tom")
    rt = RapportTjanst(tjanst, rapportmapp=e2e_api_app.rapportmapp)
    with pytest.raises(RapportFel):
        rt.skapa(projekt=info["pid"], amne="samlad", korningar=[], ai_stod=False, av="test")

    st, svar = _http_json(
        e2e_api_app,
        info["w_anna"],
        "POST",
        f"/api/projekt/{info['pid']}/rapporter",
        {"amne": "samlad", "korningar": []},
    )
    assert st in (400, 404, 422), svar
    assert "fel" in svar
