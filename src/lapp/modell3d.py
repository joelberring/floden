"""Import av detaljerade 3D-modeller (Rhino `.3dm`, glTF `.glb`/`.gltf`, Wavefront `.obj`) till K50.

Floden räknar på en 2,5D-geometri: marken är ett höjdraster, en byggnad är ett fotavtryck med en
takhöjd och ett träd är en punkt med höjd och krondiameter. En detaljerad 3D-modell (volymer,
fasader, fönster, takdetaljer, trädkronor som mesh) översätts därför hit, aldrig tvärtom:

1. **Läsning** (`las_3dm`, `las_gltf`, `las_obj`; `packa_upp_3d_zip` för en zip med modell och
   buffertar): varje mesh blir en `Del3D` med lagernamn, grupp (objekt
   eller blockinstans) och trianglar i modellens koordinater (meter, Z upp). Rhino-block
   (`InstanceReference`) och glTF-noders transformer tillämpas. Det som inte är mesh (kurvor,
   punkter, Brep utan renderingsmesh) räknas i `ej_mesh`; inget hoppas över i tysthet.
2. **Lagerroller** (`lagerroller`): användaren anger vilket lager som är `byggnad`, `terrang`,
   `trad` eller `ignorera` (glob-mönster, första träffen gäller). Lager utan roll läses inte in och
   redovisas. `foresla_lagerroller` ger bara förslag på roller utifrån lagernamnet.
3. **Georeferens** (`Georeferens`): modellens origo i EPSG:3011 och RH 2000 anges uttryckligen,
   eller läses ur filen (Flodens egen glTF-export). Den gissas aldrig. `skatta_forskjutning` kan
   skatta en horisontell förskjutning ur kontrollpunkter (till exempel trädpunkter i en GeoPackage)
   och redovisar avvikelserna.
4. **Översättning** (`importera_3d`):
   - *byggnad*: trianglarnas horisontella projektion slås ihop till fotavtryck (exakt, inte via
     raster); grupper vars fotavtryck överlappar (vägg- och takmesh av samma hus) slås ihop.
     Takhöjden är högsta punkten (`takhojd="max"`, förval) eller det ytviktade medlet av
     uppåtvända ytor (`takhojd="medel"`); basen är meshens lägsta punkt.
   - *terrang*: trianglarna interpoleras till ett höjdraster (cellmitt, linjärt i triangeln).
   - *trad*: kronor och stammar som står på samma plats slås ihop till ett träd.

Resultatet är en `K50Modell` (samma som GeoPackage-, DXF- och IFC-importen ger) plus ett
terrängraster. Se `docs/CAD-BIM.md`, avsnittet "Detaljerade 3D-modeller".

`.3dm` kräver paketet `rhino3dm` (extra `[rhino]`); glTF läses med ren Python och numpy.
"""

from __future__ import annotations

import base64
import fnmatch
import json
import math
import re
import struct
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from numpy.typing import NDArray
from scipy.spatial import cKDTree
from shapely.geometry import MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient as orientera_polygon

from gemensamt.koordinater import EPSG_INTERN, HOJDSYSTEM
from lapp.cad_bim import (
    CadBimFel,
    K50Byggnad,
    K50Modell,
    K50Trad,
)

FORMAT_IMPORT3D = "floden-import3d/v1"

ROLLER: tuple[str, ...] = ("byggnad", "terrang", "trad", "ignorera")
TAKHOJD_REGLER: tuple[str, ...] = ("max", "medel")

# Skydd mot orimliga raster (celler) och modeller (trianglar).
MAX_TERRANG_CELLER = 60_000_000
MAX_TRIANGLAR = 40_000_000
# Ett trädobjekt bredare än så här är flera träd i ett mesh och delas upp.
MAX_TRADBREDD_M = 40.0

_RHINO_ENHETER_M: dict[str, float] = {
    "Millimeters": 0.001,
    "Centimeters": 0.01,
    "Decimeters": 0.1,
    "Meters": 1.0,
    "Kilometers": 1000.0,
    "Inches": 0.0254,
    "Feet": 0.3048,
    "Yards": 0.9144,
}

_GLTF_KOMPONENT: dict[int, Any] = {
    5120: np.int8,
    5121: np.uint8,
    5122: np.int16,
    5123: np.uint16,
    5125: np.uint32,
    5126: np.float32,
}
_GLTF_ANTAL: dict[str, int] = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}

# Nyckelord för förslag (gemener). Ordningen spelar roll: detaljer före byggnad. Lager med ord ur
# `_INGET_FORSLAG` (ytor och punkter som ännu inte har någon roll) får inget förslag.
_INGET_FORSLAG: tuple[str, ...] = ("bevuxen", "natur", "punkt", "point")
_FORSLAG: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "ignorera",
        (
            "fönster",
            "fonster",
            "window",
            "balkong",
            "balcon",
            "detalj",
            "detail",
            "kurv",
            "contour",
            "ursprunglig",
            "tidigare",
            "arkiv",
            "kartunderlag",
        ),
    ),
    ("trad", ("krona", "kronor", "träd", "trad", "tree", "stam", "canopy", "foliage", "grenar")),
    ("terrang", ("terräng", "terrang", "terrain", "ground", "dtm")),
    ("byggnad", ("byggnad", "hus", "tak", "volym", "building", "roof", "wall", "fasad")),
)


# ---------------------------------------------------------------------------
# Datatyper
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Georeferens:
    """Modellens origo i EPSG:3011 (meter) och RH 2000: `E = x + e`, `N = y + n`, `Z = z + z0`.

    Modellens axlar antas vara parallella med SWEREF 99 18 00 (+x öst, +y nord, +z upp); rotation
    stöds inte i den här versionen.
    """

    ursprung_e_m: float
    ursprung_n_m: float
    ursprung_z_m: float
    kalla: str = "angiven"

    def __post_init__(self) -> None:
        for namn in ("ursprung_e_m", "ursprung_n_m", "ursprung_z_m"):
            varde = float(getattr(self, namn))
            if not math.isfinite(varde):
                raise CadBimFel(f"Georeferens.{namn} måste vara ett ändligt tal, fick {varde}.")
            object.__setattr__(self, namn, varde)

    def tillampa(self, horn_m: NDArray[np.float64]) -> NDArray[np.float64]:
        """Modellkoordinater (n, 3) till EPSG:3011/RH 2000 (n, 3), i float64."""
        ut = np.asarray(horn_m, dtype=np.float64).copy()
        ut[:, 0] += self.ursprung_e_m
        ut[:, 1] += self.ursprung_n_m
        ut[:, 2] += self.ursprung_z_m
        return ut

    def som_dict(self) -> dict[str, Any]:
        return {
            "ursprung_e_m": self.ursprung_e_m,
            "ursprung_n_m": self.ursprung_n_m,
            "ursprung_z_m": self.ursprung_z_m,
            "kalla": self.kalla,
        }


@dataclass(frozen=True)
class Del3D:
    """En triangelmesh ur en 3D-fil, i modellens koordinater (meter, Z upp)."""

    lager: str
    grupp: str
    horn_m: NDArray[np.float64]
    trianglar: NDArray[np.int64]
    namn: str = ""

    def __post_init__(self) -> None:
        horn = np.asarray(self.horn_m, dtype=np.float64).reshape(-1, 3)
        tri = np.asarray(self.trianglar, dtype=np.int64).reshape(-1, 3)
        if tri.size and (tri.min() < 0 or tri.max() >= horn.shape[0]):
            raise CadBimFel(f"Mesh '{self.grupp}' i lagret '{self.lager}' har ogiltiga index.")
        if not np.all(np.isfinite(horn)):
            raise CadBimFel(f"Mesh '{self.grupp}' i lagret '{self.lager}' har icke-ändliga hörn.")
        object.__setattr__(self, "horn_m", horn)
        object.__setattr__(self, "trianglar", tri)

    @property
    def antal_trianglar(self) -> int:
        return int(self.trianglar.shape[0])


@dataclass(frozen=True)
class Last3D:
    """Allt som lästs ur en 3D-fil, före översättning."""

    filtyp: str
    delar: tuple[Del3D, ...]
    lager: Mapping[str, int]
    ej_mesh: Mapping[str, int] = field(default_factory=dict)
    varningar: tuple[str, ...] = ()
    georeferens: Georeferens | None = None
    enhet: str = "Meters"
    skala_till_m: float = 1.0

    @property
    def lagernamn(self) -> tuple[str, ...]:
        return tuple(sorted(self.lager))


