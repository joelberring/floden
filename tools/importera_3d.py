"""Importerar en detaljerad 3D-modell (Rhino .3dm, glTF .glb/.gltf, OBJ, zip) till K50 i EPSG:3011.

Byggnader blir fotavtryck med takhöjd, terrängen ett höjdraster och träden punkter med höjd och
krondiameter (`src/lapp/modell3d.py`, docs/CAD-BIM.md). Resultatet skrivs som GeoPackage, som
sedan läses in i Floden som andra CAD-filer (webben: CAD / BIM, import till ritlager).

Steg 1, se lagren och förslag på roller:

    PYTHONPATH=src python tools/importera_3d.py MODELL.3dm --lista-lager

Steg 2, importera med uttryckliga roller och origo (E N Z i EPSG:3011 / RH 2000):

    PYTHONPATH=src python tools/importera_3d.py MODELL.3dm \\
        --roll "02 Byggnader=byggnad" --roll "23 Takytor=byggnad" \\
        --roll "01 Terräng=terrang" --roll "08 *kronor=trad" --roll "09 Stammar*=trad" \\
        --ursprung 150500 6575957 0 --ut ut/modell.gpkg --terrang-ut ut/terrang.tif

Saknar filen georeferens kan förskjutningen skattas ur kontrollpunkter i en GeoPackage (t.ex.
inmätta träd) i stället för `--ursprung`: `--kontrollpunkter trad.gpkg[:lager] --z0 0`. Då paras
modellens träd ihop med punkterna och avvikelserna skrivs i rapporten; bedöm dem innan du går
vidare.
OBJ-filer från Blender eller SketchUp har oftast Y upp: lägg till `--upp y`. En zip med exakt en
modellfil (t.ex. `.gltf` med `.bin`) packas upp först. Samma import finns i webben (CAD / BIM / 3D).
`.3dm` kräver `pip install -e '.[rhino]'`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _kontrollpunkter(spec: str) -> tuple[object, str]:
    import geopandas as gpd  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    import pyogrio  # noqa: PLC0415

    sokvag, _, lager = spec.partition(":")
    if not lager:
        lager = str(pyogrio.list_layers(sokvag)[0][0])
    df = gpd.read_file(sokvag, layer=lager)
    if df.crs is None or df.crs.to_epsg() != 3011:
        df = df.to_crs(3011)
    pts = df.geometry.representative_point()
    return np.c_[pts.x.to_numpy(), pts.y.to_numpy()], lager


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("fil", type=Path, help=".3dm, .glb, .gltf, .obj eller .zip")
    p.add_argument("--upp", choices=("z", "y"), default="z", help="uppaxel i en OBJ-fil")
    p.add_argument("--lista-lager", action="store_true", help="visa lager och förslag på roller")
    p.add_argument(
        "--roll",
        action="append",
        default=[],
        metavar="MÖNSTER=ROLL",
        help="lagerroll (byggnad, terrang, trad, ignorera); glob-mönster, första träffen gäller",
    )
    p.add_argument("--ursprung", nargs=3, type=float, metavar=("E", "N", "Z"))
    p.add_argument("--kontrollpunkter", metavar="GPKG[:LAGER]")
    p.add_argument("--z0", type=float, help="höjdförskjutning (m) när läget skattas")
    p.add_argument("--takhojd", choices=("max", "medel"), default="max")
    p.add_argument("--upplosning", type=float, default=0.5, help="terrängrastrets cellstorlek (m)")
    p.add_argument("--min-area", type=float, default=2.0, help="minsta fotavtryck (m²)")
    p.add_argument("--ut", type=Path, help="GeoPackage med byggnader och träd")
    p.add_argument("--terrang-ut", type=Path, help="GeoTIFF med terrängen")
    p.add_argument("--rapport", type=Path, help="redovisning som JSON (annars till stdout)")
    a = p.parse_args(argv)

    import tempfile  # noqa: PLC0415

    from lapp.cad_bim import CadBimFel, exportera_k50_till_gpkg  # noqa: PLC0415
    from lapp.modell3d import (  # noqa: PLC0415
        Georeferens,
        foresla_lagerroller,
        importera_3d,
        las_3d,
        packa_upp_3d_zip,
        skatta_forskjutning,
        skriv_terrang_geotiff,
        tolka_lagerroller,
    )

    tmp = tempfile.TemporaryDirectory(prefix="floden-3d-")
    try:
        if a.fil.suffix.lower() == ".zip":
            a.fil = packa_upp_3d_zip(a.fil, tmp.name)
        if a.lista_lager:
            last = las_3d(a.fil, roller=[("*", "ignorera")])
            forslag = foresla_lagerroller(last.lagernamn)
            print(f"{a.fil.name}: {last.filtyp}, enhet {last.enhet}")
            if last.georeferens is not None:
                g = last.georeferens
                print(f"Georeferens i filen: {g.ursprung_e_m} {g.ursprung_n_m} {g.ursprung_z_m}")
            else:
                print("Ingen georeferens i filen: ange --ursprung eller --kontrollpunkter.")
            print(f"{'trianglar':>10}  {'förslag':<9} lager")
            for lager in last.lagernamn:
                print(f"{last.lager[lager]:>10}  {forslag[lager] or '-':<9} {lager}")
            if last.ej_mesh:
                print("Inte mesh (läses inte):", dict(sorted(last.ej_mesh.items())))
            roller = [f'--roll "{k}={v}"' for k, v in forslag.items() if v and v != "ignorera"]
            if roller:
                print("\nFörslag (granska innan du kör):\n  " + " \\\n  ".join(roller))
            return 0

        if not a.roll:
            p.error("ange minst en --roll (se --lista-lager)")
        regler = tolka_lagerroller(a.roll)
        if a.ursprung and a.kontrollpunkter:
            p.error("ange antingen --ursprung eller --kontrollpunkter")
        skattning = None
        last = las_3d(a.fil, roller=regler, obj_upp=a.upp)
        if a.ursprung:
            geo = Georeferens(*a.ursprung)
        elif a.kontrollpunkter:
            if a.z0 is None:
                p.error("--kontrollpunkter kräver --z0 (höjden skattas inte)")
            lokal = importera_3d(last, lagerroller=regler, georeferens=Georeferens(0.0, 0.0, 0.0))
            if not lokal.modell.trad:
                p.error("modellen har inga träd att para med kontrollpunkterna (roll 'trad')")
            import numpy as np  # noqa: PLC0415

            modell_xy = np.array([[t.position.x, t.position.y] for t in lokal.modell.trad])
            karta_xy, lager = _kontrollpunkter(a.kontrollpunkter)
            skattning = skatta_forskjutning(modell_xy, karta_xy)
            kalla = f"skattad ur {Path(a.kontrollpunkter.split(':')[0]).name}:{lager}"
            geo = Georeferens(skattning.dx_m, skattning.dy_m, a.z0, kalla=kalla)
        else:
            geo = None
        res = importera_3d(
            last,
            lagerroller=regler,
            georeferens=geo,
            takhojd=a.takhojd,
            terrang_upplosning_m=a.upplosning,
            min_byggnadsarea_m2=a.min_area,
        )
        rapport = res.rapport()
        if skattning is not None:
            rapport["forskjutningsskattning"] = skattning.som_dict()
        if a.ut:
            a.ut.parent.mkdir(parents=True, exist_ok=True)
            if a.ut.exists():
                a.ut.unlink()
            exportera_k50_till_gpkg(res.modell, a.ut)
            rapport["gpkg"] = str(a.ut)
        if a.terrang_ut:
            if res.terrang is None:
                p.error("--terrang-ut kräver ett lager med rollen 'terrang'")
            a.terrang_ut.parent.mkdir(parents=True, exist_ok=True)
            skriv_terrang_geotiff(res.terrang, a.terrang_ut)
            rapport["terrang_geotiff"] = str(a.terrang_ut)
    except CadBimFel as exc:
        print(f"Fel: {exc}", file=sys.stderr)
        return 2
    finally:
        tmp.cleanup()

    text = json.dumps(rapport, ensure_ascii=False, indent=2)
    if a.rapport:
        a.rapport.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
