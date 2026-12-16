"""Webb-API för import av detaljerade 3D-modeller (Rhino `.3dm`, glTF `.glb`/`.gltf`, OBJ, zip).

Samma kärna som `tools/importera_3d.py` (`lapp.modell3d`), i två steg eftersom lagerrollerna
måste väljas av användaren och aldrig gissas:

1. `POST /api/projekt/<id>/cad/3d/las?filnamn=<namn>`: rå uppladdning (inte base64) upp till
   `max_3d_import_bytes()` (förval 300 MB, `FLODEN_MAX_3D_IMPORT_MB`). Filen sparas under
   cachemappen (`import3d/`) och lagren listas med trianglar och förslag på roll.
2. `POST /api/projekt/<id>/cad/3d/importera`: JSON med `uppladdning_id`, roll per lager,
   georeferens (från filen, angivet origo eller skattat ur kontrollpunkter) och inställningar.
   Svaret har samma form som CAD/BIM-importen (`floden-cad-import/v1`), så webben lägger husen i
   ritlagret som för en DXF eller IFC, plus redovisningen `import3d` och länkar till GeoPackage
   och terrängens GeoTIFF.
3. `GET /api/projekt/<id>/cad/3d/<uppladdning_id>/<modell.gpkg|terrang.tif>`: resultatfilerna.

Uppladdningar äldre än `UPPLADDNING_MAX_ALDER_S` tas bort vid nästa uppladdning.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import shutil
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from gemensamt.koordinater import HOJDSYSTEM
from lapp.cad_bim import CRS_EPSG_3011, CadBimFel, exportera_k50_till_gpkg
from webb.fel import FlodenWebbFel

if TYPE_CHECKING:
    from webb.api import FlodenApiApp

FORMAT_LAS_3D: Final[str] = "floden-import3d-las/v1"
FORMAT_CAD_IMPORT_WEBB: Final[str] = "floden-cad-import/v1"
STANDARD_MAX_3D_IMPORT_MB: Final[int] = 300
FLODEN_MAX_3D_IMPORT_MB_ENV: Final[str] = "FLODEN_MAX_3D_IMPORT_MB"
UPPLADDNING_MAX_ALDER_S: Final[float] = 24 * 3600.0
MAX_KONTROLLPUNKTER_BYTES: Final[int] = 20 * 1024 * 1024
TILLATNA_3D_ANDELSER: Final[tuple[str, ...]] = (".3dm", ".glb", ".gltf", ".obj", ".zip")
RESULTATFILER: Final[dict[str, str]] = {
    "modell.gpkg": "application/geopackage+sqlite3",
    "terrang.tif": "image/tiff",
}
_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def max_3d_import_bytes() -> int:
    """Största 3D-uppladdning i byte (`FLODEN_MAX_3D_IMPORT_MB`, förval 300 MB)."""
    raw = os.environ.get(FLODEN_MAX_3D_IMPORT_MB_ENV, "").strip()
    if not raw:
        return STANDARD_MAX_3D_IMPORT_MB * 1024 * 1024
    try:
        mb = float(raw)
    except ValueError as exc:
        raise ValueError(f"Ogiltigt värde i {FLODEN_MAX_3D_IMPORT_MB_ENV}={raw!r}.") from exc
    if not mb > 0:
        raise ValueError(f"{FLODEN_MAX_3D_IMPORT_MB_ENV} måste vara > 0.")
    return int(mb * 1024 * 1024)


def ar_3d_uppladdning(metod: str, sokvag: str) -> bool:
    """Sant för `POST /api/projekt/<id>/cad/3d/las`, som får en större kropp än andra anrop."""
    delar = [d for d in sokvag.split("?", 1)[0].split("/") if d]
    return (
        metod == "POST"
        and len(delar) == 6
        and delar[:2] == ["api", "projekt"]
        and delar[3:] == ["cad", "3d", "las"]
    )


# ------------------------------------------------------------------ lagring


def _projektmapp(app: FlodenApiApp, pid: str) -> Path:
    nyckel = hashlib.sha256(pid.encode("utf-8")).hexdigest()[:16]
    return app._cachemapp_sokvag / "import3d" / nyckel


def _uppladdningsmapp(app: FlodenApiApp, pid: str, uppladdning_id: str) -> Path:
    if not isinstance(uppladdning_id, str) or not _ID_RE.match(uppladdning_id):
        raise FlodenWebbFel("Ogiltigt 'uppladdning_id'.", status_kod=400)
    mapp = _projektmapp(app, pid) / uppladdning_id
    if not (mapp / "meta.json").is_file():
        raise FlodenWebbFel(
            "Uppladdningen finns inte längre (den sparas ett dygn). Välj filen igen.",
            status_kod=404,
        )
    return mapp


def _stada_gamla(app: FlodenApiApp) -> None:
    rot = app._cachemapp_sokvag / "import3d"
    if not rot.is_dir():
        return
    grans = time.time() - UPPLADDNING_MAX_ALDER_S
    for projekt in rot.iterdir():
        if not projekt.is_dir():
            continue
        for upp in projekt.iterdir():
            try:
                if upp.is_dir() and upp.stat().st_mtime < grans:
                    shutil.rmtree(upp, ignore_errors=True)
            except OSError:
                continue


def _validera_projekt(app: FlodenApiApp, projekt_id: str) -> str:
    from webb.buller_hjalp import _validera_projekt_finns  # noqa: PLC0415

    return _validera_projekt_finns(app.kartverktyg, app.projekt, projekt_id)


def _sanera_filnamn(filnamn: str) -> str:
    bas = Path(filnamn.replace("\\", "/")).name.strip()
    if not bas or bas in (".", ".."):
        raise FlodenWebbFel("Ogiltigt eller tomt filnamn.", status_kod=400)
    return bas


def _tolka_json(kropp: bytes) -> dict[str, Any]:
    try:
        data = json.loads(kropp.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FlodenWebbFel(f"Ogiltig JSON i förfrågan: {exc}", status_kod=400) from exc
    if not isinstance(data, dict):
        raise FlodenWebbFel("Förfrågningskroppen måste vara ett JSON-objekt.", status_kod=400)
    return data


def _tal(
    raw: Any, namn: str, *, standard: float | None = None, minst: float | None = None
) -> float:
    if raw is None or raw == "":
        if standard is None:
            raise FlodenWebbFel(f"Fältet '{namn}' saknas.", status_kod=400)
        return standard
    try:
        varde = float(str(raw).replace(",", ".")) if isinstance(raw, str) else float(raw)
    except (TypeError, ValueError) as exc:
        raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett tal.", status_kod=400) from exc
    if varde != varde or varde in (float("inf"), float("-inf")):
        raise FlodenWebbFel(f"Fältet '{namn}' måste vara ett ändligt tal.", status_kod=400)
    if minst is not None and varde < minst:
        raise FlodenWebbFel(f"Fältet '{namn}' måste vara minst {minst}.", status_kod=400)
    return varde


def _monster_exakt(lager: str) -> str:
    """Glob-mönster som bara träffar lagrets namn (fnmatch-tecken skyddas)."""
    return re.sub(r"([*?\[])", r"[\1]", lager)


def lagerregler_fran_val(roller: Mapping[str, str]) -> list[tuple[str, str]]:
    """Gör `{lagernamn: roll}` till regler för `lapp.modell3d`. Djupare lager (`A::B`) går först,
    så att ett barnlager med egen roll inte tar förälderns roll via nivåmatchningen."""
    par = [(str(k), str(v).strip().lower()) for k, v in roller.items()]
    par.sort(key=lambda kv: (-kv[0].count("::"), kv[0]))
    return [(_monster_exakt(k), v) for k, v in par]


# ------------------------------------------------------------------ 1. läs och lista lager


def las_3d_uppladdning(
    app: FlodenApiApp,
    projekt_id: str,
    kropp: bytes,
    query: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    """`POST /api/projekt/<id>/cad/3d/las?filnamn=...`: sparar filen och listar lagren."""
    from lapp.modell3d import foresla_lagerroller, las_3d, packa_upp_3d_zip  # noqa: PLC0415

    pid = _validera_projekt(app, projekt_id)
    filnamn = _sanera_filnamn((query.get("filnamn") or [""])[0])
    andelse = Path(filnamn).suffix.lower()
    if andelse not in TILLATNA_3D_ANDELSER:
        raise FlodenWebbFel(
            f"Filformatet '{andelse or '(saknas)'}' stöds inte för 3D-import. "
            f"Tillåtna format: {', '.join(TILLATNA_3D_ANDELSER)}.",
            status_kod=400,
        )
    if not kropp:
        raise FlodenWebbFel("Uppladdad fil är tom (0 byte).", status_kod=400)
    max_b = max_3d_import_bytes()
    if len(kropp) > max_b:
        raise FlodenWebbFel(
            f"Filen ({len(kropp)} byte) överstiger maxgränsen för 3D-import ({max_b} byte).",
            status_kod=413,
        )
    _stada_gamla(app)
    uppladdning_id = secrets.token_hex(8)
    mapp = _projektmapp(app, pid) / uppladdning_id
    mapp.mkdir(parents=True, exist_ok=True)
    try:
        original = mapp / f"original{andelse}"
        original.write_bytes(kropp)
        if andelse == ".zip":
            modellfil = packa_upp_3d_zip(original, mapp / "uppackat")
            original.unlink()
        else:
            modellfil = original
        last = las_3d(modellfil, roller=[("*", "ignorera")])
    except CadBimFel as exc:
        shutil.rmtree(mapp, ignore_errors=True)
        tips = (
            " Ladda upp .gltf-filen och dess .bin-filer tillsammans i en zip."
            if andelse == ".gltf" and "bufferten" in str(exc)
            else ""
        )
        raise FlodenWebbFel(
            f"3D-filen '{filnamn}' kan inte läsas: {exc}{tips}", status_kod=400
        ) from exc
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        shutil.rmtree(mapp, ignore_errors=True)
        raise FlodenWebbFel(
            f"3D-filen '{filnamn}' kan inte läsas ({type(exc).__name__}: {exc}).",
            status_kod=400,
        ) from exc

    forslag = foresla_lagerroller(last.lagernamn)
    meta = {
        "projekt_id": pid,
        "filnamn": filnamn,
        "modellfil": str(modellfil.relative_to(mapp)),
        "filtyp": last.filtyp,
        "storlek_byte": len(kropp),
        "skapad": time.time(),
    }
    (mapp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return {
        "format": FORMAT_LAS_3D,
        "projekt_id": pid,
        "uppladdning_id": uppladdning_id,
        "filnamn": filnamn,
        "filtyp": last.filtyp,
        "storlek_byte": len(kropp),
        "enhet": last.enhet,
        "georeferens": last.georeferens.som_dict() if last.georeferens is not None else None,
        "lager": [
            {"namn": namn, "trianglar": int(last.lager[namn]), "forslag": forslag.get(namn)}
            for namn in last.lagernamn
        ],
        "ej_mesh": dict(sorted(last.ej_mesh.items())),
        "varningar": list(last.varningar),
        "max_byte": max_b,
    }


# ------------------------------------------------------------------ 2. importera


def _kontrollpunkter(spec: Mapping[str, Any], mapp: Path) -> tuple[Any, str]:
    """Punkter (n, 2) i EPSG:3011 ur en uppladdad GeoPackage eller GeoJSON."""
    import geopandas as gpd  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    import pyogrio  # noqa: PLC0415

    filnamn = _sanera_filnamn(str(spec.get("filnamn") or ""))
    andelse = Path(filnamn).suffix.lower()
    if andelse not in (".gpkg", ".geojson", ".json"):
        raise FlodenWebbFel(
            "Kontrollpunkterna ska vara en GeoPackage (.gpkg) eller GeoJSON (.geojson).",
            status_kod=400,
        )
    b64 = spec.get("innehall_base64")
    if not isinstance(b64, str) or not b64.strip():
        raise FlodenWebbFel("Kontrollpunkternas fil saknas ('innehall_base64').", status_kod=400)
    if len(b64) > (MAX_KONTROLLPUNKTER_BYTES * 4) // 3 + 16:
        raise FlodenWebbFel("Kontrollpunkternas fil är för stor (högst 20 MB).", status_kod=413)
    try:
        data = base64.b64decode(b64.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FlodenWebbFel(f"Ogiltig base64 i kontrollpunkterna: {exc}", status_kod=400) from exc
    sokvag = mapp / f"kontrollpunkter{andelse}"
    sokvag.write_bytes(data)
    lager = str(spec.get("lager") or "").strip()
    try:
        if not lager:
            lager = str(pyogrio.list_layers(sokvag)[0][0])
        df = gpd.read_file(sokvag, layer=lager)
    except Exception as exc:  # noqa: BLE001 - GDAL kastar många slags fel
        raise FlodenWebbFel(f"Kontrollpunkterna kan inte läsas: {exc}", status_kod=400) from exc
    if df.empty:
        raise FlodenWebbFel("Kontrollpunkternas lager är tomt.", status_kod=400)
    if df.crs is None:
        raise FlodenWebbFel(
            "Kontrollpunkterna saknar koordinatsystem; spara dem i EPSG:3011.", status_kod=400
        )
    if df.crs.to_epsg() != 3011:
        df = df.to_crs(3011)
    pts = df.geometry.representative_point()
    return np.c_[pts.x.to_numpy(), pts.y.to_numpy()], f"{filnamn}:{lager}"


def importera_3d_uppladdning(
    app: FlodenApiApp,
    projekt_id: str,
    kropp: bytes,
) -> dict[str, Any]:
    """`POST /api/projekt/<id>/cad/3d/importera`: översätter den uppladdade modellen till K50."""
    import numpy as np  # noqa: PLC0415

    from lapp.modell3d import (  # noqa: PLC0415
        OBJ_UPPAXLAR,
        TAKHOJD_REGLER,
        Georeferens,
        importera_3d,
        las_3d,
        skatta_forskjutning,
        skriv_terrang_geotiff,
    )
    from webb.cad_buller_api import _k50_till_geojson_features  # noqa: PLC0415

    pid = _validera_projekt(app, projekt_id)
    data = _tolka_json(kropp)
    mapp = _uppladdningsmapp(app, pid, str(data.get("uppladdning_id") or ""))
    meta = json.loads((mapp / "meta.json").read_text(encoding="utf-8"))
    modellfil = mapp / str(meta["modellfil"])

    roller_ra = data.get("roller")
    if not isinstance(roller_ra, Mapping) or not roller_ra:
        raise FlodenWebbFel(
            "Fältet 'roller' saknas: ange en roll per lager (byggnad, terrang, trad, ignorera).",
            status_kod=400,
        )
    regler = lagerregler_fran_val({str(k): str(v) for k, v in roller_ra.items()})
    if all(r == "ignorera" for _, r in regler):
        raise FlodenWebbFel(
            "Alla lager är satta till 'ignorera'; välj minst ett lager med byggnader, terräng "
            "eller träd.",
            status_kod=400,
        )
    takhojd = str(data.get("takhojd") or "max")
    if takhojd not in TAKHOJD_REGLER:
        raise FlodenWebbFel(f"'takhojd' måste vara en av {TAKHOJD_REGLER}.", status_kod=400)
    upp = str(data.get("upp") or "z").lower()
    if upp not in OBJ_UPPAXLAR:
        raise FlodenWebbFel(f"'upp' måste vara en av {OBJ_UPPAXLAR}.", status_kod=400)
    upplosning = _tal(data.get("upplosning_m"), "upplosning_m", standard=0.5, minst=0.1)
    min_area = _tal(data.get("min_area_m2"), "min_area_m2", standard=2.0, minst=0.0)

    geo_ra = data.get("georeferens") or {}
    if not isinstance(geo_ra, Mapping):
        raise FlodenWebbFel("Fältet 'georeferens' måste vara ett objekt.", status_kod=400)
    lage = str(geo_ra.get("lage") or "fil")
    if lage not in ("fil", "angiven", "kontrollpunkter"):
        raise FlodenWebbFel(
            "georeferens.lage måste vara 'fil', 'angiven' eller 'kontrollpunkter'.", status_kod=400
        )

    with app.fragor.tung_plats("3D-importen"):
        try:
            last = las_3d(modellfil, roller=regler, obj_upp=upp)
            skattning = None
            geo: Georeferens | None
            if lage == "angiven":
                geo = Georeferens(
                    _tal(geo_ra.get("ursprung_e_m"), "ursprung_e_m"),
                    _tal(geo_ra.get("ursprung_n_m"), "ursprung_n_m"),
                    _tal(geo_ra.get("ursprung_z_m"), "ursprung_z_m", standard=0.0),
                )
            elif lage == "kontrollpunkter":
                kp = geo_ra.get("kontrollpunkter")
                if not isinstance(kp, Mapping):
                    raise FlodenWebbFel(
                        "Ange en fil med kontrollpunkter (GeoPackage eller GeoJSON).",
                        status_kod=400,
                    )
                z0 = _tal(geo_ra.get("ursprung_z_m"), "ursprung_z_m (höjden skattas inte)")
                lokal = importera_3d(
                    last, lagerroller=regler, georeferens=Georeferens(0.0, 0.0, 0.0)
                )
                if not lokal.modell.trad:
                    raise FlodenWebbFel(
                        "Modellen har inga träd att para med kontrollpunkterna: ge ett lager "
                        "rollen 'trad', eller ange origo.",
                        status_kod=400,
                    )
                modell_xy = np.array([[t.position.x, t.position.y] for t in lokal.modell.trad])
                karta_xy, kalla = _kontrollpunkter(kp, mapp)
                skattning = skatta_forskjutning(modell_xy, karta_xy)
                geo = Georeferens(skattning.dx_m, skattning.dy_m, z0, kalla=f"skattad ur {kalla}")
            else:
                geo = None
            res = importera_3d(
                last,
                lagerroller=regler,
                georeferens=geo,
                takhojd=takhojd,
                terrang_upplosning_m=upplosning,
                min_byggnadsarea_m2=min_area,
            )
        except CadBimFel as exc:
            raise FlodenWebbFel(f"3D-importen misslyckades: {exc}", status_kod=400) from exc

        for namn in RESULTATFILER:
            (mapp / namn).unlink(missing_ok=True)
        nedladdningar: dict[str, str] = {}
        bas = f"/api/projekt/{pid}/cad/3d/{mapp.name}"
        if res.modell.byggnader or res.modell.trad:
            exportera_k50_till_gpkg(res.modell, mapp / "modell.gpkg")
            nedladdningar["gpkg"] = f"{bas}/modell.gpkg"
        if res.terrang is not None:
            skriv_terrang_geotiff(res.terrang, mapp / "terrang.tif")
            nedladdningar["terrang"] = f"{bas}/terrang.tif"

    rapport = res.rapport()
    if skattning is not None:
        rapport["forskjutningsskattning"] = skattning.som_dict()
    rapport["nedladdningar"] = nedladdningar
    modell = res.modell
    features = _k50_till_geojson_features(modell)
    (mapp / "meta.json").touch()
    return {
        "format": FORMAT_CAD_IMPORT_WEBB,
        "projekt_id": pid,
        "filnamn": meta["filnamn"],
        "filtyp": res.filtyp,
        "koordinatsystem": CRS_EPSG_3011,
        "hojdsystem": HOJDSYSTEM,
        "kalla_crs": modell.kalla_crs or CRS_EPSG_3011,
        "antal_objekt": int(modell.antal_objekt),
        "antal_per_typ": {
            "byggnader": len(modell.byggnader),
            "markytor": len(modell.markytor),
            "brytlinjer": len(modell.brytlinjer),
            "trad": len(modell.trad),
        },
        "geojson": {
            "type": "FeatureCollection",
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3011"}},
            "features": features,
        },
        "features": features,
        "ritlager": modell.till_k50_ritlager_dict(kalla=f"fil:{res.filtyp}"),
        "varningar": list(res.varningar),
        "ohamtade_entiteter": dict(res.ej_mesh),
        "metadata": {"uppladdning_id": mapp.name},
        "import3d": rapport,
    }


# ------------------------------------------------------------------ 3. hämta resultat


def hamta_3d_resultat(
    app: FlodenApiApp, projekt_id: str, uppladdning_id: str, filnamn: str
) -> tuple[bytes, str, str]:
    """`GET /api/projekt/<id>/cad/3d/<uppladdning_id>/<fil>`: (data, content_type, filnamn)."""
    pid = _validera_projekt(app, projekt_id)
    if filnamn not in RESULTATFILER:
        raise FlodenWebbFel(f"Okänd resultatfil '{filnamn}'.", status_kod=404)
    mapp = _uppladdningsmapp(app, pid, uppladdning_id)
    fil = mapp / filnamn
    if not fil.is_file():
        raise FlodenWebbFel(
            f"'{filnamn}' finns inte för den här importen (kör importen först).", status_kod=404
        )
    meta = json.loads((mapp / "meta.json").read_text(encoding="utf-8"))
    stam = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(str(meta.get("filnamn", "modell"))).stem)
    ut_namn = f"{stam or 'modell'}-{filnamn}"
    return fil.read_bytes(), RESULTATFILER[filnamn], ut_namn


# ------------------------------------------------------------------ 4. terrängen till förslaget

FORMAT_TERRANG_FORSLAG: Final[str] = "floden-import3d-terrang/v1"
STANDARD_SKARV_M: Final[float] = 10.0


def _kantskillnad(
    app: FlodenApiApp, pid: str, terrang: Mapping[str, Any], ring: Sequence[tuple[float, float]]
) -> dict[str, Any]:
    """Terrängen minus projektets befintliga mark (`terrang.tif`) i punkter strax innanför
    terrängytans kant: där skarven ligger. Ger median, kvantiler och antal punkter."""
    import numpy as np  # noqa: PLC0415
    from shapely.geometry import Polygon  # noqa: PLC0415

    from lapp.hojdraster import sampla  # noqa: PLC0415

    try:
        delar = app.kartverktyg._terrang_cache(pid)
    except FlodenWebbFel:
        delar = []
    if not delar:
        return {"punkter": 0}
    cell = float(terrang["transform"][0])
    inre = Polygon(ring).buffer(-cell)
    if inre.is_empty:
        return {"punkter": 0}
    kant = (
        inre.exterior
        if inre.geom_type == "Polygon"
        else max(inre.geoms, key=lambda g: g.area).exterior
    )
    langd = kant.length
    antal = int(min(20_000, max(4, langd / cell)))
    pts = [kant.interpolate(i * langd / antal) for i in range(antal)]
    xs = np.array([p.x for p in pts])
    ys = np.array([p.y for p in pts])
    zt = sampla(terrang, xs, ys)
    zb = np.full(xs.shape, np.nan)
    for arr, g in delar:
        kol = np.floor((xs - g.x_min) / g.pixelstorlek_x).astype(int)
        rad = np.floor((g.y_max - ys) / g.pixelstorlek_y).astype(int)
        inom = (kol >= 0) & (kol < arr.shape[1]) & (rad >= 0) & (rad < arr.shape[0]) & np.isnan(zb)
        zb[inom] = arr[rad[inom], kol[inom]]
    d = zt - zb
    d = d[np.isfinite(d)]
    ut: dict[str, Any] = {"punkter": int(d.size), "kantpunkter": antal}
    if d.size:
        ut.update(
            {
                "median_m": float(np.median(d)),
                "p05_m": float(np.quantile(d, 0.05)),
                "p95_m": float(np.quantile(d, 0.95)),
                "max_abs_m": float(np.max(np.abs(d))),
            }
        )
    return ut


def projektets_cellstorlek(app: FlodenApiApp, pid: str) -> float | None:
    try:
        delar = app.kartverktyg._terrang_cache(pid)
    except FlodenWebbFel:
        return None
    return float(delar[0][1].pixelstorlek_x) if delar else None


def terrang_till_forslag(
    app: FlodenApiApp, projekt_id: str, uppladdning_id: str, kropp: bytes
) -> dict[str, Any]:
    """`POST /api/projekt/<id>/cad/3d/<uppladdning_id>/terrang`: gör den importerade terrängen
    till en markyta för förslaget (K9 `markhojd` med `terrang`, `lapp.hojdraster`).

    Kroppen (valfri): `cellstorlek_m` (förval projektets), `skarv_m` (förval 10) och
    `z_justering_m` (läggs till terrängen, t.ex. minus kantens medianskillnad). Svaret har ytan
    som GeoJSON-feature med egenskaperna, och höjdskillnaden mot befintlig mark längs kanten före
    och efter justeringen."""
    import numpy as np  # noqa: PLC0415
    import rasterio  # noqa: PLC0415

    from lapp.hojdraster import forbered_terrang  # noqa: PLC0415
    from lapp.kontrakt import LappFel  # noqa: PLC0415

    pid = _validera_projekt(app, projekt_id)
    mapp = _uppladdningsmapp(app, pid, uppladdning_id)
    tif = mapp / "terrang.tif"
    if not tif.is_file():
        raise FlodenWebbFel(
            "Importen har ingen terräng: ge ett lager rollen Terräng och importera igen.",
            status_kod=404,
        )
    data = _tolka_json(kropp) if kropp.strip() else {}
    proj_cell = projektets_cellstorlek(app, pid)
    cell = _tal(data.get("cellstorlek_m"), "cellstorlek_m", standard=proj_cell or 1.0, minst=0.1)
    skarv = _tal(data.get("skarv_m"), "skarv_m", standard=STANDARD_SKARV_M, minst=0.0)
    if skarv > 200.0:
        raise FlodenWebbFel("skarv_m får vara högst 200 m.", status_kod=400)
    justering = _tal(data.get("z_justering_m"), "z_justering_m", standard=0.0)
    if abs(justering) > 100.0:
        raise FlodenWebbFel("z_justering_m får vara högst ±100 m.", status_kod=400)

    with rasterio.open(tif) as ds:
        z = ds.read(1).astype(np.float64)
        t = ds.transform
        transform = (t.a, t.b, t.c, t.d, t.e, t.f)
    with app.fragor.tung_plats("3D-terrängen"):
        try:
            fore = forbered_terrang(z, transform, cellstorlek_m=cell)
            kant_fore = _kantskillnad(app, pid, fore.terrang, fore.polygon)
            klar = (
                forbered_terrang(z + justering, transform, cellstorlek_m=cell)
                if justering
                else fore
            )
        except LappFel as exc:
            raise FlodenWebbFel(
                f"Terrängen kan inte läggas i förslaget: {exc}", status_kod=400
            ) from exc
        kant_efter = _kantskillnad(app, pid, klar.terrang, klar.polygon) if justering else kant_fore

    egenskaper = {"terrang": {**klar.terrang, "skarv_m": skarv}}
    meta = json.loads((mapp / "meta.json").read_text(encoding="utf-8"))
    ring = [[x, y] for x, y in klar.polygon]
    return {
        "format": FORMAT_TERRANG_FORSLAG,
        "projekt_id": pid,
        "filnamn": meta.get("filnamn"),
        "feature": {
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [ring]},
            "properties": {"roll": "mark", "lager_namn": "Terräng (3D-import)", **egenskaper},
        },
        "cellstorlek_m": cell,
        "projektets_cellstorlek_m": proj_cell,
        "skarv_m": skarv,
        "z_justering_m": justering,
        "terrang": klar.som_dict(),
        "kant_fore_justering": kant_fore,
        "kant": kant_efter,
    }


__all__ = [
    "FLODEN_MAX_3D_IMPORT_MB_ENV",
    "FORMAT_LAS_3D",
    "FORMAT_TERRANG_FORSLAG",
    "STANDARD_MAX_3D_IMPORT_MB",
    "TILLATNA_3D_ANDELSER",
    "ar_3d_uppladdning",
    "hamta_3d_resultat",
    "importera_3d_uppladdning",
    "lagerregler_fran_val",
    "las_3d_uppladdning",
    "max_3d_import_bytes",
    "terrang_till_forslag",
]
