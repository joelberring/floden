# CAD/BIM-interoperabilitet (GeoPackage, DXF, LandXML 1.2, IFC & 3D-mesh)

Modulen [`src/lapp/cad_bim.py`](../src/lapp/cad_bim.py) ger deterministisk in- och utmatning mellan vanliga CAD-, BIM- och GIS-verktyg (QGIS, AutoCAD, Civil 3D, SCALGO, Revit, Rhino, Blender) och Flodens interna K50-modell i **SWEREF 99 18 00 (EPSG:3011)** och höjdsystem **RH 2000**.

Modulen använder enbart Flodens befintliga kärnberoenden (`stdlib`, `numpy`, `shapely`, `geopandas`, `pyogrio`, `pyproj`, `gemensamt`) utan extra tredjepartspaket och håller alla paket- och domängränser intakta.

---

## Koordinatsystem, höjdsystem och felhantering

- **Internt koordinatsystem:** Samtliga `K50Modell`-objekt, exporterade LandXML-ytor och 3D-mesher lagras i **SWEREF 99 18 00 (`EPSG:3011`)** med höjder i **RH 2000** och SI-enheter (`_m`, `_m2`, `_rh2000_m`).
- **Inga tysta CRS-antaganden:**
  - `importera_gpkg_till_k50` **kräver** explicit definierad CRS på varje GeoPackage-lager (inklusive kontroll mot odefinierat GPKG `srs_id` `0`/`-1`). Saknas CRS kastas `CadBimFel` (subklass av `ValueError`).
  - GeoPackage-lager i annat koordinatsystem (t.ex. `EPSG:3006` SWEREF 99 TM eller `EPSG:4326` WGS 84) reprojiceras automatiskt horisontellt till `EPSG:3011` via `pyproj` medan 3D Z-höjder i RH 2000 bevaras orörda.
  - För format utan standardiserad CRS-header (DXF och IFC) anges `kalla_epsg` (förval `3011`) samt valfritt geodetiskt projektnollpunktsoffset `(ursprung_e_m, ursprung_n_m, ursprung_z_m)` för lokala BIM-modeller.
- **Inga tysta datatapp:** Ej stödda DXF-entiteter och ej stödda IFC-representationer räknas explicit i `ohamtade_entiteter` respektive `ostodda_representationer` och rapporteras i `varningar`.

---

## Formatstöd

| Format | Import | Export | Stödda objekt / detaljer |
| --- | --- | --- | --- |
| **GeoPackage (`.gpkg`)** | `importera_gpkg_till_k50` | `exportera_k50_till_gpkg` | Flerlagers GPKG (`byggnader`, `markytor`, `brytlinjer`, `trad`) med 3D Z-koordinater, `byggnadshojd_m`, `z_bas_rh2000_m`, `takform`, `niva_rh2000_m`, `markslag`, automatisk reprojektion till EPSG:3011 och strikt CRS-kontroll. |
| **DXF ASCII (`.dxf` R12–2018)** | `importera_dxf_till_k50` | `exportera_k50_till_dxf` | Ren Python-parser/skrivare för `LWPOLYLINE` (inkl. sluten flagga, elevation `38` och thickness `39`), `POLYLINE`/`VERTEX` (2D & 3D), `LINE` (3D), `3DFACE` (triangel/fyrhörning) och `POINT`. Bevarar lagernamn och Z-höjder, skalar `$INSUNITS` till meter och ignorerar `BLOCKS`-definitioner. |
| **LandXML 1.2 (`.xml`)** | [`las_landxml_tin`](../src/lapp/landxml.py) | `exportera_landxml_tin` | Standard LandXML 1.2 med `<Units><Metric/>`, `<CoordinateSystem epsgCode="3011"/>`, `<Surfaces><Surface><Definition surfType="TIN"><Pnts>` + `<Faces>` (2 moturs trianglar per giltig cellkvadrat, hoppar över `NaN`-celler explicit) samt valfria `<Breaklines><Breakline><PntList3D>`. Direkt kompatibel med Flodens `las_landxml_tin`, Civil 3D och SCALGO. |
| **IFC STEP-SPF (`.ifc` ISO 10303-21)** | `importera_ifc_byggnader` | – | Ren Python STEP-parser: `IFCSIUNIT` (mm/cm/m → meter) och `IFCCONVERSIONBASEDUNIT`, rekursiv `IFCSITE`/`IFCBUILDING`/`IFCLOCALPLACEMENT` + `IFCAXIS2PLACEMENT3D` (3D-translation och rotation enligt `IfcBuildAxes`), `IFCEXTRUDEDAREASOLID` med `IFCRECTANGLEPROFILEDEF`, `IFCARBITRARYCLOSEDPROFILEDEF`, `IFCARBITRARYPROFILEDEFWITHVOIDS` och `IFCPOLYLINE`/`IFCCARTESIANPOINT`. |
| **3D-mesh (`.obj`, `.glb` glTF 2.0)** | `.glb`/`.gltf`, `.obj` och Rhino `.3dm`: `lapp.modell3d.importera_3d` (se nedan, även i webben) | `exportera_3d_obj`, `exportera_3d_glb` | Terräng-TIN + vattentätt extruderade byggnadsvolymer (inkl. konkava polygoner och slutna kvartersgårdar med hål). Centreras i `float64` kring `(ursprung_e_m, ursprung_n_m, ursprung_z_m)` före export för att helt undvika `float32`-koordinatjitter i Revit, Rhino och Blender. |