@dataclass(frozen=True)
class Terrangraster:
    """Höjdraster (m RH 2000) i EPSG:3011; `transform` = (dx, 0, x_min, 0, -dy, y_max)."""

    hojd_m: NDArray[np.float32]
    transform: tuple[float, float, float, float, float, float]
    upplosning_m: float

    @property
    def antal_tomma_celler(self) -> int:
        return int(np.count_nonzero(~np.isfinite(self.hojd_m)))

    def hojd_vid(self, e_m: float, n_m: float) -> float | None:
        dx, _, x0, _, ndy, y0 = self.transform
        kol = int(math.floor((e_m - x0) / dx))
        rad = int(math.floor((n_m - y0) / ndy))
        if 0 <= rad < self.hojd_m.shape[0] and 0 <= kol < self.hojd_m.shape[1]:
            varde = float(self.hojd_m[rad, kol])
            return varde if math.isfinite(varde) else None
        return None


@dataclass(frozen=True)
class Forskjutningsskattning:
    """Horisontell förskjutning (modell -> EPSG:3011) skattad ur kontrollpunkter."""

    dx_m: float
    dy_m: float
    antal_par: int
    antal_modellpunkter: int
    antal_kartpunkter: int
    median_avvikelse_m: float
    p95_avvikelse_m: float
    max_avvikelse_m: float

    def som_dict(self) -> dict[str, Any]:
        return {
            "dx_m": self.dx_m,
            "dy_m": self.dy_m,
            "antal_par": self.antal_par,
            "antal_modellpunkter": self.antal_modellpunkter,
            "antal_kartpunkter": self.antal_kartpunkter,
            "median_avvikelse_m": self.median_avvikelse_m,
            "p95_avvikelse_m": self.p95_avvikelse_m,
            "max_avvikelse_m": self.max_avvikelse_m,
        }


@dataclass(frozen=True)
class Import3DResultat:
    """Resultatet av `importera_3d`: K50-modell, terrängraster och redovisning."""

    modell: K50Modell
    terrang: Terrangraster | None
    filtyp: str
    georeferens: Georeferens
    lagerroller: tuple[tuple[str, str], ...]
    lager: Mapping[str, Mapping[str, Any]]
    ej_mesh: Mapping[str, int]
    varningar: tuple[str, ...]
    takhojd: str

    def rapport(self) -> dict[str, Any]:
        """Redovisning som JSON (`floden-import3d/v1`)."""
        terr: dict[str, Any] | None = None
        if self.terrang is not None:
            hojd = self.terrang.hojd_m
            fin = hojd[np.isfinite(hojd)]
            terr = {
                "upplosning_m": self.terrang.upplosning_m,
                "rader": int(hojd.shape[0]),
                "kolumner": int(hojd.shape[1]),
                "transform": list(self.terrang.transform),
                "tomma_celler": self.terrang.antal_tomma_celler,
                "min_rh2000_m": float(fin.min()) if fin.size else None,
                "max_rh2000_m": float(fin.max()) if fin.size else None,
            }
        return {
            "format": FORMAT_IMPORT3D,
            "filtyp": self.filtyp,
            "koordinatsystem": f"EPSG:{EPSG_INTERN}",
            "hojdsystem": HOJDSYSTEM,
            "georeferens": self.georeferens.som_dict(),
            "takhojd": self.takhojd,
            "lagerroller": [{"monster": m, "roll": r} for m, r in self.lagerroller],
            "lager": {k: dict(v) for k, v in sorted(self.lager.items())},
            "antal": {
                "byggnader": len(self.modell.byggnader),
                "trad": len(self.modell.trad),
            },
            "terrang": terr,
            "ej_mesh": dict(sorted(self.ej_mesh.items())),
            "varningar": list(self.varningar),
        }


# ---------------------------------------------------------------------------
# Lagerroller
# ---------------------------------------------------------------------------


def tolka_lagerroller(
    regler: Mapping[str, str] | Sequence[tuple[str, str]] | Sequence[str],
) -> tuple[tuple[str, str], ...]:
    """Normaliserar lagerroller: `{mönster: roll}`, `[(mönster, roll)]` eller `["mönster=roll"]`.

    Mönstret är ett glob-mönster (`*`, `?`) mot lagrets fullständiga namn eller någon av dess
    nivåer (Rhino `Förälder::Barn`), utan hänsyn till versaler. Första träffen gäller.
    """
    par: list[tuple[str, str]] = []
    if isinstance(regler, Mapping):
        par = [(str(k), str(v)) for k, v in regler.items()]
    else:
        for post in regler:
            if isinstance(post, str):
                if "=" not in post:
                    raise CadBimFel(f"Lagerroll '{post}' saknar '=' (skriv 'mönster=roll').")
                monster, _, roll = post.rpartition("=")
                par.append((monster, roll))
            else:
                monster, roll = post
                par.append((str(monster), str(roll)))
    ut: list[tuple[str, str]] = []
    for monster, roll in par:
        monster = monster.strip()
        roll = roll.strip().lower()
        if not monster:
            raise CadBimFel("Ett lagermönster är tomt.")
        if roll not in ROLLER:
            raise CadBimFel(f"Okänd roll '{roll}' för '{monster}'. Tillåtna: {', '.join(ROLLER)}.")
        ut.append((monster, roll))
    return tuple(ut)


def roll_for_lager(lager: str, regler: Sequence[tuple[str, str]]) -> str | None:
    """Rollen för ett lager enligt reglerna, eller `None` om inget mönster träffar."""
    namn = lager.casefold()
    nivaer = [n.strip().casefold() for n in lager.split("::")]
    for monster, roll in regler:
        m = monster.casefold()
        if fnmatch.fnmatchcase(namn, m) or any(fnmatch.fnmatchcase(n, m) for n in nivaer):
            return roll
    return None


def foresla_lagerroller(lagernamn: Iterable[str]) -> dict[str, str | None]:
    """Förslag på roll per lager utifrån nyckelord i namnet (bara förslag, aldrig förval)."""
    ut: dict[str, str | None] = {}
    for lager in lagernamn:
        namn = lager.split("::")[-1].casefold()
        forslag: str | None = None
        if any(o in namn for o in _INGET_FORSLAG):
            ut[lager] = None
            continue
        for roll, ord_ in _FORSLAG:
            if any(o in namn for o in ord_):
                forslag = roll
                break
        ut[lager] = forslag
    return ut


# ---------------------------------------------------------------------------
# Läsning: Rhino .3dm
# ---------------------------------------------------------------------------


def _importera_rhino3dm() -> Any:
    try:
        import rhino3dm  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - beror på miljön
        raise CadBimFel(
            "Rhino-filer (.3dm) kräver paketet rhino3dm: pip install -e '.[rhino]'."
        ) from exc
    return rhino3dm


def _rhino_matris(xform: Any) -> NDArray[np.float64]:
    return np.array(
        [[float(getattr(xform, f"M{r}{k}")) for k in range(4)] for r in range(4)],
        dtype=np.float64,
    )


def _rhino_mesh_arrayer(mesh: Any) -> tuple[NDArray[np.float64], NDArray[np.int64]]:
    """Hörn (float64) och trianglar ur en `rhino3dm.Mesh`."""
    bbox = mesh.GetBoundingBox(True)
    stor = max(abs(bbox.Min.X), abs(bbox.Min.Y), abs(bbox.Min.Z), abs(bbox.Max.X), abs(bbox.Max.Y))
    if stor > 50_000.0:
        # ToFloatArray är float32: ger ~0,5 m fel vid SWEREF-koordinater. Läs i dubbel precision.
        punkter = mesh.Vertices.ToPoint3dArray()
        horn = np.array([(p.X, p.Y, p.Z) for p in punkter], dtype=np.float64)
    else:
        horn = np.asarray(mesh.Vertices.ToFloatArray(), dtype=np.float64).reshape(-1, 3)
    tri = np.asarray(mesh.Faces.ToIntArray(True), dtype=np.int64).reshape(-1, 3)
    return horn, tri


