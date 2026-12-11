# ruff: noqa: E501
"""Projekt i en geografi: `floden projekt skapa --geografi goteborg-test@v1 --avgransning ...`.

Ett projekt är en mapp `data/lokal/projekt/<id>/` med
- `projekt.json` (kontrakt `floden-projekt/v1`): geografin som `id@version` och manifestets sha256 (projektet
  låser versionen), avgränsningen (EPSG:3011: `avgransning_3011` är rektangeln som rutnätet och bufferten
  utgår från, och `avgransning_polygon_3011` (valfritt, additivt) är den riktiga polygonen som avgör vad som
  räknas till projektet i resultat, nyckeltal och rapporter), varningar och skapare,
- `scenarier.json`: scenarier med `status` (`forslag` eller `planerat`; planerat läge förbereds i datamodellen,
  men räknas inte som bas än), K9-filer per bas i `k9/`,
- `fragor/*.toml`: K20-frågor (skyfall, dagsljus och – när geografin har NMD-lager – ekologi) för nuläget och
  varje scenario.

Samtliga analyser räknar direkt på geografins flerruts-K1-rutnät (innehållsadresserat lager som delas mellan
projekt och versioner, dimensionerat efter geografins förberäknade tillrinningsområde `forberakningar.tillrinning`
och dagsljusets påverkansradie). Dagsljus använder `fokus` på projektets avgränsning och skyfall använder `fokus`
på projektets skyfallsområde (`vatten_ruta_3011` / avgränsning med tillrinningsmarginal, klippt till geografin)
så att bara berörda K1-rutor laddas i minnet. Ekologi använder geografins NMD-lager och kontextbuffert.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from shapely.geometry import Polygon, box

from gemensamt import avgransning as avgr_mod
from gemensamt.hash import sha256_fil
from geografi.modell import (
    MANIFEST_NAMN,
    STATUS_UTKAST,
    GeografiFel,
    lager_mapp,
    las_manifest,
    manifest_status,
    tolka_ref,
    versionsmapp,
)
from kommuner.konfig import _REPO_ROT, KommunKonfig, LuftKonfig
from kommuner.skapa import (
    SkapaFel,
    _oppna_register,
    _toml_str,
    _valj_organisation,
    regn_for_kommun,
    skriv_oppenhet_toml,
)

KONTRAKT_PROJEKT = "floden-projekt/v1"
SCENARIO_STATUS = ("forslag", "planerat")
GRUNDFRAGOR: tuple[str, ...] = ("skyfall", "dagsljus", "ekologi", "luft")
Skriv = Callable[[str], None]
Rektangel = tuple[float, float, float, float]


def grundfraga_ref(projekt_id: str, namn: str) -> str:
    """Projektbunden, deduplicerad frågereferens för en grundfråga (F21), t.ex. `haga-skyfall`."""
    p = re.sub(r"[^a-z0-9_\-]+", "-", projekt_id.lower()).strip("-") or "projekt"
    n = re.sub(r"[^a-z0-9_\-]+", "-", namn.lower()).strip("-") or "fraga"
    if n.startswith(f"{p}-"):
        return n
    return f"{p}-{n}"


def hitta_grundfraga_fil(mapp: Path, namn: str, *, projekt_id: str | None = None) -> Path | None:
    """Hittar en grundfrågefil i `<mapp>/fragor/`: föredrar `<projekt_id>-<namn>.toml`,
    faller tillbaka på `<namn>.toml` för full bakåtkompatibilitet med befintliga projekt."""
    fdir = mapp / "fragor"
    if not fdir.is_dir():
        return None
    pid = projekt_id
    if pid is None and (mapp / "projekt.json").is_file():
        try:
            d = json.loads((mapp / "projekt.json").read_text(encoding="utf-8"))
            if isinstance(d, Mapping) and isinstance(d.get("projekt_id"), str):
                pid = str(d["projekt_id"])
        except (OSError, ValueError):
            pid = None
    kandidater: list[Path] = []
    if pid:
        kandidater.append(fdir / f"{grundfraga_ref(pid, namn)}.toml")
    kandidater.append(fdir / f"{namn}.toml")
    for fil in kandidater:
        if fil.is_file():
            return fil
    return None


def lista_projekt_grundfragor(projektrot: Path) -> list[dict[str, Any]]:
    """Deduplicerad katalogvy över grundfrågor för alla projekt under `projektrot` (F21).

    Varje projekt får unika projektbundna referenser (`<projekt_slug>-skyfall` osv.) i stället
    för anonyma `skyfall-2..skyfall-9`-dubbletter.
    """
    if not projektrot.is_dir():
        return []
    ut: list[dict[str, Any]] = []
    for pfil in sorted(projektrot.glob("*/projekt.json")):
        try:
            projekt = las_projekt(pfil.parent)
        except SkapaFel:
            continue
        pid = str(projekt["projekt_id"])
        geografi = str(projekt.get("geografi", ""))
        for namn in GRUNDFRAGOR:
            fil = hitta_grundfraga_fil(pfil.parent, namn, projekt_id=pid)
            if fil is None:
                continue
            ref = grundfraga_ref(pid, namn)
            ut.append(
                {
                    "ref": ref,
                    "fraga_id": ref,
                    "namn": namn,
                    "projekt_id": pid,
                    "register_id": projekt.get("register_id"),
                    "geografi": geografi,
                    "fil": str(fil),
                }
            )
    return ut


def _skriv_text_atomiskt(fil: Path, text: str) -> None:
    """Skriver UTF-8-text atomiskt via tempfil i samma mapp + `os.replace`."""
    fil.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_namn = tempfile.mkstemp(prefix=f".{fil.name}.", suffix=".tmp", dir=str(fil.parent))
    tmp = Path(tmp_namn)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, fil)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


@dataclass
class ProjektResultat:
    projekt_id: str
    mapp: Path
    nytt: bool
    varningar: list[str] = field(default_factory=list)
    registrerat: bool = False


def slug(namn: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", namn.lower().translate(str.maketrans("åäö", "aao"))).strip("-")
    if not s:
        raise SkapaFel("Projektnamnet ger inget giltigt id (använd bokstäver eller siffror).")
    return s[:60]


def tolka_avgransning(text: str, epsg: int = 3011) -> Rektangel:
    """`xmin,ymin,xmax,ymax` eller en GeoJSON-/WKT-polygon som text; returnerar den omslutande rektangeln i EPSG:3011.
    Polygonen själv ger `tolka_avgransning_form`. En polygon som korsar sig själv eller har hål ger `SkapaFel`."""
    from gemensamt.koordinater import transformera

    t = text.strip()
    pts: list[tuple[float, float]]
    if t.startswith("{") or t.upper().startswith("POLYGON"):
        try:
            poly = avgr_mod.tolka_polygon(t, epsg)
        except avgr_mod.AvgransningFel as exc:
            raise SkapaFel(f"--avgransning: {exc}") from exc
        assert poly is not None
        r = avgr_mod.omslutande(poly)
        if not (r[2] > r[0] and r[3] > r[1]):
            raise SkapaFel("--avgransning: området har ingen yta.")
        return r
    delar = [p for p in re.split(r"[,\s;]+", t) if p]
    if len(delar) != 4:
        raise SkapaFel(
            "--avgransning: ange 'xmin,ymin,xmax,ymax' (meter, EPSG:3011), eller en GeoJSON- eller WKT-polygon."
        )
    try:
        x0, y0, x1, y1 = (float(p) for p in delar)
    except ValueError as exc:
        raise SkapaFel("--avgransning: koordinaterna ska vara tal.") from exc
    pts = [(x0, y0), (x1, y1)]
    if epsg != 3011:
        pts = [transformera(x, y, epsg, 3011) for x, y in pts]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    r = (min(xs), min(ys), max(xs), max(ys))
    if not (r[2] > r[0] and r[3] > r[1]):
        raise SkapaFel("--avgransning: området har ingen yta.")
    return r


def tolka_avgransning_objekt_form(avgransning: Any, epsg: int = 3011) -> tuple[Rektangel, Polygon | None]:
    """Avgränsningen som ett API-anrop ger den: en GeoJSON-polygon (objekt, `Feature` eller geometri), en
    lista `[xmin, ymin, xmax, ymax]` eller samma text som `--avgransning`. Returnerar rektangeln (beräkningsrutnätet
    och bufferten) och polygonen (vad som räknas till projektet), båda i EPSG:3011. Polygonen är `None` när indata är
    en rektangel eller en polygon som är sin egen rektangel; då gäller rektangeln och allt beter sig som förut.
    Ogiltiga tal (NaN, oändligt), en yta utan utsträckning, hål och självkorsning ger `SkapaFel` med svensk text."""
    import math

    if isinstance(avgransning, str):
        text = avgransning
    elif isinstance(avgransning, Mapping):
        text = json.dumps(avgransning)
    elif isinstance(avgransning, Sequence) and len(avgransning) == 4:
        try:
            text = ",".join(repr(float(v)) for v in avgransning)
        except (TypeError, ValueError) as exc:
            raise SkapaFel("avgransning: koordinaterna ska vara tal.") from exc
    else:
        raise SkapaFel(
            "avgransning: ange en GeoJSON-polygon eller en lista [xmin, ymin, xmax, ymax] (meter, EPSG:3011)."
        )
    try:
        poly = avgr_mod.tolka_polygon(text, epsg)
        r = tolka_avgransning(text, epsg) if poly is None else avgr_mod.omslutande(poly)
    except avgr_mod.AvgransningFel as exc:
        raise SkapaFel(f"avgransning: {exc}") from exc
    except (OverflowError, ValueError) as exc:
        raise SkapaFel("avgransning: koordinaterna ska vara ändliga tal.") from exc
    if not all(math.isfinite(v) for v in r):
        raise SkapaFel("avgransning: koordinaterna ska vara ändliga tal.")
    if poly is not None and avgr_mod.ar_rektangel(poly):
        poly = None
    return r, poly


def tolka_avgransning_objekt(avgransning: Any, epsg: int = 3011) -> Rektangel:
    """Som `tolka_avgransning_objekt_form` men bara den omslutande rektangeln (äldre anrop)."""
    return tolka_avgransning_objekt_form(avgransning, epsg)[0]


def projekt_polygon(projekt: Mapping[str, Any]) -> Polygon | None:
    """Projektets avgränsningspolygon ur `projekt.json`, eller `None` (då gäller `avgransning_3011`)."""
    return avgr_mod.fran_projekt(projekt)


def _skriv_json(fil: Path, d: Mapping[str, Any]) -> None:
    fil.parent.mkdir(parents=True, exist_ok=True)
    fil.write_text(json.dumps(d, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def las_projekt(mapp: Path) -> dict[str, Any]:
    fil = mapp / "projekt.json"
    if not fil.is_file():
        raise SkapaFel(f"{mapp} är inget Floden-projekt (projekt.json saknas).")
    d = json.loads(fil.read_text(encoding="utf-8"))
    if d.get("kontrakt") != KONTRAKT_PROJEKT:
        raise SkapaFel(f"{fil}: fel kontrakt.")
    return dict(d)


def _rutor(k1: Path) -> list[tuple[str, Rektangel]]:
    from testsvit.k1_io import las_geotiff

    ut: list[tuple[str, Rektangel]] = []
    for mark in sorted(k1.glob("mm_*/mark.tif")):
        _, g = las_geotiff(mark)
        px = g.pixelstorlek_x
        ut.append((mark.parent.name, (g.x_min, g.y_max - g.hojd * px, g.x_min + g.bredd * px, g.y_max)))
    return ut


def _fokus(rutor: Sequence[tuple[str, Rektangel]], avgr: Rektangel, polygon: Polygon | None = None) -> list[float]:
    """Fokus som tar de rutor vars mittpunkt ligger inom rutorna som skär avgränsningen (polygonen om projektet har
    en, annars rektangeln)."""
    form = polygon if polygon is not None else box(*avgr)
    valda = [r for _, r in rutor if box(*r).intersects(form)]
    if not valda:
        raise SkapaFel("Avgränsningen ligger inte i någon K1-ruta i geografin.")
    mx = [(r[0] + r[2]) / 2 for r in valda]
    my = [(r[1] + r[3]) / 2 for r in valda]
    return [min(mx) - 1.0, min(my) - 1.0, max(mx) + 1.0, max(my) + 1.0]


def _giltig_rektangel(v: Any) -> Rektangel | None:
    if not isinstance(v, list | tuple) or len(v) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(c) for c in v)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(c) for c in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _vatten_ruta(avgransning: Rektangel, gransen: Rektangel, marginal_m: float) -> Rektangel:
    """Skyfallsområde (EPSG:3011): projektets avgränsning med tillrinningsmarginal, klippt till geografin."""
    m = max(0.0, float(marginal_m))
    x0 = max(float(gransen[0]), avgransning[0] - m)
    y0 = max(float(gransen[1]), avgransning[1] - m)
    x1 = min(float(gransen[2]), avgransning[2] + m)
    y1 = min(float(gransen[3]), avgransning[3] + m)
    if x1 <= x0 or y1 <= y0:
        return avgransning
    return (x0, y0, x1, y1)


def _spar_p_aktiv(
    kommun: KommunKonfig,
    konfig: Mapping[str, Any] | None = None,
    spar_p: bool | None = None,
) -> bool:
    """Sant om konfiguration eller anropsparameter aktiverar spår P (`uppstroms_forberakning`)."""
    if spar_p is not None:
        return bool(spar_p)
    if konfig is not None:
        upp_k = konfig.get("uppstroms")
        if isinstance(upp_k, Mapping) and "aktiv" in upp_k:
            return bool(upp_k["aktiv"])
        if "spar_p" in konfig:
            return bool(konfig["spar_p"])
        sky_k = konfig.get("skyfall")
        if isinstance(sky_k, Mapping) and "spar_p" in sky_k:
            return bool(sky_k["spar_p"])
    if "spar_p" in kommun.skyfall:
        return bool(kommun.skyfall["spar_p"])
    if "uppstroms" in kommun.skyfall:
        return bool(kommun.skyfall["uppstroms"])
    env = os.environ.get("FLODEN_SPAR_P", "").strip().lower()
    if env in ("1", "true", "ja", "on"):
        return True
    if env in ("0", "false", "nej", "off"):
        return False
    return False


def _skyfall_regn_m_och_tak(kommun: KommunKonfig) -> tuple[float, bool]:
    from gemensamt.regn import (
        IDF_KALLOR,
        IDF_STOCKHOLMSREGN_2024,
        RegnFel,
        hamta_regnforval,
        skapa_regn_fran_idf_kalla,
    )

    takvatten = bool(kommun.skyfall.get("takvatten", True))
    try:
        forval = hamta_regnforval(str(kommun.skyfall["regn_id"]))
    except RegnFel:
        regn_mm, _, _ = regn_for_kommun(kommun)
        return float(regn_mm) / 1000.0, takvatten
    if forval.region == "Stockholm" and IDF_STOCKHOLMSREGN_2024 in IDF_KALLOR:
        serie = skapa_regn_fran_idf_kalla(
            IDF_STOCKHOLMSREGN_2024,
            forval.aterkomsttid_ar,
            klimatfaktor=forval.klimatfaktor,
            typ=forval.typ,
            varaktighet_min=forval.varaktighet_min,
        )
        return float(serie.total_djup_mm) / 1000.0, takvatten
    regn_mm, _, _ = regn_for_kommun(kommun)
    return float(regn_mm) / 1000.0, takvatten


def _giltig_uppstroms_forberakning(
    projekt: Mapping[str, Any],
    kommun: KommunKonfig,
    manifest: Mapping[str, Any],
    *,
    geo_rot: Path | None = None,
    konfig: Mapping[str, Any] | None = None,
    spar_p: bool | None = None,
) -> tuple[Path, float] | None:
    """Returnerar `(k52_mapp, px_m)` om spår P är aktivt och geografin har giltig K52-förberäkning."""
    if not _spar_p_aktiv(kommun, konfig=konfig, spar_p=spar_p):
        return None
    forb = manifest.get("forberakningar")
    kand_str: str | None = None
    if isinstance(forb, Mapping):
        upp = forb.get("uppstroms")
        if isinstance(upp, str) and upp.strip():
            kand_str = upp.strip()
        elif isinstance(upp, Mapping):
            raw = upp.get("mapp") or upp.get("sokvag") or upp.get("stig")
            if isinstance(raw, str) and raw.strip():
                kand_str = raw.strip()

    ver_mapp: Path | None = None
    geo_ref = projekt.get("geografi") or (
        f"{manifest.get('id')}@{manifest.get('version')}"
        if manifest.get("id") and manifest.get("version")
        else None
    )
    if geo_rot is not None and isinstance(geo_ref, str) and "@" in geo_ref:
        try:
            gid, gver = tolka_ref(geo_ref)
            ver_mapp = versionsmapp(geo_rot, gid, gver)
        except GeografiFel:
            ver_mapp = None

    kandidater: list[Path] = []
    if kand_str is not None:
        p = Path(kand_str)
        if p.is_absolute():
            kandidater.append(p)
        else:
            if ver_mapp is not None:
                kandidater.append(ver_mapp / p)
            if geo_rot is not None:
                kandidater.append(geo_rot / p)
            kandidater.append(_REPO_ROT / p)
    elif ver_mapp is not None:
        kandidater.append(ver_mapp / "forberakningar" / "uppstroms")

    from sankgraf.uppstroms import Forberakning, UppstromsFel

    regn_m, takvatten = _skyfall_regn_m_och_tak(kommun)
    tak_ledning = float(kommun.skyfall.get("takvatten_andel_ledning", 0.0))
    px_manifest = float(
        (manifest.get("parametrar") or {}).get("upplosning_m")
        or kommun.lantmateriet.upplosning_m
        or 0.25
    )
    for kand in kandidater:
        if not (kand / "meta.json").is_file():
            continue
        try:
            f = Forberakning.las(kand)
            f.kontrollera(
                regn_m=regn_m,
                takvatten=takvatten,
                avtappning=False,
                cellstorlek_m=px_manifest,
                takvatten_andel_ledning=tak_ledning,
            )
            return kand.resolve(), float(f.px)
        except (OSError, ValueError, UppstromsFel):
            continue
    return None


def _projektruta_for_skyfall(
    rutor: Sequence[tuple[str, Rektangel]],
    projekt: Mapping[str, Any],
    kommun: KommunKonfig,
    manifest: Mapping[str, Any],
) -> Rektangel:
    avgr = _giltig_rektangel(projekt.get("avgransning_3011"))
    if avgr is None:
        raise SkapaFel("Projektet saknar giltig avgransning_3011.")
    gransen = _giltig_rektangel(manifest.get("gransen_3011"))
    v_ruta = _giltig_rektangel(projekt.get("vatten_ruta_3011"))
    marginal = max(0.0, float(kommun.lantmateriet.kontext_m))

    ar_hela_geografin = (
        v_ruta is not None
        and gransen is not None
        and all(abs(a - b) <= 1e-3 for a, b in zip(v_ruta, gransen, strict=True))
    )
    if v_ruta is not None and not ar_hela_geografin:
        kand = v_ruta
    elif gransen is not None:
        kand = _vatten_ruta(avgr, gransen, marginal)
    else:
        kand = (avgr[0] - marginal, avgr[1] - marginal, avgr[2] + marginal, avgr[3] + marginal)

    def _har_overlapp(bb: Rektangel) -> bool:
        x0, y0, x1, y1 = bb
        return any(r[2] > x0 and r[0] < x1 and r[3] > y0 and r[1] < y1 for _, r in rutor)

    if not _har_overlapp(kand):
        if _har_overlapp(avgr):
            kand = avgr
        else:
            raise SkapaFel("Skyfallsområdet ligger inte i någon K1-ruta i geografin.")
    return kand


def _fokus_for_skyfall(
    rutor: Sequence[tuple[str, Rektangel]],
    projekt: Mapping[str, Any],
    kommun: KommunKonfig,
    manifest: Mapping[str, Any],
    *,
    geo_rot: Path | None = None,
    konfig: Mapping[str, Any] | None = None,
    spar_p: bool | None = None,
) -> list[float]:
    """Fokusrektangel [x_min, y_min, x_max, y_max] (EPSG:3011) för `skyfall.toml`.

    Använder projektets `vatten_ruta_3011` eller `avgransning_3011` med tillrinningsmarginal
    (`kommun.lantmateriet.kontext_m`), klippt till geografin — inte hela kommungeografin.
    Om ett äldre projekt sparade `vatten_ruta_3011 == gransen_3011` beräknas den snävare
    marginalen ur `avgransning_3011` så att bara överlappande K1-rutor laddas.

    När geografin har en giltig K52-uppströmsförberäkning (`forberakningar.uppstroms`) och
    spår P är aktivt returneras projektrutan utökad med exakt en cell (`px`) på varje sida:
    `[x0 - px, y0 - px, x1 + px, y1 + px]`.
    """
    kand = _projektruta_for_skyfall(rutor, projekt, kommun, manifest)
    upp = _giltig_uppstroms_forberakning(
        projekt, kommun, manifest, geo_rot=geo_rot, konfig=konfig, spar_p=spar_p
    )
    if upp is not None:
        _, px = upp
        return [kand[0] - px, kand[1] - px, kand[2] + px, kand[3] + px]
    return [kand[0], kand[1], kand[2], kand[3]]


def _rel(fran: Path, till: Path) -> str:
    return Path(os.path.relpath(till.resolve(), fran.resolve())).as_posix()


S3_VY_MAPPNAMN = "_s3_vy"


def _geo_k1(geo_rot: Path, manifest: Mapping[str, Any]) -> Path:
    return lager_mapp(geo_rot, str(manifest["lager"]["k1_rutnat"]["sha256"]))


def _geo_radata(geo_rot: Path, manifest: Mapping[str, Any]) -> Path:
    return lager_mapp(geo_rot, str(manifest["lager"]["radata"]["sha256"]))


def _s3_projekt_bbox(avgransning: Rektangel, vatten_ruta: Rektangel | None = None) -> Rektangel:
    if vatten_ruta is None:
        return avgransning
    return (
        min(avgransning[0], vatten_ruta[0]),
        min(avgransning[1], vatten_ruta[1]),
        max(avgransning[2], vatten_ruta[2]),
        max(avgransning[3], vatten_ruta[3]),
    )


def _las_lokal_konfig_fallback(rot: Path | None = None) -> dict[str, Any]:
    """Läser `config.toml` + `config.local.toml` om `konfig` inte skickats in explicit."""
    from gemensamt.konfig import KonfigFel, las_konfig

    kandidater: list[Path] = []
    if rot is not None:
        kandidater.append(rot)
    kandidater.extend([Path.cwd(), _REPO_ROT])
    for bas in kandidater:
        k_fil = bas / "config.toml"
        l_fil = bas / "config.local.toml"
        if l_fil.is_file() or k_fil.is_file():
            try:
                return las_konfig(k_fil, l_fil)
            except KonfigFel:
                return {}
    return {}


def ar_geografi_grind_underkand(geo_rot: Path, manifest: Mapping[str, Any]) -> bool:
    """Avgör om en geografi är helt blockerad av kvalitetsgrinden.

    För lokala geografier gäller manifestets globala `kvalitetsgrind.godkand` rakt av.
    För S3-stadsgeografier (P0-8) tillåts staden om `kvalitetsgrind.godkand` är `True`
    ELLER om underkännandet enbart gäller per-ruta `underkanda_rutor`/`katastrofala_rutor`
    medan minst en ruta i `rutindex.json` uppfyller `nan_andel_karna < 0.50`; projektets
    egna kärnrutor granskas då per ruta i `kontrollera_s3_karnrutor_kvalitet`.
    """
    from geografi.kvalitetsgrind import MAX_TILLATEN_KARNA_NAN_ANDEL
    from geografi.rutindex import ar_s3_geografi, las_rutindex_for_manifest

    grind = manifest.get("kvalitetsgrind")
    flaggor = manifest.get("flaggor")
    globalt_underkand = (isinstance(grind, Mapping) and grind.get("godkand") is False) or (
        isinstance(flaggor, Mapping) and flaggor.get("kvalitetsgrind_godkand") is False
    )
    if not globalt_underkand:
        return False
    if not ar_s3_geografi(manifest):
        return True
    if not isinstance(grind, Mapping) or (
        "underkanda_rutor" not in grind and "katastrofala_rutor" not in grind
    ):
        return True
    try:
        _, idx = las_rutindex_for_manifest(geo_rot, manifest, verifiera_sha256=False)
    except GeografiFel:
        return True
    return not any(p.nan_andel_karna < MAX_TILLATEN_KARNA_NAN_ANDEL for p in idx.rutor.values())


def kontrollera_s3_karnrutor_kvalitet(
    geo_rot: Path,
    manifest: Mapping[str, Any],
    avgransning_3011: Rektangel,
    *,
    ref: str | None = None,
) -> None:
    """Kontrollerar (P0-8) att varje kärnruta som skär projektets `avgransning_3011` har `< 50 %` NaN."""
    from geografi.kvalitetsgrind import MAX_TILLATEN_KARNA_NAN_ANDEL
    from geografi.rutindex import ar_s3_geografi, las_rutindex_for_manifest, rutor_for_avgransning

    if not ar_s3_geografi(manifest):
        return
    try:
        _, idx = las_rutindex_for_manifest(geo_rot, manifest, verifiera_sha256=False)
    except GeografiFel as exc:
        raise SkapaFel(f"Kunde inte läsa rutindex.json för S3-geografin: {exc}") from exc
    karnrutor = rutor_for_avgransning(idx, avgransning_3011, buffert_m=0.0)
    if not karnrutor:
        raise SkapaFel("Inga rutor i S3-geografins rutindex överlappar projektets avgränsning.")
    underkanda = [
        f"{p.rut_id} ({100.0 * p.nan_andel_karna:.1f} % NaN)"
        for p in karnrutor
        if p.nan_andel_karna >= MAX_TILLATEN_KARNA_NAN_ANDEL
    ]
    if underkanda:
        geo_namn = ref or f"{manifest.get('id', '?')}@{manifest.get('version', '?')}"
        raise SkapaFel(
            f"Projektets avgränsning i {geo_namn} träffar kärnruta med >= {100.0 * MAX_TILLATEN_KARNA_NAN_ANDEL:.0f} % "
            f"saknad höjddata (NaN): {', '.join(underkanda)}. Flytta avgränsningen till godkända rutor."
        )


def _sakerstall_projekt_k1(
    mapp: Path,
    geo_rot: Path,
    manifest: Mapping[str, Any],
    *,
    avgransning: Rektangel,
    vatten_ruta: Rektangel | None = None,
    konfig: Mapping[str, Any] | None = None,
    lagring: Any | None = None,
    cache_rot: Path | None = None,
) -> Path:
    """Returnerar lokal K1-rot för ett projekt: direkt `_lager/<sha>` för lokal geografi,
    eller on-demand materialiserad S3-rutvy (`<projekt>/_s3_vy/k1`) för S3-stadsgeografi."""
    from geografi.rutindex import ar_s3_geografi

    if not ar_s3_geografi(manifest):
        return _geo_k1(geo_rot, manifest)
    from geografi.s3_rutkalla import dagsljus_k1_grannradie_m, sakerstall_rutor_lokalt

    eff_konfig = konfig if konfig is not None else (_las_lokal_konfig_fallback() if lagring is None else {})
    mal_bbox = _s3_projekt_bbox(avgransning, vatten_ruta)
    vy = sakerstall_rutor_lokalt(
        geo_rot,
        manifest,
        mal_bbox,
        buffert_m=0.0,
        k1_grannradie_m=dagsljus_k1_grannradie_m(manifest),
        lager=("k1", "sankgraf_k2", "horisont"),
        lagring=lagring,
        cache_rot=cache_rot,
        vy_rot=mapp / S3_VY_MAPPNAMN,
        konfig=eff_konfig,
        registrera_forberaknade=True,
    )
    return vy.k1_rot


def skapa_projekt(
    kommun: KommunKonfig,
    *,
    ref: str,
    avgransning: Rektangel,
    namn: str,
    konto_id: str | None,
    geo_rot: Path,
    projektrot: Path,
    konfig: Mapping[str, Any],
    konfig_fil: Path,
    organisation_id: str | None = None,
    skriv: Skriv = print,
    register: Any = None,
    polygon: Polygon | None = None,
    lagring: Any = None,
    cache_rot: Path | None = None,
) -> ProjektResultat:
    from lantmateriet.nycklar import inloggning_pa

    try:
        manifest, manifest_sha = las_manifest(geo_rot, ref)
    except GeografiFel as exc:
        raise SkapaFel(str(exc)) from exc
    geo_status = manifest_status(manifest)
    if geo_status == STATUS_UTKAST:
        raise SkapaFel(
            f"Geografin {ref} har status 'utkast' och är ännu inte publicerad. "
            "Publicera geografin med godkänd kvalitetsgrind (floden geografi publicera) "
            "innan ett projekt skapas."
        )
    if ar_geografi_grind_underkand(geo_rot, manifest):
        raise SkapaFel(
            f"Geografin {ref} har underkänd kvalitetsgrind och kan inte användas för skarpa projekt. "
            "Åtgärda kvalitetsfelen och publicera en godkänd geografiversion."
        )
    pid = slug(namn)
    mapp = projektrot / pid
    karna = tuple(manifest["karna_3011"])
    gransen = tuple(manifest["gransen_3011"])
    varningar: list[str] = []
    if polygon is not None:
        # Avgränsningen är polygonen; rektangeln är dess omslutande (beräkningsrutnätet och bufferten).
        try:
            avgr_mod.kontrollera_yta(polygon)
        except avgr_mod.AvgransningFel as exc:
            raise SkapaFel(str(exc)) from exc
        if any(abs(a - b) > 1e-6 for a, b in zip(avgr_mod.omslutande(polygon), avgransning, strict=True)):
            raise SkapaFel("Avgränsningens rektangel är inte polygonens omslutande rektangel.")
    form = polygon if polygon is not None else box(*avgransning)
    if not box(*gransen).covers(form):
        raise SkapaFel(
            f"Avgränsningen ligger utanför geografin {ref}, som saknar data där. Geografins yttre gräns "
            f"(EPSG:3011): {', '.join(f'{v:.0f}' for v in gransen)}."
        )
    kontrollera_s3_karnrutor_kvalitet(geo_rot, manifest, avgransning, ref=ref)
    if not box(*karna).covers(form):
        andel = 100.0 * form.difference(box(*karna)).area / form.area
        varningar.append(
            f"{andel:.0f} % av avgränsningen ligger utanför geografins giltiga kärna ({', '.join(f'{v:.0f}' for v in karna)}): "
            "där räknas med data, men buffertens villkor (full tillrinning och skuggor utifrån) är inte garanterade."
        )

    # Behörighet och register.
    reg = register
    org = None
    if inloggning_pa(konfig):
        if not konto_id:
            raise SkapaFel("Inloggning är på: ange --konto <konto-id>; kontot blir utredare i projektet.")
        reg = reg if reg is not None else _oppna_register(konfig, konfig_fil.parent)
        org = _valj_organisation(reg, konto_id, organisation_id)

    if (mapp / "projekt.json").is_file():
        gammal = las_projekt(mapp)
        if gammal.get("geografi") != ref or gammal.get("geografi_manifest_sha256") != manifest_sha:
            raise SkapaFel(
                f"Projektet '{pid}' finns redan och är låst till {gammal.get('geografi')}. Välj ett annat namn."
            )
        skriv(f"Projektet '{pid}' finns redan ({ref}). Registret kontrolleras.")
        registrerat = _registrera(reg, org, konto_id, mapp, namn)
        return ProjektResultat(pid, mapp, False, list(gammal.get("varningar", [])), registrerat)

    # Skyfall, dagsljus och (när NMD-lager finns) ekologi använder geografins flerruts-K1-rutnät
    # (innehållsadresserat och dimensionerat efter förberäknad tillrinning i manifestet, eller
    # strömmat on-demand ur S3 för stadsgeografier).
    vatten_ruta = _vatten_ruta(avgransning, gransen, kommun.lantmateriet.kontext_m)
    geo_k1 = _sakerstall_projekt_k1(
        mapp,
        geo_rot,
        manifest,
        avgransning=avgransning,
        vatten_ruta=vatten_ruta,
        konfig=konfig,
        lagring=lagring,
        cache_rot=cache_rot,
    )
    if not _rutor(geo_k1):
        raise SkapaFel(f"Geografin {ref} saknar K1-rutor i lagret k1_rutnat.")
    raw_buffert = manifest.get("buffert")
    buffert: Mapping[str, Any] = raw_buffert if isinstance(raw_buffert, Mapping) else {}
    raw_forb = manifest.get("forberakningar")
    forberakningar: Mapping[str, Any] = raw_forb if isinstance(raw_forb, Mapping) else {}
    if bool(buffert.get("tillrinning_nar_kanten")):
        varningar.append(
            "Geografins förberäknade tillrinningsområde når kanten av det mappade området "
            "(forberakningar.tillrinning): skyfallsresultat nära uppströmsgränsen kan sakna tillrinning."
        )
    elif not isinstance(forberakningar.get("tillrinning"), Mapping):
        varningar.append(
            "Geografin saknar förberäknad tillrinning i manifestet (forberakningar.tillrinning): "
            "kontrollera att bufferten täcker uppströms avrinningsområde."
        )
    # Byggnader ur en baskarta som inte är öppna data (kalla = lokal_fil) är alltid stängda, vad manifestet än säger.
    oppen = bool(manifest.get("oppen_for_mcp")) and not (manifest.get("kallor", {}).get("byggnader") or {}).get("stangd")
    oppen = oppen and (manifest.get("kallor", {}).get("byggnader") or {}).get("kalla") != "lokal_fil"
    skriv_oppenhet_toml(
        mapp,
        oppen=oppen,
        licens=str(_licens(mapp, geo_rot, manifest)),
        kalla=f"Projekt i geografin {ref} (härlett ur Lantmäteriet och {kommun.namn}).",
        anledning=(
            "Följer geografin: "
            + ("villkoren är kontrollerade." if oppen else "villkoren är inte kontrollerade, stängt för MCP.")
        ),
    )

    projekt = {
        "kontrakt": KONTRAKT_PROJEKT,
        "projekt_id": pid,
        "namn": namn,
        "kommun": kommun.id,
        "geografi": ref,
        "geografi_manifest_sha256": manifest_sha,
        "avgransning_3011": list(avgransning),
        **({"avgransning_polygon_3011": avgr_mod.till_geojson(polygon)} if polygon is not None else {}),
        "vatten_ruta_3011": list(vatten_ruta),
        "skapad": datetime.now(UTC).isoformat(timespec="seconds"),
        "skapad_av_konto": konto_id,
        "varningar": varningar,
    }
    _skriv_json(mapp / "projekt.json", projekt)
    _skriv_json(mapp / "scenarier.json", {"kontrakt": "floden-scenarier/v1", "scenarier": []})
    skriv_fragor(
        mapp,
        kommun,
        geo_rot,
        manifest,
        k1_mapp=geo_k1,
        konfig=konfig,
        lagring=lagring,
        cache_rot=cache_rot,
    )
    registrerat = _registrera(reg, org, konto_id, mapp, namn)
    for w in varningar:
        skriv(f"Varning: {w}")
    skriv(f"Projekt '{pid}' skapat i {ref}. Frågor: {mapp / 'fragor'}")
    return ProjektResultat(pid, mapp, True, varningar, registrerat)


def _licens(mapp: Path, geo_rot: Path, manifest: Mapping[str, Any]) -> str:
    from kommuner.skapa import _strangaste_licens

    k = manifest.get("kallor", {})
    if not isinstance(k, Mapping):
        return "CC0-1.0" if manifest.get("oppen_for_mcp") is True else "intern"
    hojd = k.get("hojd") or k.get("lantmateriet")
    bygg = k.get("byggnader")
    licenser: list[str] = []
    if isinstance(hojd, Mapping) and hojd.get("licens"):
        licenser.append(str(hojd["licens"]))
    if isinstance(bygg, Mapping) and bygg.get("licens"):
        licenser.append(str(bygg["licens"]))
    if not licenser:
        return "CC0-1.0" if manifest.get("oppen_for_mcp") is True else "intern"
    return _strangaste_licens(licenser)


def _registrera(reg: Any, org: str | None, konto_id: str | None, mapp: Path, namn: str) -> bool:
    """Registrerar projektet i kontoregistret med kontot som utredare; registrets id sparas i projekt.json
    (körningarna bär det, så att /api/korningar och MCP följer rollerna)."""
    if reg is None or org is None or konto_id is None:
        return False
    rid, _ = reg.registrera_projekt_for_konto(konto_id, org, namn)
    d = las_projekt(mapp)
    if d.get("register_id") != rid:
        d["register_id"] = rid
        _skriv_json(mapp / "projekt.json", d)
    return True


# ------------------------------------------------------------------------------------- frågor


def _skyfall_parametrar(kommun: KommunKonfig) -> tuple[str, str]:
    """Returnerar `(toml_parametrar, lasbar_regn_text)` för projektets `skyfall.toml`.

    Använder kommunens registrerade IDF-källa (t.ex. `stockholmsregn-2024` för Stockholm) när
    regnförvalet hör till en registrerad IDF-tabell, och annars total regnmängd + varaktighet ur
    `regn_for_kommun` (t.ex. Dahlström 2010 / P110 för övriga kommuner). `takvatten` följer
    kommunfilens `[skyfall]`.
    """
    from gemensamt.regn import (
        IDF_KALLOR,
        IDF_STOCKHOLMSREGN_2024,
        RegnFel,
        hamta_regnforval,
        skapa_regn_fran_idf_kalla,
    )

    takvatten = bool(kommun.skyfall.get("takvatten", True))
    tak_toml = "true" if takvatten else "false"
    try:
        forval = hamta_regnforval(str(kommun.skyfall["regn_id"]))
    except RegnFel as exc:
        raise SkapaFel(f"[skyfall] regn_id i kommunfilen: {exc}") from exc
    if forval.region == "Stockholm" and IDF_STOCKHOLMSREGN_2024 in IDF_KALLOR:
        try:
            serie = skapa_regn_fran_idf_kalla(
                IDF_STOCKHOLMSREGN_2024,
                forval.aterkomsttid_ar,
                klimatfaktor=forval.klimatfaktor,
                typ=forval.typ,
                varaktighet_min=forval.varaktighet_min,
            )
        except RegnFel as exc:
            raise SkapaFel(f"[skyfall] IDF-källa {IDF_STOCKHOLMSREGN_2024}: {exc}") from exc
        kalla = IDF_KALLOR[IDF_STOCKHOLMSREGN_2024]
        par = (
            f"idf = {_toml_str(IDF_STOCKHOLMSREGN_2024)}, "
            f"aterkomsttid_ar = {forval.aterkomsttid_ar:g}, "
            f"varaktighet_min = {forval.varaktighet_min:g}, "
            f"klimatfaktor = {forval.klimatfaktor:g}, "
            f"regntyp = {_toml_str(forval.typ)}, "
            f"takvatten = {tak_toml}"
        )
        text = (
            f"{kalla.namn}, {forval.aterkomsttid_ar:g} år, {forval.varaktighet_min:g} min, "
            f"klimatfaktor {forval.klimatfaktor:g} = {serie.total_djup_mm:.1f} mm"
        )
        return par, text
    regn_mm, regn_text, var_min = regn_for_kommun(kommun)
    par = f"regn_mm = {regn_mm:.3f}, varaktighet_min = {var_min:g}, takvatten = {tak_toml}"
    return par, regn_text


def _har_ekologi_underlag(manifest: Mapping[str, Any]) -> bool:
    """Sant när geografin har NMD-lager (`lager.nmd`) för serverns ekologianalys."""
    lager = manifest.get("lager")
    return isinstance(lager, Mapping) and isinstance(lager.get("nmd"), Mapping)


def _ekologi_natverk(kommun: KommunKonfig) -> str:
    """Förvalt serverkörbart habitatnätverk (NMD) för kommunen."""
    if kommun.ekologi is not None and kommun.ekologi.forval_server:
        return str(kommun.ekologi.forval_server[0])
    return "barrskog-nacka"


def _los_luftfil(sokvag_str: str, kommun: KommunKonfig, geo_rot: Path) -> Path:
    p = Path(sokvag_str)
    if p.is_absolute():
        return p
    kandidater: list[Path] = []
    if kommun.fil != Path("."):
        kandidater.append(kommun.fil.parent / p)
    kandidater.extend([geo_rot / p, _REPO_ROT / p])
    for kand in kandidater:
        if kand.is_file():
            return kand
    return kandidater[0]


def _luft_underlag(
    kommun: KommunKonfig, geo_rot: Path, manifest: Mapping[str, Any]
) -> tuple[LuftKonfig, Path, Path | None] | None:
    """Returnerar `(luft_konfig, vader_path, vagar_path)` när kommun eller geografi har luftunderlag."""
    luft = kommun.luft
    if luft is None:
        raw = manifest.get("luft")
        if isinstance(raw, Mapping) and isinstance(raw.get("vader_fil"), str) and raw["vader_fil"].strip():
            vagar_raw = raw.get("vagar_fil")
            bg_raw = raw.get("bakgrund_ug_m3")
            bg = (
                float(bg_raw)
                if isinstance(bg_raw, int | float) and not isinstance(bg_raw, bool)
                else None
            )
            luft = LuftKonfig(
                vader_fil=str(raw["vader_fil"]).strip(),
                vagar_fil=str(vagar_raw).strip() if isinstance(vagar_raw, str) else "",
                bakgrund_ug_m3=bg,
                bakgrund_kalla=str(raw.get("bakgrund_kalla", "")).strip(),
            )
    if luft is None:
        return None
    vader = _los_luftfil(luft.vader_fil, kommun, geo_rot)
    vagar = _los_luftfil(luft.vagar_fil, kommun, geo_rot) if luft.vagar_fil else None
    return luft, vader, vagar


def skriv_fragor(
    mapp: Path,
    kommun: KommunKonfig,
    geo_rot: Path,
    manifest: Mapping[str, Any],
    *,
    projektbunden_filnamn: bool = False,
    k1_mapp: Path | None = None,
    konfig: Mapping[str, Any] | None = None,
    lagring: Any = None,
    cache_rot: Path | None = None,
    spar_p: bool | None = None,
) -> list[Path]:
    """(Åter)skriver projektets K20-frågor: nuläget och ett scenario per post i scenarier.json.

    Med `projektbunden_filnamn=True` skrivs `<projekt_id>-skyfall.toml` osv. direkt och ev.
    äldre odifferentierade `skyfall.toml` tas bort; med `False` (förval för full
    bakåtkompatibilitet med äldre projekt och tester) behålls `skyfall.toml` medan
    `fraga_id` och `FragaTjanst` ändå deduplicerar referensen till `<projekt_id>-skyfall` (F21).
    """
    projekt = las_projekt(mapp)
    avgr: Rektangel = tuple(projekt["avgransning_3011"])
    scen_fil = mapp / "scenarier.json"
    scen = json.loads(scen_fil.read_text(encoding="utf-8"))["scenarier"] if scen_fil.is_file() else []
    fdir = mapp / "fragor"
    fdir.mkdir(parents=True, exist_ok=True)
    geo = (
        k1_mapp
        if k1_mapp is not None
        else _sakerstall_projekt_k1(
            mapp,
            geo_rot,
            manifest,
            avgransning=avgr,
            vatten_ruta=_giltig_rektangel(projekt.get("vatten_ruta_3011")),
            konfig=konfig,
            lagring=lagring,
            cache_rot=cache_rot,
        )
    )
    rutor_k1 = _rutor(geo)
    fokus = _fokus(rutor_k1, avgr, projekt_polygon(projekt))
    fokus_skyfall = _fokus_for_skyfall(
        rutor_k1, projekt, kommun, manifest, geo_rot=geo_rot, konfig=konfig, spar_p=spar_p
    )
    par_v, regn_text = _skyfall_parametrar(kommun)
    upp_skyfall = _giltig_uppstroms_forberakning(
        projekt, kommun, manifest, geo_rot=geo_rot, konfig=konfig, spar_p=spar_p
    )
    if upp_skyfall is not None:
        upp_mapp, _ = upp_skyfall
        upp_ruta = _projektruta_for_skyfall(rutor_k1, projekt, kommun, manifest)
        par_v = (
            f"{par_v}, uppstroms_forberakning = {_toml_str(str(upp_mapp))}, "
            f"uppstroms_projektruta = [{upp_ruta[0]:.1f}, {upp_ruta[1]:.1f}, {upp_ruta[2]:.1f}, {upp_ruta[3]:.1f}]"
        )
    d = kommun.dagsljus
    pid = str(projekt["projekt_id"])
    fok = "[" + ", ".join(f"{v:.1f}" for v in fokus) + "]"
    fok_skyfall = "[" + ", ".join(f"{v:.1f}" for v in fokus_skyfall) + "]"

    def _malfil(namn: str) -> Path:
        prim = fdir / (f"{grundfraga_ref(pid, namn)}.toml" if projektbunden_filnamn else f"{namn}.toml")
        alt = fdir / (f"{namn}.toml" if projektbunden_filnamn else f"{grundfraga_ref(pid, namn)}.toml")
        if alt != prim and alt.is_file():
            alt.unlink(missing_ok=True)
        return prim

    def _rensa_inaktiv(namn: str) -> None:
        for kand in (fdir / f"{namn}.toml", fdir / f"{grundfraga_ref(pid, namn)}.toml"):
            if kand.is_file():
                kand.unlink(missing_ok=True)

    def bas(sc: Path, gren: str) -> str:
        return f'bas = {_toml_str(_rel(fdir, sc))}\n'

    vatten = [
        f"# Skyfall i projektet {pid} (geografin {projekt['geografi']}): nuläget och scenarier. Regn: {regn_text}.",
        'kontrakt = "K20/v1"',
        f'fraga_id = {_toml_str(grundfraga_ref(pid, "skyfall"))}',
        f'beskrivning = {_toml_str("Blåytor (maxdjup) i " + pid + ": " + regn_text)}',
        "",
        "[scenarier.bas]",
        bas(geo, "bas").rstrip(),
    ]
    dag = [
        f"# Dagsljus i projektet {pid} (geografin {projekt['geografi']}): nuläget och scenarier.",
        'kontrakt = "K20/v1"',
        f'fraga_id = {_toml_str(grundfraga_ref(pid, "dagsljus"))}',
        f'beskrivning = {_toml_str("Soltimmar, himmelsexponering (SVF) och dagsljus på fasader i " + pid)}',
        "",
        "[scenarier.bas]",
        bas(geo, "bas").rstrip(),
    ]
    for s in scen:
        slugg = str(s["slug"])
        k9_v = str(s.get("k9_vatten") or s["k9_dagsljus"])
        vatten += ["", f"[scenarier.{slugg}]", bas(geo, slugg).rstrip(), f'k9 = [{_toml_str(_rel(fdir, mapp / k9_v))}]']
        dag += ["", f"[scenarier.{slugg}]", bas(geo, slugg).rstrip(), f'k9 = [{_toml_str(_rel(fdir, mapp / s["k9_dagsljus"]))}]']
    vatten += ["", "[[analyser]]", 'id = "skyfall"', 'losare = "vatten.statisk_fyllning"', f"fokus = {fok_skyfall}", f"parametrar = {{ {par_v} }}"]
    dagpar = (
        f'datum = {json.dumps(list(d["datum"]))}, steg_min = {int(d["steg_min"])}, azimutriktningar = {int(d["azimutriktningar"])}, '
        f'cellstorlek_m = {d["cellstorlek_m"]}, hojd_max_m = {d["hojd_max_m"]}, h_min_grader = {d["h_min_grader"]}'
    )
    svfpar = (
        f'azimutriktningar = {int(d["azimutriktningar"])}, '
        f'cellstorlek_m = {d["cellstorlek_m"]}, hojd_max_m = {d["hojd_max_m"]}, h_min_grader = {d["h_min_grader"]}'
    )
    vscpar = (
        f'cellstorlek_m = {d["cellstorlek_m"]}, hojd_max_m = {d["hojd_max_m"]}, h_min_grader = {d["h_min_grader"]}, '
        f'fasad_steg_m = {d["fasad_steg_m"]}, vaningshojd_m = {d["vaningshojd_m"]}'
    )
    dag += [
        "", "[[analyser]]", 'id = "sol"', 'losare = "dagsljus.soltimmar_mark"', f"fokus = {fok}", f"parametrar = {{ {dagpar} }}",
        "", "[[analyser]]", 'id = "svf"', 'losare = "dagsljus.svf_mark"', f"fokus = {fok}", f"parametrar = {{ {svfpar} }}",
        "", "[[analyser]]", 'id = "vsc"', 'losare = "dagsljus.vsc_fasad"', f"fokus = {fok}", f"parametrar = {{ {vscpar} }}",
    ]  # fmt: skip
    for s in scen:
        slugg = str(s["slug"])
        vatten += ["", "[[jamforelser]]", 'analys = "skyfall"', 'utdata = "max_djup"', 'fore = "bas"', f'efter = "{slugg}"', "troskel = 0.01"]
        dag += [
            "", "[[jamforelser]]", 'analys = "sol"', 'utdata = "soltimmar"', 'fore = "bas"', f'efter = "{slugg}"', "troskel = 0.1",
            "", "[[jamforelser]]", 'analys = "svf"', 'utdata = "svf"', 'fore = "bas"', f'efter = "{slugg}"', "troskel = 0.01",
        ]  # fmt: skip
    fv, fd = _malfil("skyfall"), _malfil("dagsljus")
    _skriv_text_atomiskt(fv, "\n".join(vatten) + "\n")
    _skriv_text_atomiskt(fd, "\n".join(dag) + "\n")
    skrivna = [fv, fd]
    if _har_ekologi_underlag(manifest):
        gid, gver = tolka_ref(str(projekt["geografi"]))
        manifest_fil = versionsmapp(geo_rot, gid, gver) / MANIFEST_NAMN
        natverk = _ekologi_natverk(kommun)
        eko = [
            f"# Ekologi i projektet {pid} (geografin {projekt['geografi']}): nuläget och scenarier.",
            'kontrakt = "K20/v1"',
            f'fraga_id = {_toml_str(grundfraga_ref(pid, "ekologi"))}',
            f'beskrivning = {_toml_str("Ekologisk konnektivitet (skiss) i " + pid)}',
            "",
            "[scenarier.bas]",
            bas(geo, "bas").rstrip(),
        ]
        for s in scen:
            slugg = str(s["slug"])
            eko += ["", f"[scenarier.{slugg}]", bas(geo, slugg).rstrip(), f'k9 = [{_toml_str(_rel(fdir, mapp / s["k9_dagsljus"]))}]']
        eko += [
            "",
            "[[analyser]]",
            'id = "konnektivitet"',
            'losare = "ekologi.konnektivitet"',
            f"fokus = {fok}",
            f"parametrar = {{ natverk = {_toml_str(natverk)} }}",
            f"indata = {{ geografi = {_toml_str(_rel(fdir, manifest_fil))} }}",
        ]
        for s in scen:
            slugg = str(s["slug"])
            eko += [
                "", "[[jamforelser]]", 'analys = "konnektivitet"', 'utdata = "stromtathet"',
                'fore = "bas"', f'efter = "{slugg}"', "troskel = 0.01",
                "", "[[jamforelser]]", 'analys = "konnektivitet"', 'utdata = "kansighet"',
                'fore = "bas"', f'efter = "{slugg}"', "troskel = 0.01",
            ]
        fe = _malfil("ekologi")
        _skriv_text_atomiskt(fe, "\n".join(eko) + "\n")
        skrivna.append(fe)
    else:
        _rensa_inaktiv("ekologi")
    luft_info = _luft_underlag(kommun, geo_rot, manifest)
    if luft_info is not None:
        lk, vader_fil, vagar_fil = luft_info
        veg_toml = "true" if lk.vegetation else "false"
        luft_gem = (
            f"dx_m = {lk.dx_m:g}, riktningar = {lk.riktningar}, "
            f"genomstromningar = {lk.genomstromningar:g}, "
            f"buffert_uppstroms_m = {lk.buffert_uppstroms_m:g}, "
            f"buffert_nedstroms_m = {lk.buffert_nedstroms_m:g}, "
            f"buffert_sidor_m = {lk.buffert_sidor_m:g}, "
            f"omsampling = {_toml_str(lk.omsampling)}, vegetation = {veg_toml}"
        )
        beskr = f"Vindkomfort och luftkvalitet i {pid}"
        if lk.bakgrund_ug_m3 is not None and lk.bakgrund_kalla:
            beskr += f" (bakgrund: {lk.bakgrund_ug_m3:g} µg/m³, {lk.bakgrund_kalla})"
        luft_rader = [
            f"# Luft i projektet {pid} (geografin {projekt['geografi']}): nuläget och scenarier.",
            'kontrakt = "K20/v1"',
            f'fraga_id = {_toml_str(grundfraga_ref(pid, "luft"))}',
            f"beskrivning = {_toml_str(beskr)}",
            "",
            "[scenarier.bas]",
            bas(geo, "bas").rstrip(),
        ]
        for s in scen:
            slugg = str(s["slug"])
            luft_rader += [
                "",
                f"[scenarier.{slugg}]",
                bas(geo, slugg).rstrip(),
                f'k9 = [{_toml_str(_rel(fdir, mapp / s["k9_dagsljus"]))}]',
            ]
        vader_rel = _toml_str(_rel(fdir, vader_fil))
        luft_rader += [
            "",
            "[[analyser]]",
            'id = "vindkomfort"',
            'losare = "luft.vindkomfort"',
            f"parametrar = {{ {luft_gem}, kriterium = {_toml_str(lk.kriterium)} }}",
            f"indata = {{ vader = {vader_rel} }}",
        ]
        if vagar_fil is not None:
            vagar_rel = _toml_str(_rel(fdir, vagar_fil))
            luft_rader += [
                "",
                "[[analyser]]",
                'id = "halt"',
                'losare = "luft.halt"',
                f"parametrar = {{ {luft_gem}, amne = {_toml_str(lk.amne)}, utvardering_hojd_m = {lk.utvardering_hojd_m:g} }}",
                f"indata = {{ vagar = {vagar_rel}, vader = {vader_rel} }}",
            ]
            if lk.bakgrund_ug_m3 is not None:
                luft_rader += [
                    "",
                    "[[analyser]]",
                    'id = "mkn"',
                    'losare = "luft.mkn"',
                    'beror_pa = ["halt"]',
                    f"parametrar = {{ bakgrund_ug_m3 = {lk.bakgrund_ug_m3:g} }}",
                ]
        for s in scen:
            slugg = str(s["slug"])
            luft_rader += [
                "",
                "[[jamforelser]]",
                'analys = "vindkomfort"',
                'utdata = "forstarkning"',
                'fore = "bas"',
                f'efter = "{slugg}"',
                "troskel = 0.05",
            ]
            if vagar_fil is not None:
                luft_rader += [
                    "",
                    "[[jamforelser]]",
                    'analys = "halt"',
                    'utdata = "arsmedel"',
                    'fore = "bas"',
                    f'efter = "{slugg}"',
                    "troskel = 0.1",
                ]
        fl = _malfil("luft")
        _skriv_text_atomiskt(fl, "\n".join(luft_rader) + "\n")
        skrivna.append(fl)
    else:
        _rensa_inaktiv("luft")
    return skrivna


# ------------------------------------------------------------------------------------ scenario


def skapa_scenario_hus(
    mapp: Path,
    *,
    kommun: KommunKonfig,
    geo_rot: Path,
    namn: str,
    centrum: tuple[float, float],
    bredd_m: float,
    djup_m: float,
    hojd_m: float,
    status: str = "forslag",
    skriv: Skriv = print,
    konfig: Mapping[str, Any] | None = None,
    lagring: Any = None,
    cache_rot: Path | None = None,
) -> dict[str, Any]:
    """Ett ritat hus (byggnad_ny) som K9-scenario mot geografin i projektet, och diffen mot nuläget."""
    from karna.ritat import RitatFel, kontrollera_andringar, normalisera_ring
    from karna.scenario import Andring, Planscenario, diff_scenarier, skriv_scenario

    if status not in SCENARIO_STATUS:
        raise SkapaFel(f"Okänd scenariostatus '{status}'. Tillåtna: {', '.join(SCENARIO_STATUS)}.")
    projekt = las_projekt(mapp)
    manifest, _ = las_manifest(geo_rot, str(projekt["geografi"]))
    slugg = slug(namn)
    cx, cy = centrum
    ring = normalisera_ring(
        [(cx - bredd_m / 2, cy - djup_m / 2), (cx + bredd_m / 2, cy - djup_m / 2), (cx + bredd_m / 2, cy + djup_m / 2), (cx - bredd_m / 2, cy + djup_m / 2)]
    )
    ring.append(list(ring[0]))
    andring = {
        "typ": "byggnad_ny",
        "andring_id": f"hus-{slugg}",
        "geometri": {"type": "Polygon", "coordinates": [ring]},
        "egenskaper": {"hojd_m": float(hojd_m), "namn": namn},
    }
    geo_k1 = _sakerstall_projekt_k1(
        mapp,
        geo_rot,
        manifest,
        avgransning=tuple(projekt["avgransning_3011"]),
        vatten_ruta=_giltig_rektangel(projekt.get("vatten_ruta_3011")),
        konfig=konfig,
        lagring=lagring,
        cache_rot=cache_rot,
    )
    rutor_geo = [r for _, r in _rutor(geo_k1)]
    try:
        kontroll = kontrollera_andringar([andring], rutor_geo)
    except RitatFel as exc:
        raise SkapaFel(str(exc)) from exc

    k9 = mapp / "k9"
    ut: dict[str, Any] = {}
    recept = tuple(sha256_fil(r / "recept.json") for r in sorted(geo_k1.glob("mm_*")) if (r / "recept.json").is_file())
    if not recept:
        raise SkapaFel(f"Basen {geo_k1} saknar recept.json.")
    nulage = Planscenario("nulage", recept, ())
    sc = Planscenario(slugg, recept, (Andring.fran_dict(andring),), beskrivning=f"{namn} ({status})")
    for kort in ("dagsljus", "vatten"):
        skriv_scenario(sc, k9 / f"{slugg}_{kort}.json")
    diff = diff_scenarier(nulage, sc)
    post = {
        "slug": slugg, "namn": namn, "status": status,
        "k9_dagsljus": f"k9/{slugg}_dagsljus.json", "k9_vatten": f"k9/{slugg}_vatten.json",
        "diff": {"tillagda": [a.andring_id for a in diff.tillagda], "borttagna": [a.andring_id for a in diff.borttagna], "andrade": [a[0].andring_id for a in diff.andrade]},
        "hus": kontroll["hus"],
        "skapad": datetime.now(UTC).isoformat(timespec="seconds"),
    }  # fmt: skip
    fil = mapp / "scenarier.json"
    d = json.loads(fil.read_text(encoding="utf-8"))
    d["scenarier"] = [s for s in d["scenarier"] if s["slug"] != slugg] + [post]
    _skriv_json(fil, d)
    skriv_fragor(
        mapp,
        kommun,
        geo_rot,
        manifest,
        k1_mapp=geo_k1,
        konfig=konfig,
        lagring=lagring,
        cache_rot=cache_rot,
    )
    ut.update(post)
    skriv(
        f"Scenario '{slugg}' ({status}): diff mot nuläget = {len(diff.tillagda)} tillagda, {len(diff.borttagna)} borttagna, "
        f"{len(diff.andrade)} ändrade."
    )
    return ut


def lista_scenarier(mapp: Path) -> list[dict[str, Any]]:
    return list(json.loads((mapp / "scenarier.json").read_text(encoding="utf-8"))["scenarier"])


# --------------------------------------------------------------------------------------- köra


def kor_projekt(
    mapp: Path, *, rot: Path, scenario: str | None = None, skriv: Skriv = print, tjanst: Any = None
) -> dict[str, dict[str, Any]]:
    """Kör skyfall, dagsljus (och ekologi när `ekologi.toml` finns) för nuläget och scenarierna."""
    from webb.api import STANDARD_CACHEMAPP, STANDARD_KORNINGSMAPP
    from webb.fragor import FragaTjanst

    projekt = las_projekt(mapp)
    pid = str(projekt["projekt_id"])
    s3_vy = mapp / S3_VY_MAPPNAMN
    if (s3_vy / "horisont").is_dir():
        from dagsljus.floden_losare import registrera_forberaknad_horisont_mapp

        registrera_forberaknad_horisont_mapp(s3_vy / "horisont")
    if (s3_vy / "sankgraf_k2").is_dir():
        from vatten.losare import registrera_forberaknad_sankgraf_mapp

        registrera_forberaknad_sankgraf_mapp(s3_vy / "sankgraf_k2")
    t = tjanst or FragaTjanst(
        rot=rot, fragemappar=[mapp / "fragor"], cachemapp=rot / STANDARD_CACHEMAPP,
        korningsmapp=rot / STANDARD_KORNINGSMAPP, projektrot=mapp.parent,
    )  # fmt: skip
    fragor: list[tuple[str, Path]] = []
    for namn in GRUNDFRAGOR:
        fil = hitta_grundfraga_fil(mapp, namn, projekt_id=pid)
        if fil is not None:
            fragor.append((namn, fil))
    resultat: dict[str, dict[str, Any]] = {}
    fragefiler = t._fragefiler()  # noqa: SLF001
    for fraga, fil in fragor:
        ref = grundfraga_ref(pid, fraga)
        for r, f in fragefiler.items():
            if f.resolve() == fil.resolve():
                ref = r
                break
        skriv(f"Kör {fraga} ({ref}) ...")
        status, _ = t.kor_synkront(ref, f"{pid}-{fraga}", projekt.get("register_id"))
        resultat[fraga] = status
        skriv(f"  {fraga}: {status.get('status')}")
    return resultat