---

## Detaljerade 3D-modeller (Rhino `.3dm`, glTF `.glb`/`.gltf`, Wavefront `.obj`)

Modulen [`src/lapp/modell3d.py`](../src/lapp/modell3d.py) och verktyget
[`tools/importera_3d.py`](../tools/importera_3d.py) läser in en detaljerad 3D-modell (volymer, fasader, fönster,
trädkronor som mesh) och översätter den till Flodens 2,5D-geometri. Fönster, balkonger och andra detaljer har ingen
motsvarighet i beräkningen och tas bara med om man ger dem en roll. Resultatet är en `K50Modell` (byggnader och träd)
plus ett terrängraster; verktyget skriver en GeoPackage som läses in som andra CAD-filer (webben: *CAD / BIM*, import
till ritlager) och en GeoTIFF med terrängen.

| Steg | Vad som händer |
| --- | --- |
| Läsning | Varje mesh blir en del med lager, grupp och trianglar. OBJ: lagret är senaste `g` (eller `o` om filen saknar `g`), gruppen senaste `o`; polygoner trianguleras; uppaxeln väljs (`z`, förval, som Rhino och Floden, eller `y` som Blender och SketchUp), och Flodens egen OBJ-export bär origo i kommentarerna. En zip med exakt en modellfil (t.ex. `.gltf` med `.bin`) packas upp först (`packa_upp_3d_zip`). Rhino: lagrets fullständiga namn (`Förälder::Barn`), block (`InstanceReference`) med sina transformer, enheten skalas till meter; Extrusion och Brep bara om filen har sparade renderingsmesh. glTF: lagret är scenens rotnod, gruppen noden under den; Y upp vänds till Z upp med `(x, y, z) = (x, -z, y)` (samma som Flodens export och Rhinos glTF-export). Draco- och meshopt-komprimering avvisas. Det som inte är mesh (kurvor, punkter) räknas i rapporten. |
| Lagerroller | Obligatoriska: `byggnad`, `terrang`, `trad` eller `ignorera`, som glob-mönster mot lagernamnet eller någon av dess nivåer; första träffen gäller. Lager utan roll läses inte och redovisas. `--lista-lager` visar lagren med förslag utifrån namnet; förslagen används aldrig av sig själva. |
| Georeferens | Modellens origo `(E, N, Z)` i EPSG:3011 och RH 2000 anges med `--ursprung`, eller läses ur filen (Flodens glTF-export, `asset.extras`). Rotation stöds inte. Saknas den kan `--kontrollpunkter fil.gpkg[:lager] --z0 Z` skatta den horisontella förskjutningen genom att para modellens träd med inmätta punkter (närmaste granne, iterativt med median); avvikelserna står i rapporten. |
| Byggnader | Trianglarnas horisontella projektion slås ihop till fotavtryck (exakt, utan raster). Har ett hus bara väggar används ytan som väggarnas kanter sluter. Grupper vars fotavtryck överlappar till mer än hälften av det mindre (väggar och tak som separata mesh) blir ett hus; hus som bara delar vägg hålls isär. Takhöjden är högsta punkten (`--takhojd max`, förval) eller det ytviktade medlet av uppåtvända ytor (`medel`); basen är meshens lägsta punkt. Taket blir platt i Floden. |
| Terräng | Trianglarna interpoleras linjärt i cellmitt till ett raster (`--upplosning`, förval 0,5 m); celler utan triangel blir NaN och räknas. Överlappande trianglar ger den högsta ytan. |
| Träd | Krona och stam på samma plats blir ett träd (position i kronans mitt, krondiameter ur kronans utbredning, höjd från marken till toppen). Ett mesh bredare än 40 m (t.ex. alla stammar i ett) delas i sammanhängande delar som kopplas till kronan de står under. Marken tas ur terrängrastret om en terräng gavs, annars är den trädets lägsta punkt. |