def las_3dm(sokvag: str | Path, *, roller: Sequence[tuple[str, str]] | None = None) -> Last3D:
    """Läser en Rhino-fil. Med `roller` hämtas bara geometri för lager som har en roll
    (utom `ignorera`); övriga lager räknas men läses inte in."""
    rhino3dm = _importera_rhino3dm()
    p = Path(sokvag)
    fil = rhino3dm.File3dm.Read(str(p))
    if fil is None:
        raise CadBimFel(f"Kunde inte läsa Rhino-filen '{p.name}'.")

    enhet = str(fil.Settings.ModelUnitSystem).split(".")[-1]
    if enhet not in _RHINO_ENHETER_M:
        raise CadBimFel(
            f"Rhino-filens enhet '{enhet}' stöds inte (stöds: {sorted(_RHINO_ENHETER_M)})."
        )
    skala = _RHINO_ENHETER_M[enhet]

    lagernamn = {lag.Index: str(lag.FullPath) for lag in fil.Layers}
    definitioner = {str(d.Id): d for d in fil.InstanceDefinitions}
    objekt_per_id = {str(o.Attributes.ObjectId): o for o in fil.Objects}

    delar: list[Del3D] = []
    lager_tri: Counter[str] = Counter()
    ej_mesh: Counter[str] = Counter()
    varningar: list[str] = []
    definitionsobjekt = rhino3dm.ObjectMode.InstanceDefinitionObject

    def ska_lasas(lager: str) -> bool:
        if roller is None:
            return True
        roll = roll_for_lager(lager, roller)
        return roll is not None and roll != "ignorera"

    def mesher(geom: Any, typ: str, lager: str) -> list[Any]:
        if typ == "Mesh":
            return [geom]
        if typ == "Extrusion":
            m = geom.GetMesh(rhino3dm.MeshType.Any)
            if m is None:
                ej_mesh[f"{typ} utan renderingsmesh"] += 1
                return []
            return [m]
        if typ == "Brep":
            ut = []
            for i in range(len(geom.Faces)):
                m = geom.Faces[i].GetMesh(rhino3dm.MeshType.Any)
                if m is None:
                    ej_mesh["Brep utan renderingsmesh"] += 1
                    return []
                ut.append(m)
            return ut
        ej_mesh[typ] += 1
        return []

    def besok(obj: Any, matris: NDArray[np.float64], grupp: str, djup: int) -> None:
        geom = obj.Geometry
        typ = type(geom).__name__
        if typ == "InstanceReferenceGeometry":
            if djup > 16:
                raise CadBimFel(f"Blocket '{grupp}' är nästlat djupare än 16 nivåer.")
            defn = definitioner.get(str(geom.ParentIdefId))
            if defn is None:
                ej_mesh["Blockinstans utan definition"] += 1
                return
            ny = matris @ _rhino_matris(geom.Xform)
            for oid in defn.GetObjectIds():
                barn = objekt_per_id.get(str(oid))
                if barn is not None:
                    besok(barn, ny, grupp, djup + 1)
            return
        lager = lagernamn.get(obj.Attributes.LayerIndex, "(okänt lager)")
        if typ not in ("Mesh", "Extrusion", "Brep"):
            ej_mesh[typ] += 1
            lager_tri[lager] += 0
            return
        if not ska_lasas(lager):
            for m in mesher(geom, typ, lager):
                lager_tri[lager] += int(m.Faces.TriangleCount + 2 * m.Faces.QuadCount)
            return
        for m in mesher(geom, typ, lager):
            horn, tri = _rhino_mesh_arrayer(m)
            if tri.size == 0:
                continue
            hom = np.c_[horn, np.ones(len(horn))] @ matris.T
            horn_m = hom[:, :3] * skala
            namn = str(obj.Attributes.Name or "")
            delar.append(Del3D(lager=lager, grupp=grupp, horn_m=horn_m, trianglar=tri, namn=namn))
            lager_tri[lager] += int(tri.shape[0])

    identitet = np.eye(4)
    raknare: Counter[str] = Counter()
    for obj in fil.Objects:
        if obj.Attributes.Mode == definitionsobjekt:
            continue
        geom = obj.Geometry
        namn = str(obj.Attributes.Name or "")
        if type(geom).__name__ == "InstanceReferenceGeometry":
            defn = definitioner.get(str(geom.ParentIdefId))
            bas = namn or (str(defn.Name) if defn is not None else "block")
        else:
            bas = namn or str(obj.Attributes.ObjectId)[:8]
        raknare[bas] += 1
        grupp = bas if raknare[bas] == 1 else f"{bas}#{raknare[bas]}"
        besok(obj, identitet, grupp, 0)

    if sum(lager_tri.values()) > MAX_TRIANGLAR:
        raise CadBimFel(f"Modellen har fler än {MAX_TRIANGLAR} trianglar.")
    ankare = fil.EarthAnchorPoint
    if math.isfinite(ankare.EarthBasepointLatitude) and abs(ankare.EarthBasepointLatitude) <= 90:
        varningar.append(
            "Rhino-filen har en jordankarpunkt (Earth Anchor Point); den används inte. "
            "Ange origo i EPSG:3011 uttryckligen."
        )
    return Last3D(
        filtyp="3dm",
        delar=tuple(delar),
        lager=dict(lager_tri),
        ej_mesh=dict(ej_mesh),
        varningar=tuple(varningar),
        georeferens=None,
        enhet=enhet,
        skala_till_m=skala,
    )


# ---------------------------------------------------------------------------
# Läsning: glTF 2.0 (.glb / .gltf)
# ---------------------------------------------------------------------------


def _nodmatris(nod: Mapping[str, Any]) -> NDArray[np.float64]:
    if "matrix" in nod:
        return np.asarray(nod["matrix"], dtype=np.float64).reshape(4, 4).T  # kolumnordning
    t = np.asarray(nod.get("translation", [0.0, 0.0, 0.0]), dtype=np.float64)
    x, y, z, w = (float(v) for v in nod.get("rotation", [0.0, 0.0, 0.0, 1.0]))
    s = np.asarray(nod.get("scale", [1.0, 1.0, 1.0]), dtype=np.float64)
    rot = np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )
    m = np.eye(4)
    m[:3, :3] = rot * s[None, :]
    m[:3, 3] = t
    return m


def _gltf_dokument(p: Path) -> tuple[dict[str, Any], list[bytes]]:
    data = p.read_bytes()
    if data[:4] == b"glTF":
        if len(data) < 20:
            raise CadBimFel(f"'{p.name}' är en trasig GLB-fil.")
        version, langd = struct.unpack_from("<II", data, 4)
        if version != 2:
            raise CadBimFel(f"'{p.name}' är glTF version {version}; bara 2.0 stöds.")
        pos = 12
        dok: dict[str, Any] | None = None
        bin_chunk = b""
        while pos + 8 <= min(langd, len(data)):
            clen, ctyp = struct.unpack_from("<II", data, pos)
            chunk = data[pos + 8 : pos + 8 + clen]
            if ctyp == 0x4E4F534A:
                dok = json.loads(chunk.decode("utf-8"))
            elif ctyp == 0x004E4942:
                bin_chunk = chunk
            pos += 8 + clen
        if dok is None:
            raise CadBimFel(f"'{p.name}' saknar JSON-del.")
        buffertar: list[bytes] = []
        for i, buf in enumerate(dok.get("buffers", [])):
            if "uri" not in buf and i == 0:
                buffertar.append(bin_chunk)
            else:
                buffertar.append(_gltf_uri(p, str(buf.get("uri", ""))))
        return dok, buffertar
    try:
        json_dok: dict[str, Any] = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CadBimFel(f"'{p.name}' är varken GLB eller glTF-JSON.") from exc
    return json_dok, [_gltf_uri(p, str(b.get("uri", ""))) for b in json_dok.get("buffers", [])]


def _gltf_uri(p: Path, uri: str) -> bytes:
    if uri.startswith("data:"):
        _, _, nyttolast = uri.partition(",")
        return base64.b64decode(nyttolast)
    if not uri or "://" in uri or uri.startswith("/") or ".." in Path(uri).parts:
        raise CadBimFel(f"glTF-bufferten '{uri}' kan inte läsas (bara filer bredvid modellen).")
    mal = p.parent / uri
    if not mal.is_file():
        raise CadBimFel(f"glTF-bufferten '{uri}' saknas bredvid '{p.name}'.")
    return mal.read_bytes()