Exempel (Joels modell Svärdsliljan, 2026-12-15):

```bash
PYTHONPATH=src python tools/importera_3d.py Svardsliljan_v5.3dm --lista-lager
PYTHONPATH=src python tools/importera_3d.py Svardsliljan_v5.3dm \
  --roll "01 Terräng=terrang" --roll "02 Byggnader=byggnad" --roll "23 Takytor=byggnad" \
  --roll "16 Ericsson volymer=byggnad" --roll "17 Ericsson tak=byggnad" \
  --roll "08 *kronor=trad" --roll "09 Stammar*=trad" \
  --kontrollpunkter Tradtyper_v4.gpkg --z0 0 --ut ut/svardsliljan.gpkg --terrang-ut ut/terrang.tif
```

`.3dm` kräver `pip install -e '.[rhino]'` (paketet `rhino3dm`); glTF läses med ren Python och numpy.

### I webben

Panelen *CAD / BIM / 3D* i Steg 2 har avsnittet *3D-modell* (`webb/src/flode/cadbim3d.ts`, `src/webb/modell3d_api.py`):

1. *Välj 3D-modell* (`.3dm`, `.glb`, `.gltf`, `.obj` eller `.zip`). Filen skickas rå, inte base64, till
   `POST /api/projekt/<id>/cad/3d/las?filnamn=…` och får vara upp till 300 MB (`FLODEN_MAX_3D_IMPORT_MB`; andra anrop
   har kvar 25 MB). Servern sparar den under cachemappen (`import3d/`, ett dygn) och listar lagren med antal trianglar.
2. Varje lager får en roll i en lista. Rollerna är förifyllda efter lagrets namn och ska granskas; lager utan förslag
   blir *Ignorera*. Rollen gäller exakt det lagret (namnet tolkas inte som glob-mönster), och ett underlager med egen
   roll går före förälderns.
3. Läget: från filen (när den har georeferens), angivet origo (E, N, Z), eller skattat ur kontrollpunkter (GeoPackage
   eller GeoJSON, t.ex. inmätta träd, och ett uttryckligt Z). Inställningar: takhöjd, terrängens cellstorlek, minsta
   fotavtryck och, för OBJ, uppaxeln.
4. *Importera till ritlagret* (`POST .../cad/3d/importera`) ger samma svar som CAD/BIM-importen: husen läggs i
   förslagets ritlager med sin höjd. Träd och terräng läggs inte i ritlagret; de hämtas som GeoPackage och GeoTIFF
   (`GET .../cad/3d/<uppladdning>/modell.gpkg|terrang.tif`). Origo, kontrollpunkternas avvikelser, terrängens
   storlek och alla varningar visas.
5. *Terrängen i förslaget* (efter en import med terräng): *Jämför med befintlig mark* gör terrängen klar för förslaget
   (`POST .../cad/3d/<uppladdning>/terrang`: omsampling till cellstorleken, hål under hus fylls, ytans kant blir en
   polygon) och visar höjdskillnaden mot projektets mark strax innanför kanten. Ligger medianen mer än 10 cm fel
   föreslås en Z-justering. *Lägg in terrängen i förslaget* lägger ytan i lagret *Mark* med egenskapen `terrang`
   (K9 `markhojd.terrang`, se `docs/DATAKONTRAKT.md`). Skarvens bredd (förval 10 m) är en jämn övergång innanför
   ytans kant från befintlig mark till terrängen, så att ingen kant eller inget dike fångar vatten. Befintliga hus står
   kvar. Skarvkontrollens *Jämna ut skarven* prövar en bredare skarv (20, 40 m) eller ett utlopp.

Anropen kräver rollen *utredare* (hämtningen *läsare*) när inloggningen är på, och tar en plats för tunga beräkningar.

**Begränsningar.** Ingen rotation i georeferensen och ingen höjdskattning ur kontrollpunkter. Tak blir platta
(lutande tak, takkupor och balkonger syns inte i beräkningen). Markytor (asfalt, gräs) och vägar har ännu ingen roll.
Träden används inte i beräkningen förrän de läses in som underlag på annat sätt. Terrängen följer marken i
3D-förhandsvisningen av förslaget (rastret visas inte där); beräkningen använder rastret. En skarv hjälper inte mot
fel Z i modellen: en yta som ligger 20 cm fel dämmer fortfarande där marken är flack, så jämför först och justera Z.

---

## Axelkonventioner och georeferens vid 3D-export

Stora koordinatvärden i SWEREF 99 (`N ≈ 6 580 000 m`) ger ungefär `0,5 m` kvantiseringsfel i `float32` (som används i glTF/WebGL och många 3D-program). Därför subtraheras alltid `(ursprung_e_m, ursprung_n_m, ursprung_z_m)` i `float64` innan `float32`-bufferter skrivs:

- **Wavefront `.obj`** (Z-upp, högerhänt):
  - `(x, y, z) = (E - ursprung_e_m, N - ursprung_n_m, Z_RH2000 - ursprung_z_m)`
  - Georeferensen skrivs i kommentarhuvudet: `# CRS: EPSG:3011`, `# Hojdsystem: RH 2000`, `# Ursprung_EPSG3011_E_m`, `# Ursprung_EPSG3011_N_m`, `# Ursprung_RH2000_Z_m`.
- **Binär glTF 2.0 `.glb`** (Y-upp, högerhänt enligt glTF 2.0 §3.4):
  - `(x_glTF, y_glTF, z_glTF) = (E - ursprung_e_m, Z_RH2000 - ursprung_z_m, -(N - ursprung_n_m))`
  - Transformationen har determinant `+1` och bevarar högerhänt orientering och moturs framsidor.
  - Exakt georeferens lagras i `asset.extras` (`crs`, `crs_namn`, `epsg`, `hojdsystem`, `ursprung_e_m`, `ursprung_n_m`, `ursprung_z_m`, `axlar`).
  - Binärfilen följer glTF 2.0: 12-bytes header (`0x46546C67`, version `2`), 4-bytes-justerad JSON-chunk (paddad med `0x20`) och 4-bytes-justerad BIN-chunk (paddad med `0x00`).

---

## Begränsningar