def _gltf_accessor(dok: Mapping[str, Any], buffertar: Sequence[bytes], index: int) -> NDArray[Any]:
    acc = dok["accessors"][index]
    if "sparse" in acc:
        raise CadBimFel("glTF-accessorer med 'sparse' stöds inte.")
    dtyp = np.dtype(_GLTF_KOMPONENT[int(acc["componentType"])]).newbyteorder("<")
    antal_komp = _GLTF_ANTAL[str(acc["type"])]
    antal = int(acc["count"])
    if "bufferView" not in acc:
        return np.zeros((antal, antal_komp), dtype=dtyp)
    vy = dok["bufferViews"][int(acc["bufferView"])]
    buf = buffertar[int(vy["buffer"])]
    start = int(vy.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    elem = dtyp.itemsize * antal_komp
    steg = int(vy.get("byteStride", 0)) or elem
    slut = start + steg * (antal - 1) + elem if antal else start
    if slut > len(buf):
        raise CadBimFel("glTF-accessor pekar utanför sin buffert.")
    arr: NDArray[Any] = np.ndarray(
        shape=(antal, antal_komp),
        dtype=dtyp,
        buffer=buf,
        offset=start,
        strides=(steg, dtyp.itemsize),
    )
    return np.array(arr)


def las_gltf(sokvag: str | Path, *, roller: Sequence[tuple[str, str]] | None = None) -> Last3D:
    """Läser glTF 2.0 (`.glb` eller `.gltf`). Lagret är namnet på scenens rotnod; gruppen är noden
    närmast under roten (eller roten själv). glTF har Y upp; hörnen vänds till Z upp med
    `(x, y, z)_modell = (x, -z, y)_glTF`, samma konvention som Flodens export och Rhinos
    glTF-export."""
    p = Path(sokvag)
    dok, buffertar = _gltf_dokument(p)
    if str(dok.get("asset", {}).get("version", "")).split(".")[0] != "2":
        raise CadBimFel(f"'{p.name}' är inte glTF 2.0.")
    kravda = [str(e) for e in dok.get("extensionsRequired", [])]
    if kravda:
        raise CadBimFel(
            f"glTF-filen kräver tillägg som inte stöds: {', '.join(kravda)} "
            "(exportera utan Draco- eller meshopt-komprimering)."
        )

    noder = dok.get("nodes", [])
    scener = dok.get("scenes", [])
    scen_index = int(dok.get("scene", 0))
    rotnoder = (
        [int(i) for i in scener[scen_index].get("nodes", [])] if scener else list(range(len(noder)))
    )

    delar: list[Del3D] = []
    lager_tri: Counter[str] = Counter()
    ej_mesh: Counter[str] = Counter()
    upp_till_z = np.array(
        [[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], dtype=np.float64
    )
    grupp_namn: Counter[str] = Counter()

    def ska_lasas(lager: str) -> bool:
        if roller is None:
            return True
        roll = roll_for_lager(lager, roller)
        return roll is not None and roll != "ignorera"

    def besok(idx: int, foralder: NDArray[np.float64], lager: str, grupp: str, djup: int) -> None:
        if djup > 64:
            raise CadBimFel("glTF-scenen är nästlad djupare än 64 nivåer.")
        nod = noder[idx]
        matris = foralder @ _nodmatris(nod)
        if "mesh" in nod:
            mesh = dok["meshes"][int(nod["mesh"])]
            las = ska_lasas(lager)
            for prim in mesh.get("primitives", []):
                lage = int(prim.get("mode", 4))
                if lage != 4:
                    ej_mesh[f"glTF-primitiv läge {lage}"] += 1
                    continue
                attr = prim.get("attributes", {})
                if "POSITION" not in attr:
                    ej_mesh["glTF-primitiv utan POSITION"] += 1
                    continue
                if "indices" in prim:
                    antal_tri = int(dok["accessors"][int(prim["indices"])]["count"]) // 3
                else:
                    antal_tri = int(dok["accessors"][int(attr["POSITION"])]["count"]) // 3
                lager_tri[lager] += antal_tri
                if not las or antal_tri == 0:
                    continue
                pos = _gltf_accessor(dok, buffertar, int(attr["POSITION"]))
                if pos.dtype != np.float32 or pos.shape[1] != 3:
                    raise CadBimFel(
                        "glTF POSITION måste vara VEC3 float (kvantiserade hörn stöds inte)."
                    )
                if "indices" in prim:
                    tri = _gltf_accessor(dok, buffertar, int(prim["indices"])).astype(np.int64)
                else:
                    tri = np.arange(pos.shape[0], dtype=np.int64)
                tri = tri.reshape(-1)[: antal_tri * 3].reshape(-1, 3)
                hom = np.c_[pos.astype(np.float64), np.ones(len(pos))] @ (upp_till_z @ matris).T
                delar.append(
                    Del3D(
                        lager=lager,
                        grupp=grupp,
                        horn_m=hom[:, :3],
                        trianglar=tri,
                        namn=str(nod.get("name", "")),
                    )
                )
        for barn in nod.get("children", []):
            barn_grupp = grupp
            if djup == 0:
                bas = str(noder[int(barn)].get("name") or f"nod{int(barn)}")
                grupp_namn[bas] += 1
                barn_grupp = bas if grupp_namn[bas] == 1 else f"{bas}#{grupp_namn[bas]}"
            besok(int(barn), matris, lager, barn_grupp, djup + 1)

    for rot in rotnoder:
        namn = str(noder[rot].get("name") or f"nod{rot}")
        grupp_namn[namn] += 1
        grupp = namn if grupp_namn[namn] == 1 else f"{namn}#{grupp_namn[namn]}"
        besok(rot, np.eye(4), namn, grupp, 0)

    if sum(lager_tri.values()) > MAX_TRIANGLAR:
        raise CadBimFel(f"Modellen har fler än {MAX_TRIANGLAR} trianglar.")

    georef: Georeferens | None = None
    extras = dok.get("asset", {}).get("extras") or {}
    if isinstance(extras, Mapping) and all(
        k in extras for k in ("ursprung_e_m", "ursprung_n_m", "ursprung_z_m")
    ):
        if int(extras.get("epsg", EPSG_INTERN)) != EPSG_INTERN:
            raise CadBimFel(f"glTF-filens georeferens är i EPSG:{extras.get('epsg')}, inte 3011.")
        georef = Georeferens(
            float(extras["ursprung_e_m"]),
            float(extras["ursprung_n_m"]),
            float(extras["ursprung_z_m"]),
            kalla="fil (asset.extras)",
        )
    return Last3D(
        filtyp="glb" if p.suffix.lower() == ".glb" else "gltf",
        delar=tuple(delar),
        lager=dict(lager_tri),
        ej_mesh=dict(ej_mesh),
        georeferens=georef,
    )


# ---------------------------------------------------------------------------
# Läsning: Wavefront OBJ
# ---------------------------------------------------------------------------

OBJ_UPPAXLAR: tuple[str, ...] = ("z", "y")
_OBJ_URSPRUNG = re.compile(
    r"^#\s*Ursprung_(?:EPSG3011_E|EPSG3011_N|RH2000_Z)_m:\s*([-+0-9.eE]+)\s*$"
)


def las_obj(
    sokvag: str | Path,
    *,
    roller: Sequence[tuple[str, str]] | None = None,
    upp: str = "z",
) -> Last3D:
    """Läser Wavefront OBJ (bara `v` och `f`; polygoner trianguleras som solfjädrar).

    Lagret är senaste `g`-namnet (eller `o`-namnet om filen saknar `g`), gruppen senaste `o`.
    OBJ har ingen bestämd uppaxel: `upp="z"` (förval; Flodens och Rhinos export) läser hörnen som
    de står, `upp="y"` (Blender, SketchUp och många andra) vänder dem med `(x, y, z) = (x, -z, y)`.
    Flodens egen OBJ-export bär origo i kommentarer; det blir filens georeferens.
    """
    if upp not in OBJ_UPPAXLAR:
        raise CadBimFel(f"upp måste vara en av {OBJ_UPPAXLAR}, fick '{upp}'.")
    p = Path(sokvag)
    horn: list[tuple[float, float, float]] = []
    # (lager, grupp) -> lista med trianglar som globala hörnindex
    ytor: dict[tuple[str, str], list[tuple[int, int, int]]] = defaultdict(list)
    lager_tri: Counter[str] = Counter()
    ej_mesh: Counter[str] = Counter()
    ursprung: list[float] = []
    g_namn: str | None = None
    o_namn = "standard"
    har_g = False

    def index(tok: str) -> int:
        i = int(tok.split("/", 1)[0])
        return i - 1 if i > 0 else len(horn) + i

    with p.open("r", encoding="utf-8", errors="replace") as fh:
        for nr, rad in enumerate(fh, start=1):
            if not rad or rad[0] == "#":
                if rad.startswith("#"):
                    m = _OBJ_URSPRUNG.match(rad.strip())
                    if m:
                        ursprung.append(float(m.group(1)))
                continue
            delar = rad.split()
            if not delar:
                continue
            nyckel = delar[0]
            try:
                if nyckel == "v":
                    horn.append((float(delar[1]), float(delar[2]), float(delar[3])))
                elif nyckel == "f":
                    idx = [index(t) for t in delar[1:]]
                    if len(idx) < 3:
                        ej_mesh["OBJ-yta med färre än 3 hörn"] += 1
                        continue
                    lager = (g_namn if har_g else o_namn) or "standard"
                    lager_tri[lager] += len(idx) - 2
                    ytor_lista = ytor[(lager, o_namn)]
                    for k in range(1, len(idx) - 1):
                        ytor_lista.append((idx[0], idx[k], idx[k + 1]))
                elif nyckel == "g":
                    har_g = True
                    g_namn = " ".join(delar[1:]) or "standard"
                elif nyckel == "o":
                    o_namn = " ".join(delar[1:]) or "standard"
                elif nyckel in ("l", "p", "curv", "curv2", "surf"):
                    ej_mesh[f"OBJ '{nyckel}'"] += 1
            except (IndexError, ValueError) as exc:
                raise CadBimFel(
                    f"'{p.name}' rad {nr}: kan inte tolkas ({rad.strip()[:60]})."
                ) from exc

    if sum(lager_tri.values()) > MAX_TRIANGLAR:
        raise CadBimFel(f"Modellen har fler än {MAX_TRIANGLAR} trianglar.")
    alla = np.asarray(horn, dtype=np.float64).reshape(-1, 3)
    if upp == "y":
        alla = np.c_[alla[:, 0], -alla[:, 2], alla[:, 1]]

    delar_ut: list[Del3D] = []
    for (lager, grupp), tri_lista in ytor.items():
        if roller is not None:
            roll = roll_for_lager(lager, roller)
            if roll is None or roll == "ignorera":
                continue
        tri = np.asarray(tri_lista, dtype=np.int64)
        if tri.min() < 0 or tri.max() >= alla.shape[0]:
            raise CadBimFel(f"'{p.name}': en yta i '{grupp}' pekar på ett hörn som inte finns.")
        anvanda, ny_tri = np.unique(tri, return_inverse=True)
        delar_ut.append(
            Del3D(
                lager=lager,
                grupp=grupp,
                horn_m=alla[anvanda],
                trianglar=ny_tri.reshape(-1, 3),
                namn=grupp,
            )
        )

    georef = (
        Georeferens(ursprung[0], ursprung[1], ursprung[2], kalla="fil (OBJ-kommentar)")
        if len(ursprung) == 3
        else None
    )
    return Last3D(
        filtyp="obj",
        delar=tuple(delar_ut),
        lager=dict(lager_tri),
        ej_mesh=dict(ej_mesh),
        georeferens=georef,
    )


MODELL3D_ANDELSER: tuple[str, ...] = (".3dm", ".glb", ".gltf", ".obj")
MAX_ZIP_OPACKAT_BYTES = 2 * 1024 * 1024 * 1024


def packa_upp_3d_zip(zip_sokvag: str | Path, mal: str | Path) -> Path:
    """Packar upp en zip med en 3D-modell (t.ex. `.gltf` med `.bin` och texturer) i `mal` och
    returnerar sökvägen till modellfilen. Zippen måste innehålla exakt en modellfil; sökvägar
    utanför `mal` och orimligt stora filer avvisas."""
    mal_p = Path(mal).resolve()
    mal_p.mkdir(parents=True, exist_ok=True)
    try:
        zf = zipfile.ZipFile(zip_sokvag)
    except zipfile.BadZipFile as exc:
        raise CadBimFel("Zip-filen är trasig eller inte en zip.") from exc
    with zf:
        poster = [i for i in zf.infolist() if not i.is_dir()]
        if sum(i.file_size for i in poster) > MAX_ZIP_OPACKAT_BYTES:
            raise CadBimFel("Zip-filen är för stor uppackad (över 2 GB).")
        modeller = [
            i
            for i in poster
            if Path(i.filename).suffix.lower() in MODELL3D_ANDELSER
            and not Path(i.filename).name.startswith("._")
            and "__MACOSX" not in Path(i.filename).parts
        ]
        if len(modeller) != 1:
            hittade = ", ".join(i.filename for i in modeller) or "ingen"
            raise CadBimFel(
                "Zip-filen ska innehålla exakt en 3D-modell (.3dm, .glb, .gltf eller .obj); "
                f"hittade {hittade}."
            )
        skrivet = 0
        for i in poster:
            ut = (mal_p / i.filename).resolve()
            if not ut.is_relative_to(mal_p):
                raise CadBimFel(f"Zip-filen har en otillåten sökväg: '{i.filename}'.")
            ut.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(i) as kalla, ut.open("wb") as fh:
                while block := kalla.read(1 << 20):
                    skrivet += len(block)
                    if skrivet > MAX_ZIP_OPACKAT_BYTES:
                        raise CadBimFel("Zip-filen är för stor uppackad (över 2 GB).")
                    fh.write(block)
        return (mal_p / modeller[0].filename).resolve()


def las_3d(
    sokvag: str | Path,
    *,
    roller: Sequence[tuple[str, str]] | None = None,
    obj_upp: str = "z",
) -> Last3D:
    """Läser `.3dm`, `.glb`, `.gltf` eller `.obj` utifrån filändelsen."""
    andelse = Path(sokvag).suffix.lower()
    if andelse == ".3dm":
        return las_3dm(sokvag, roller=roller)
    if andelse in (".glb", ".gltf"):
        return las_gltf(sokvag, roller=roller)
    if andelse == ".obj":
        return las_obj(sokvag, roller=roller, upp=obj_upp)
    raise CadBimFel(f"Filformatet '{andelse}' stöds inte (stöds: .3dm, .glb, .gltf, .obj).")


# ---------------------------------------------------------------------------
# Georeferens ur kontrollpunkter
# ---------------------------------------------------------------------------


def skatta_forskjutning(
    modell_xy: NDArray[np.float64],
    karta_xy: NDArray[np.float64],
    *,
    start: tuple[float, float] | None = None,
    max_iterationer: int = 50,
) -> Forskjutningsskattning:
    """Skattar en ren horisontell förskjutning `karta ≈ modell + (dx, dy)` ur två punktmängder
    utan känd parning (närmaste granne, iterativt, med median). Avvikelserna redovisas; bedöm
    dem innan förskjutningen används. Ingen rotation eller skala skattas."""
    m = np.asarray(modell_xy, dtype=np.float64).reshape(-1, 2)
    k = np.asarray(karta_xy, dtype=np.float64).reshape(-1, 2)
    if len(m) < 3 or len(k) < 3:
        raise CadBimFel("Minst tre punkter i både modell och karta behövs för att skatta läget.")
    d = np.asarray(start, dtype=np.float64) if start is not None else k.mean(0) - m.mean(0)
    trad = cKDTree(k)
    grans = np.inf
    for _ in range(max_iterationer):
        avst, idx = trad.query(m + d)
        urval = avst <= grans if math.isfinite(grans) else np.ones(len(m), dtype=bool)
        if urval.sum() < 3:
            break
        steg = np.median(k[idx[urval]] - (m[urval] + d), axis=0)
        d = d + steg
        grans = max(3.0 * float(np.median(avst[urval])), 0.05)
        if float(np.hypot(*steg)) < 1e-6:
            break
    avst, _ = trad.query(m + d)
    par = avst <= max(3.0 * float(np.median(avst)), 0.05)
    a = avst[par]
    return Forskjutningsskattning(
        dx_m=float(d[0]),
        dy_m=float(d[1]),
        antal_par=int(par.sum()),
        antal_modellpunkter=int(len(m)),
        antal_kartpunkter=int(len(k)),
        median_avvikelse_m=float(np.median(a)),
        p95_avvikelse_m=float(np.percentile(a, 95)),
        max_avvikelse_m=float(a.max()),
    )


# ---------------------------------------------------------------------------
# Översättning
# ---------------------------------------------------------------------------


def _triangelpunkter(del_: Del3D, geo: Georeferens) -> NDArray[np.float64]:
    """(m, 3, 3) trianglar i EPSG:3011/RH 2000."""
    horn = geo.tillampa(del_.horn_m)
    ut: NDArray[np.float64] = horn[del_.trianglar]
    return ut


def _horisontell_area(tri: NDArray[np.float64]) -> NDArray[np.float64]:
    a = tri[:, 1, :2] - tri[:, 0, :2]
    b = tri[:, 2, :2] - tri[:, 0, :2]
    ut: NDArray[np.float64] = 0.5 * (a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0])
    return ut


def _fotavtryck(tri: NDArray[np.float64]) -> BaseGeometry:
    """Horisontell projektion av trianglarna (exakt union).

    Bara väggar (inget tak): ytorna som väggarnas kanter sluter."""
    area = np.abs(_horisontell_area(tri))
    plana = tri[area > 1e-4]
    if len(plana):
        ringar = np.concatenate([plana[:, :, :2], plana[:, :1, :2]], axis=1)
        polys = shapely.polygons(ringar)
        geom = shapely.union_all(shapely.make_valid(polys), grid_size=0.001)
    else:
        geom = shapely.GeometryCollection()
    if geom.is_empty or geom.area <= 0:
        kanter = np.concatenate([tri[:, [0, 1], :2], tri[:, [1, 2], :2], tri[:, [2, 0], :2]])
        langd = np.hypot(*(kanter[:, 1] - kanter[:, 0]).T)
        linjer = shapely.linestrings(kanter[langd > 1e-6])
        if len(linjer):
            nat = shapely.union_all(linjer, grid_size=0.001)
            geom = shapely.union_all(list(shapely.get_parts(shapely.polygonize([nat]))))
    return geom


def _polygoner(geom: BaseGeometry) -> list[Polygon]:
    ut: list[Polygon] = []
    for g in shapely.get_parts(geom):
        if isinstance(g, Polygon) and not g.is_empty:
            ut.append(g)
        elif isinstance(g, MultiPolygon):
            ut.extend(p for p in g.geoms if not p.is_empty)
        elif hasattr(g, "geoms"):
            ut.extend(_polygoner(g))
    return ut


class _Unionsmangd:
    def __init__(self, n: int) -> None:
        self.foralder = list(range(n))

    def hitta(self, i: int) -> int:
        while self.foralder[i] != i:
            self.foralder[i] = self.foralder[self.foralder[i]]
            i = self.foralder[i]
        return i

    def forena(self, a: int, b: int) -> None:
        ra, rb = self.hitta(a), self.hitta(b)
        if ra != rb:
            self.foralder[max(ra, rb)] = min(ra, rb)


def _byggnader(
    delar: Sequence[Del3D],
    geo: Georeferens,
    *,
    takhojd: str,
    min_area_m2: float,
    overlapp_andel: float,
    varningar: list[str],
) -> list[K50Byggnad]:
    grupper: dict[str, list[Del3D]] = defaultdict(list)
    for d in delar:
        grupper[d.grupp].append(d)
    namn = list(grupper)
    tri_per: list[NDArray[np.float64]] = []
    fot_per: list[BaseGeometry] = []
    utan_fot = 0
    for g in namn:
        tri = np.concatenate([_triangelpunkter(d, geo) for d in grupper[g]])
        fot = _fotavtryck(tri)
        if fot.is_empty or fot.area <= 0:
            utan_fot += 1
        tri_per.append(tri)
        fot_per.append(fot)
    if utan_fot:
        varningar.append(
            f"{utan_fot} byggnadsobjekt gav inget fotavtryck (varken tak eller slutna väggar) och "
            "slogs ihop med det de överlappar eller hoppades över."
        )

    # Slå ihop grupper vars fotavtryck överlappar (t.ex. väggar och tak som separata mesh).
    uf = _Unionsmangd(len(namn))
    giltiga = [i for i, f in enumerate(fot_per) if not f.is_empty and f.area > 0]
    if giltiga:
        trad = shapely.STRtree([fot_per[i] for i in giltiga])
        a_idx, b_idx = trad.query([fot_per[i] for i in giltiga], predicate="intersects")
        for a, b in zip(a_idx.tolist(), b_idx.tolist(), strict=True):
            if a >= b:
                continue
            fa, fb = fot_per[giltiga[a]], fot_per[giltiga[b]]
            gemensam = fa.intersection(fb).area
            if gemensam > overlapp_andel * min(fa.area, fb.area):
                uf.forena(giltiga[a], giltiga[b])
    # Grupper utan fotavtryck: till den grupp vars fotavtryck innehåller deras mittpunkt.
    if giltiga:
        for i in range(len(namn)):
            if fot_per[i].is_empty or fot_per[i].area <= 0:
                mitt = tri_per[i][:, :, :2].reshape(-1, 2).mean(0)
                traffar = trad.query(Point(mitt), predicate="intersects")
                if len(traffar):
                    uf.forena(i, giltiga[int(traffar[0])])

    komponenter: dict[int, list[int]] = defaultdict(list)
    for i in range(len(namn)):
        komponenter[uf.hitta(i)].append(i)

    byggnader: list[K50Byggnad] = []
    anvanda_id: Counter[str] = Counter()
    sma = 0
    for medlemmar in komponenter.values():
        fot = shapely.union_all([fot_per[i] for i in medlemmar], grid_size=0.001)
        if fot.is_empty:
            continue
        tri = np.concatenate([tri_per[i] for i in medlemmar])
        mitt = tri.mean(axis=1)
        delnamn = [namn[i] for i in medlemmar]
        lagerset = sorted({d.lager for i in medlemmar for d in grupper[namn[i]]})
        polys = sorted(_polygoner(fot), key=lambda p: -p.area)
        sma += sum(1 for p in polys if p.area < min_area_m2)
        polys = [p for p in polys if p.area >= min_area_m2]
        for nr, poly in enumerate(polys):
            urval = shapely.contains_xy(poly.buffer(0.05), mitt[:, 0], mitt[:, 1])
            if not urval.any():
                sma += 1
                continue
            t = tri[urval]
            z = t[:, :, 2]
            z_bas = float(z.min())
            z_max = float(z.max())
            # Uppåtvända ytor (normalens z-komponent > 0,1): ytviktat medel av takhöjden.
            n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
            nlen = np.linalg.norm(n, axis=1)
            upp = (nlen > 0) & (n[:, 2] > 0.1 * np.maximum(nlen, 1e-12))
            vikt = np.abs(_horisontell_area(t[upp]))
            z_upp = t[upp][:, :, 2].mean(axis=1)
            z_medel = float(np.average(z_upp, weights=vikt)) if vikt.sum() > 0 else z_max
            z_tak = z_max if takhojd == "max" else z_medel
            bas_id = delnamn[0] if len(delnamn) == 1 else f"{delnamn[0]}+{len(delnamn) - 1}"
            if len(polys) > 1:
                bas_id = f"{bas_id}_{nr + 1}"
            oid = _sakert_id(bas_id, "byggnad")
            anvanda_id[oid] += 1
            if anvanda_id[oid] > 1:
                oid = f"{oid}_{anvanda_id[oid]}"
            ren = shapely.simplify(poly, 0.01, preserve_topology=True)
            if not isinstance(ren, Polygon) or ren.is_empty or ren.area <= 0:
                ren = poly
            byggnader.append(
                K50Byggnad(
                    objekt_id=oid,
                    fotavtryck=orientera_polygon(
                        Polygon(ren.exterior.coords, [r.coords for r in ren.interiors]), 1.0
                    ),
                    byggnadshojd_m=max(z_tak - z_bas, 0.0),
                    z_bas_rh2000_m=z_bas,
                    takform="platt",
                    namn=delnamn[0],
                    egenskaper={
                        "kalla_objekt": ";".join(delnamn)[:500],
                        "kalla_lager": ";".join(lagerset)[:500],
                        "tak_max_rh2000_m": round(z_max, 3),
                        "tak_medel_rh2000_m": round(z_medel, 3),
                        "takhojd_regel": takhojd,
                        "antal_trianglar": int(t.shape[0]),
                    },
                )
            )
    if sma:
        varningar.append(
            f"{sma} fotavtrycksdelar under {min_area_m2} m² (eller utan trianglar) togs inte med."
        )
    return byggnader


def _sakert_id(text: str, forval: str) -> str:
    rensad = "".join(c if (c.isascii() and c.isalnum()) or c in "-_" else "_" for c in text.strip())
    rensad = rensad.strip("_")
    if not rensad or not rensad[0].isalnum():
        return forval
    return rensad[:80]


def _terrang(delar: Sequence[Del3D], geo: Georeferens, upplosning_m: float) -> Terrangraster:
    tri = np.concatenate([_triangelpunkter(d, geo) for d in delar])
    area = _horisontell_area(tri)
    tri = tri[np.abs(area) > 1e-9]
    if len(tri) == 0:
        raise CadBimFel("Terränglagren har inga trianglar med horisontell utbredning.")
    r = float(upplosning_m)
    x_min = math.floor(float(tri[:, :, 0].min()) / r) * r
    x_max = math.ceil(float(tri[:, :, 0].max()) / r) * r
    y_min = math.floor(float(tri[:, :, 1].min()) / r) * r
    y_max = math.ceil(float(tri[:, :, 1].max()) / r) * r
    kol = max(int(round((x_max - x_min) / r)), 1)
    rad = max(int(round((y_max - y_min) / r)), 1)
    if kol * rad > MAX_TERRANG_CELLER:
        raise CadBimFel(
            f"Terrängrastret blir {rad} x {kol} celler vid {r} m; välj en grövre upplösning."
        )
    hojd = np.full(rad * kol, np.nan, dtype=np.float64)

    # Cellmittpunkter inom varje triangels omskrivna rektangel, i block.
    k0 = np.clip(np.ceil((tri[:, :, 0].min(1) - x_min) / r - 0.5), 0, kol - 1).astype(np.int64)
    k1 = np.clip(np.floor((tri[:, :, 0].max(1) - x_min) / r - 0.5), -1, kol - 1).astype(np.int64)
    r0 = np.clip(np.ceil((y_max - tri[:, :, 1].max(1)) / r - 0.5), 0, rad - 1).astype(np.int64)
    r1 = np.clip(np.floor((y_max - tri[:, :, 1].min(1)) / r - 0.5), -1, rad - 1).astype(np.int64)
    nk = np.maximum(k1 - k0 + 1, 0)
    nr = np.maximum(r1 - r0 + 1, 0)
    antal = nk * nr
    gransen = 4_000_000
    start = 0
    n_tri = len(tri)
    while start < n_tri:
        kum = np.cumsum(antal[start:])
        slut = start + int(np.searchsorted(kum, gransen, side="right"))
        slut = max(slut, start + 1)
        sel = np.arange(start, min(slut, n_tri))
        tot = int(antal[sel].sum())
        if tot:
            ti = np.repeat(sel, antal[sel])
            forskj = np.arange(tot) - np.repeat(np.cumsum(antal[sel]) - antal[sel], antal[sel])
            cc = k0[ti] + forskj % nk[ti]
            rr = r0[ti] + forskj // nk[ti]
            px = x_min + (cc + 0.5) * r
            py = y_max - (rr + 0.5) * r
            a, b, c = tri[ti, 0], tri[ti, 1], tri[ti, 2]
            det = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (
                a[:, 1] - c[:, 1]
            )
            l1 = ((b[:, 1] - c[:, 1]) * (px - c[:, 0]) + (c[:, 0] - b[:, 0]) * (py - c[:, 1])) / det
            l2 = ((c[:, 1] - a[:, 1]) * (px - c[:, 0]) + (a[:, 0] - c[:, 0]) * (py - c[:, 1])) / det
            l3 = 1.0 - l1 - l2
            eps = -1e-9
            inne = (l1 >= eps) & (l2 >= eps) & (l3 >= eps)
            z = l1 * a[:, 2] + l2 * b[:, 2] + l3 * c[:, 2]
            cell = rr[inne] * kol + cc[inne]
            np.fmax.at(hojd, cell, z[inne])
        start = int(sel[-1]) + 1
    return Terrangraster(
        hojd_m=hojd.reshape(rad, kol).astype(np.float32),
        transform=(r, 0.0, x_min, 0.0, -r, y_max),
        upplosning_m=r,
    )


def _dela_i_komponenter(del_: Del3D) -> list[Del3D]:
    """Delar en mesh i sammanhängande delar (hörn svetsas på 1 mm). En exporterad modell kan ha
    alla stammar i ett enda mesh; varje stam ska bli ett eget objekt."""
    if del_.antal_trianglar < 2:
        return [del_]
    from scipy.sparse import coo_matrix  # noqa: PLC0415
    from scipy.sparse.csgraph import connected_components  # noqa: PLC0415

    nyckel = np.round(del_.horn_m * 1000.0).astype(np.int64)
    _, svetsad = np.unique(nyckel, axis=0, return_inverse=True)
    svetsad = svetsad.reshape(-1)
    t = svetsad[del_.trianglar]
    rad = np.concatenate([t[:, 0], t[:, 1]])
    kol = np.concatenate([t[:, 1], t[:, 2]])
    n = int(svetsad.max()) + 1
    graf = coo_matrix((np.ones(len(rad), dtype=np.int8), (rad, kol)), shape=(n, n))
    antal, etikett = connected_components(graf, directed=False)
    if antal <= 1:
        return [del_]
    tri_etikett = etikett[t[:, 0]]
    ut: list[Del3D] = []
    for k in range(antal):
        val = tri_etikett == k
        if not val.any():
            continue
        tri = del_.trianglar[val]
        anvanda, ny_tri = np.unique(tri, return_inverse=True)
        ut.append(
            Del3D(
                lager=del_.lager,
                grupp=f"{del_.grupp}~{len(ut) + 1}",
                horn_m=del_.horn_m[anvanda],
                trianglar=ny_tri.reshape(-1, 3),
                namn=del_.namn,
            )
        )
    return ut


def _trad(
    delar: Sequence[Del3D],
    geo: Georeferens,
    terrang: Terrangraster | None,
    varningar: list[str],
) -> list[K50Trad]:
    grupper: dict[str, list[Del3D]] = defaultdict(list)
    fragment: set[str] = set()
    for d in delar:
        if float(np.ptp(d.horn_m[:, :2], axis=0).max()) > MAX_TRADBREDD_M:
            # Ett mesh bredare än ett träd (t.ex. alla stammar i ett): dela i sammanhängande delar.
            for komp in _dela_i_komponenter(d):
                grupper[komp.grupp].append(komp)
                fragment.add(komp.grupp)
        else:
            grupper[d.grupp].append(d)
    namn = list(grupper)
    if not namn:
        return []
    lador = []
    for g in namn:
        horn = geo.tillampa(np.concatenate([d.horn_m for d in grupper[g]]))
        lo, hi = horn.min(0), horn.max(0)
        lador.append((lo, hi, grupper[g][0].lager))
    mitt = np.array([[(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2] for lo, hi, _ in lador])
    bredd = np.array([((hi[0] - lo[0]) + (hi[1] - lo[1])) / 2 for lo, hi, _ in lador])
    uf = _Unionsmangd(len(namn))
    hela = [i for i, g in enumerate(namn) if g not in fragment]
    delbitar = [i for i, g in enumerate(namn) if g in fragment]

    def klustra(index: list[int]) -> None:
        if len(index) < 2:
            return
        radie = max(0.5, 0.15 * float(bredd[index].max()))
        for a, b in cKDTree(mitt[index]).query_pairs(radie):
            ia, ib = index[a], index[b]
            grans = max(0.5, 0.15 * max(bredd[ia], bredd[ib]))
            if float(np.hypot(*(mitt[ia] - mitt[ib]))) <= grans:
                uf.forena(ia, ib)

    # Hela objekt (en krona, en stam): samma plats -> samma träd.
    klustra(hela)
    # Delbitar ur ett uppdelat mesh: till närmaste hela objekt vars krona de står under.
    losa: list[int] = []
    if hela and delbitar:
        avst, narmast = cKDTree(mitt[hela]).query(mitt[delbitar])
        for i, d, j in zip(delbitar, avst.tolist(), narmast.tolist(), strict=True):
            mal = hela[int(j)]
            if d <= 0.5 * bredd[mal] + 0.5:
                uf.forena(i, mal)
            else:
                losa.append(i)
    else:
        losa = delbitar
    klustra(losa)
    komponenter: dict[int, list[int]] = defaultdict(list)
    for i in range(len(namn)):
        komponenter[uf.hitta(i)].append(i)

    trad: list[K50Trad] = []
    fran_terrang = 0
    anvanda: Counter[str] = Counter()
    for medlemmar in komponenter.values():
        krona = max(medlemmar, key=lambda i: bredd[i])
        x, y = (float(v) for v in mitt[krona])
        z_topp = max(float(lador[i][1][2]) for i in medlemmar)
        z_lag = min(float(lador[i][0][2]) for i in medlemmar)
        z_mark = terrang.hojd_vid(x, y) if terrang is not None else None
        kalla_mark = "terrang"
        if z_mark is None:
            z_mark = z_lag
            kalla_mark = "lagsta_punkt"
        else:
            fran_terrang += 1
        oid = _sakert_id(namn[krona], "trad")
        anvanda[oid] += 1
        if anvanda[oid] > 1:
            oid = f"{oid}_{anvanda[oid]}"
        trad.append(
            K50Trad(
                objekt_id=oid,
                position=Point(x, y, z_mark),
                z_mark_rh2000_m=z_mark,
                krondiameter_m=float(bredd[krona]),
                tradhojd_m=max(z_topp - z_mark, 0.0),
                egenskaper={
                    "kalla_lager": ";".join(sorted({lador[i][2] for i in medlemmar}))[:500],
                    "kalla_objekt": ";".join(namn[i] for i in medlemmar)[:500],
                    "z_mark_kalla": kalla_mark,
                },
            )
        )
    if terrang is None:
        varningar.append(
            "Träden står på sin lägsta punkt (stammens fot); ingen terräng gavs att mäta mot."
        )
    elif fran_terrang < len(trad):
        varningar.append(
            f"{len(trad) - fran_terrang} träd ligger utanför terrängrastret och står på sin "
            "lägsta punkt."
        )
    return trad


def importera_3d(
    kalla: str | Path | Last3D,
    *,
    lagerroller: Mapping[str, str] | Sequence[tuple[str, str]] | Sequence[str],
    georeferens: Georeferens | None = None,
    takhojd: str = "max",
    terrang_upplosning_m: float = 0.5,
    min_byggnadsarea_m2: float = 2.0,
    overlapp_andel: float = 0.5,
) -> Import3DResultat:
    """Översätter en 3D-modell till K50 (byggnader, träd) och ett terrängraster.

    `lagerroller` är obligatorisk. `georeferens` måste anges om filen inte själv bär en (Flodens
    glTF-export gör det); en angiven georeferens går före filens.
    """
    regler = tolka_lagerroller(lagerroller)
    if not regler:
        raise CadBimFel("Ange minst en lagerroll (t.ex. '02 Byggnader=byggnad').")
    if takhojd not in TAKHOJD_REGLER:
        raise CadBimFel(f"takhojd måste vara en av {TAKHOJD_REGLER}, fick '{takhojd}'.")
    if not (math.isfinite(terrang_upplosning_m) and terrang_upplosning_m > 0):
        raise CadBimFel("terrang_upplosning_m måste vara > 0.")
    last = kalla if isinstance(kalla, Last3D) else las_3d(kalla, roller=regler)
    varningar = list(last.varningar)

    if georeferens is not None:
        geo = georeferens
        if last.georeferens is not None and (
            abs(last.georeferens.ursprung_e_m - geo.ursprung_e_m) > 1e-6
            or abs(last.georeferens.ursprung_n_m - geo.ursprung_n_m) > 1e-6
            or abs(last.georeferens.ursprung_z_m - geo.ursprung_z_m) > 1e-6
        ):
            varningar.append("Filens egen georeferens ersattes av den angivna.")
    elif last.georeferens is not None:
        geo = last.georeferens
    else:
        raise CadBimFel(
            "Filen saknar georeferens. Ange modellens origo i EPSG:3011 och RH 2000 "
            "(ursprung E, N, Z) eller skatta det ur kontrollpunkter."
        )

    per_roll: dict[str, list[Del3D]] = defaultdict(list)
    for d in last.delar:
        roll = roll_for_lager(d.lager, regler)
        if roll is not None and roll != "ignorera":
            per_roll[roll].append(d)

    lagerinfo: dict[str, dict[str, Any]] = {}
    objekt_per_lager: Counter[str] = Counter()
    for d in last.delar:
        objekt_per_lager[d.lager] += 1
    for lager, antal_tri in last.lager.items():
        lagerinfo[lager] = {
            "roll": roll_for_lager(lager, regler),
            "trianglar": int(antal_tri),
            "inlasta_mesh": int(objekt_per_lager.get(lager, 0)),
        }
    utan_roll = sorted(k for k, v in lagerinfo.items() if v["roll"] is None and v["trianglar"] > 0)
    if utan_roll:
        varningar.append(
            f"{len(utan_roll)} lager med trianglar saknar roll och lästes inte in: "
            + ", ".join(utan_roll[:12])
            + (" …" if len(utan_roll) > 12 else "")
        )
    for roll in ("byggnad", "terrang", "trad"):
        if any(r == roll for _, r in regler) and not per_roll.get(roll):
            varningar.append(f"Rollen '{roll}' är angiven men inget lager med trianglar fick den.")

    terrang = (
        _terrang(per_roll["terrang"], geo, terrang_upplosning_m)
        if per_roll.get("terrang")
        else None
    )
    if terrang is not None and terrang.antal_tomma_celler:
        varningar.append(
            f"Terrängrastret har {terrang.antal_tomma_celler} celler utan triangel (NaN)."
        )
    byggnader = (
        _byggnader(
            per_roll["byggnad"],
            geo,
            takhojd=takhojd,
            min_area_m2=min_byggnadsarea_m2,
            overlapp_andel=overlapp_andel,
            varningar=varningar,
        )
        if per_roll.get("byggnad")
        else []
    )
    trad = _trad(per_roll["trad"], geo, terrang, varningar) if per_roll.get("trad") else []
    if last.ej_mesh:
        varningar.append(
            "Objekt som inte är mesh lästes inte in: "
            + ", ".join(f"{k} ({v})" for k, v in sorted(last.ej_mesh.items()))
        )

    modell = K50Modell(
        byggnader=tuple(byggnader),
        trad=tuple(trad),
        kalla_crs=(
            f"{last.filtyp} lokalt + origo {geo.ursprung_e_m:.3f}, {geo.ursprung_n_m:.3f}, "
            f"{geo.ursprung_z_m:.3f}"
        ),
        varningar=tuple(dict.fromkeys(varningar)),
    )
    return Import3DResultat(
        modell=modell,
        terrang=terrang,
        filtyp=last.filtyp,
        georeferens=geo,
        lagerroller=regler,
        lager=lagerinfo,
        ej_mesh=dict(last.ej_mesh),
        varningar=tuple(dict.fromkeys(varningar)),
        takhojd=takhojd,
    )


def skriv_terrang_geotiff(terrang: Terrangraster, sokvag: str | Path) -> Path:
    """Skriver terrängrastret som GeoTIFF (float32, NaN = saknas) i EPSG:3011."""
    import rasterio  # noqa: PLC0415
    from rasterio.transform import Affine  # noqa: PLC0415

    p = Path(sokvag)
    dx, _, x0, _, ndy, y0 = terrang.transform
    with rasterio.open(
        p,
        "w",
        driver="GTiff",
        height=terrang.hojd_m.shape[0],
        width=terrang.hojd_m.shape[1],
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG_INTERN}",
        transform=Affine(dx, 0.0, x0, 0.0, ndy, y0),
        nodata=float("nan"),
        compress="deflate",
    ) as ds:
        ds.write(terrang.hojd_m, 1)
    return p