- **DXF:** Endast **ASCII DXF (R12–2018)** stöds; binär DXF avvisas med `CadBimFel`. Cirkelbågar (`bulge` gruppkod `42` på `LWPOLYLINE`) linjäriseras till kordor med varning. Entiteter utanför `LWPOLYLINE`, `POLYLINE`/`VERTEX`, `LINE`, `3DFACE` och `POINT` (t.ex. `SPLINE`, `CIRCLE`, `HATCH`, `INSERT`-blockinstanser) räknas i `ohamtade_entiteter` och hoppas över.
- **IFC:** Endast **STEP-SPF (ISO 10303-21)** och extruderade volymer (`IFCEXTRUDEDAREASOLID`) med polygon- eller rektangelprofiler stöds i denna version. Facetterade eller booleska representationer (`IFCFACETEDBREP`, `IFCTRIANGULATEDFACESET`, `IFCBOOLEANCLIPPINGRESULT`) och `IFCMAPPEDITEM` rapporteras explicit i `ostodda_representationer` och `varningar`. Lutande extruderingar projiceras till konvext 2D-fotavtryck med varning.
- **LandXML:** Rasterexporten triangulerar cellkvadrater där samtliga fyra hörn är ändliga (`NaN`-celler hoppas över). Befintliga brytlinjer skrivs som `<Breaklines>` men om-triangulerar inte TIN-nätet (ingen constrained Delaunay i v1).
- **K50-ritlager:** `K50Modell.till_k50_ritlager_dict()` översätter byggnader, markytor och brytlinjer till [`floden-ritlager/v1`](DATAKONTRAKT.md); träd (`K50Trad`) lagras separat eftersom K50:s `punkt`-roll är reserverad.

---

## Exempel i Python

```python
from pathlib import Path
import numpy as np
from shapely.geometry import LineString, Polygon

from lapp.cad_bim import (
    K50Brytlinje,
    K50Byggnad,
    K50Modell,
    exportera_3d_glb,
    exportera_k50_till_dxf,
    exportera_k50_till_gpkg,
    exportera_landxml_tin,
    importera_dxf_till_k50,
    importera_gpkg_till_k50,
    importera_ifc_byggnader,
)
from lapp.landxml import las_landxml_tin

# 1. GeoPackage med automatisk reprojektion EPSG:3006 -> EPSG:3011
hus = K50Byggnad(
    objekt_id="kvarter_a",
    fotavtryck=Polygon([
        (150100.0, 6580200.0),
        (150120.0, 6580200.0),
        (150120.0, 6580212.0),
        (150100.0, 6580212.0),
    ]),
    byggnadshojd_m=15.0,
    z_bas_rh2000_m=12.5,
    takform="sadeltak",
)
modell = K50Modell(byggnader=(hus,))
exportera_k50_till_gpkg(modell, Path("ut/forslag_3006.gpkg"), crs="EPSG:3006")
inlast = importera_gpkg_till_k50(Path("ut/forslag_3006.gpkg"))  # -> EPSG:3011

# 2. DXF export & import med Z-bevarande
exportera_k50_till_dxf(inlast, Path("ut/forslag.dxf"))
dxf_res = importera_dxf_till_k50(Path("ut/forslag.dxf"))

# 3. LandXML 1.2 TIN-export -> läsbar av Flodens egen inläsare
hojd_m = np.full((10, 10), 12.5, dtype=np.float32)
transform = (1.0, 0.0, 150095.0, 0.0, -1.0, 6580218.0)  # (dx, 0, x_min, 0, -dy, y_max)
exportera_landxml_tin(hojd_m, transform, Path("ut/mark.xml"))
tin = las_landxml_tin(Path("ut/mark.xml"))

# 4. IFC STEP-SPF byggnadsimport med lokal georeferens
ifc_res = importera_ifc_byggnader(
    Path("indata/byggnad.ifc"),
    ursprung_e_m=150100.0,
    ursprung_n_m=6580200.0,
    ursprung_z_m=12.5,
)

# 5. Binär glTF 2.0 (.glb) för Revit/Rhino/Blender utan float32-jitter
exportera_3d_glb(
    Path("ut/forslag.glb"),
    hojd_raster_m=hojd_m,
    transform=transform,
    byggnader=inlast.byggnader,
)
```

Se även [`tests/lapp/test_cad_bim.py`](../tests/lapp/test_cad_bim.py) för samtliga geometriska verifieringsfall, [`docs/DATAKONTRAKT.md`](DATAKONTRAKT.md) för K50-specifikationen, [`docs/DATA.md`](DATA.md) för indata och [`docs/WEBB3D.md`](WEBB3D.md) för 3D-vyn i webben.
