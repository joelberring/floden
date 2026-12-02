"""Kommandoradsgränssnitt för Floden (skyfallsmodellen)."""

from __future__ import annotations

import argparse
import csv
import json
import math
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from data_inlasning.lantmateriet import PunktMoln, las_las_punktmoln
from data_inlasning.lasclip import las_laser_punktmoln
from dynamik.handelsestyrd import kor_dynamik_handelsestyrd
from dynamik.nodmodell import DynamikFel, DynamikResultat, skriv_dynamik_resultat_k6
from dynamik.risk import berakna_kumulativ_oversvamningsrisk
from gemensamt.hash import sha256_fil
from gemensamt.manifest import FilPost, las_manifest, skriv_manifest
from gemensamt.regn import (
    IDF_DAHLSTROM_2010,
    IDF_KALLOR,
    STANDARD_CDS_TOPPFAKTOR,
    STANDARD_TIDSSTEG_MIN,
    STANDARD_VARAKTIGHET_MIN,
    IdfKalla,
    RegnFel,
    RegnSerieK4,
    las_regn_k4_csv,
    lista_regnforval,
    skapa_regn_fran_idf_kalla,
    skapa_regn_fran_spec,
    skriv_regn_k4_csv,
)
from mark_forluster.koppling import ForlustKopplingResultat, berakna_effektivt_regn_k5
from mark_forluster.parametrar import ForlustFel
from markmodell.brytlinjer import Brytlinje, BrytlinjeFel
from markmodell.byggnadskallor import las_byggnadskalla
from markmodell.byggnadsregister import ByggnadsKandidat, ByggnadsregisterFel
from markmodell.dwg import MarkslagsYta, las_baskarta_dwg
from markmodell.grundkarta import GrundkartaFel, interpolera_med_brytlinjer, las_baskarta_dxf
from markmodell.hinder_oppningar import (
    BYGGNAD,
    OKANT,
    Byggnad,
    HinderOppningFel,
    Oppning,
    brann_in_byggnader,
)
from markmodell.interpolering import InterpoleringFel
from markmodell.k1_skrivare import K1SkrivFel
from markmodell.k1_skrivare import skriv_geotiff as skriv_k1_geotiff
from markmodell.lagerprofil import Lagerprofil, hitta_lagerprofil
from markmodell.markslagskallor import belagd_mask_for_ruta
from markmodell.ortofoto import (
    OrtofotoFel,
    klassificera_ortofoto,
    kombinera_ortofoto_med_markmodell,
)
from markmodell.pipeline import PipelineFel, bygg_markmodell_ruta
from markmodell.recept import KallPost
from markmodell.rutnat import Ruta, RutnatFel
from sankgraf.hierarki import bygg_sankgraf
from sankgraf.persistens import filtrera_persistens
from sankgraf.typer import (
    SankGrafFel,
    las_brytlinjer_fran_gpkg,
    las_oppningar_fran_gpkg,
    skriv_sankgraf_k2,
)
from testsvit.ea_fall import EaBenchmarkFel, kor_alla_ea_testfall
from testsvit.k1_io import K1FormatFel, las_geotiff
from testsvit.korare import TestsvitFel, hitta_testfall, kor_testsvit
from tvad.hybrid import kor_hybrid_2d_graf
from tvad.kalltermer import Avtappning, Kalltermer
from tvad.lokal_troghet import TvadFel, TvadResultat, kor_2d_lokal_troghet, skriv_tvad_resultat_k6


def _las_laser_csv(
    sokvag: Path,
) -> tuple[
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.int32] | None,
]:
    """Läser laserpunktmoln från CSV (`e_m,n_m,z_m[,klass]` eller `e,n,z[,klass]`)."""
    if not sokvag.is_file():
        raise PipelineFel(f"Laser-CSV hittades inte: {sokvag}")

    with sokvag.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise PipelineFel(f"Laser-CSV {sokvag} saknar kolumnrubriker.")
        falt = [f.strip() for f in reader.fieldnames]
        reader.fieldnames = falt

        if {"e_m", "n_m", "z_m"}.issubset(falt):
            e_kol, n_kol, z_kol = "e_m", "n_m", "z_m"
        elif {"e", "n", "z"}.issubset(falt):
            e_kol, n_kol, z_kol = "e", "n", "z"
        else:
            raise PipelineFel(
                f"Laser-CSV {sokvag} måste ha kolumner 'e_m,n_m,z_m' eller 'e,n,z', fick {falt}."
            )

        har_klass = "klass" in falt
        e_lista: list[float] = []
        n_lista: list[float] = []
        z_lista: list[float] = []
        k_lista: list[int] = []

        for rad_nr, row in enumerate(reader, start=2):
            try:
                e_val = float(row[e_kol])
                n_val = float(row[n_kol])
                z_val = float(row[z_kol])
                if har_klass:
                    k_val = int(float(row["klass"]))
                    k_lista.append(k_val)
            except (TypeError, ValueError) as exc:
                raise PipelineFel(f"Ogiltigt tal på rad {rad_nr} i {sokvag}: {row}") from exc
            if not (math.isfinite(e_val) and math.isfinite(n_val) and math.isfinite(z_val)):
                raise PipelineFel(f"Icke-ändlig koordinat på rad {rad_nr} i {sokvag}.")
            e_lista.append(e_val)
            n_lista.append(n_val)
            z_lista.append(z_val)

    if not e_lista:
        raise PipelineFel(f"Laser-CSV {sokvag} innehåller inga punkter.")

    pe = np.asarray(e_lista, dtype=np.float64)
    pn = np.asarray(n_lista, dtype=np.float64)
    pz = np.asarray(z_lista, dtype=np.float64)
    klasser = np.asarray(k_lista, dtype=np.int32) if har_klass else None
    return pe, pn, pz, klasser


def _las_laser_las(sokvag: Path, epsg: int) -> PunktMoln:
    """Läser LAS direkt eller LAZ via lasclip (ingen klippning) som punktmoln i EPSG:3011."""
    if sokvag.suffix.lower() == ".laz":
        stor = 1.0e9
        return las_laser_punktmoln(sokvag, (-stor, -stor, stor, stor), kall_epsg=epsg)
    return las_las_punktmoln(sokvag, kall_epsg=epsg)


def _las_ortofoto_rgb(sokvag: Path, form_rc: tuple[int, int]) -> NDArray[np.uint8]:
    """Läser ortofoto (PNG/TIFF) som RGB-uint8 och skalar vid behov till `form_rc`."""
    if not sokvag.is_file():
        raise OrtofotoFel(f"Ortofotofil hittades inte: {sokvag}")
    rader, kolumner = form_rc
    with Image.open(sokvag) as img:
        rgb = img.convert("RGB")
        if rgb.size != (kolumner, rader):
            rgb = rgb.resize((kolumner, rader), Image.Resampling.BILINEAR)
        return np.asarray(rgb, dtype=np.uint8)


def _kor_markmodell_kommando(args: argparse.Namespace) -> int:
    try:
        if args.grund_tif is None and args.laser_csv is None and args.laser_las is None:
            raise PipelineFel(
                "Ange minst en höjdkälla: --grund-tif, --laser-csv eller --laser-las."
            )
        if not math.isfinite(args.upplosning_m) or args.upplosning_m <= 0.0:
            raise PipelineFel(f"upplosning_m måste vara > 0, fick {args.upplosning_m}.")

        extra_kallor: list[KallPost] = []
        grund_z: NDArray[np.float32] | None = None
        ruta: Ruta | None = None

        if args.grund_tif is not None:
            grund_fil = Path(args.grund_tif)
            grund_raw, geo = las_geotiff(grund_fil)
            if geo.hojd != geo.bredd:
                raise PipelineFel(
                    f"Grund-GeoTIFF måste vara kvadratisk för Ruta, fick {geo.hojd}x{geo.bredd}."
                )
            if not math.isclose(geo.pixelstorlek_x, geo.pixelstorlek_y, rel_tol=0.0, abs_tol=1e-9):
                raise PipelineFel(
                    "Grund-GeoTIFF måste ha kvadratiska pixlar, fick "
                    f"{geo.pixelstorlek_x}x{geo.pixelstorlek_y}."
                )
            grund_z = np.asarray(grund_raw, dtype=np.float32)
            ruta = Ruta(
                e_min_m=geo.x_min,
                n_min_m=geo.y_min,
                storlek_m=geo.bredd * geo.pixelstorlek_x,
                overlapp_m=0.0,
                upplosning_m=geo.pixelstorlek_x,
            )
            extra_kallor.append(
                KallPost(
                    roll="grund_tif",
                    kalla=grund_fil.name,
                    sha256=sha256_fil(grund_fil),
                )
            )

        pe: NDArray[np.float64] | None = None
        pn: NDArray[np.float64] | None = None
        pz: NDArray[np.float64] | None = None
        klasser: NDArray[np.int32] | None = None

        laser_moln: PunktMoln | None = None
        if args.laser_csv is not None and args.laser_las is not None:
            raise PipelineFel("Ange antingen --laser-csv eller --laser-las, inte båda.")
        if args.laser_las is not None:
            las_fil = Path(args.laser_las)
            laser_moln = _las_laser_las(las_fil, args.laser_epsg)
            pe, pn, pz = laser_moln.e_m, laser_moln.n_m, laser_moln.z_rh2000
            klasser = laser_moln.klass.astype(np.int32)
            extra_kallor.append(
                KallPost(roll="laser_las", kalla=las_fil.name, sha256=sha256_fil(las_fil))
            )
        if args.laser_csv is not None:
            laser_fil = Path(args.laser_csv)
            pe, pn, pz, klasser = _las_laser_csv(laser_fil)
            extra_kallor.append(
                KallPost(
                    roll="laser_csv",
                    kalla=laser_fil.name,
                    sha256=sha256_fil(laser_fil),
                )
            )
        if pe is not None and pn is not None and ruta is None:
            uppl = float(args.upplosning_m)
            e_lo = float(np.min(pe))
            e_hi = float(np.max(pe))
            n_lo = float(np.min(pn))
            n_hi = float(np.max(pn))
            e_min = math.floor(e_lo / uppl) * uppl
            n_min = math.floor(n_lo / uppl) * uppl
            n_kol = math.floor((e_hi - e_min) / uppl) + 1
            n_rad = math.floor((n_hi - n_min) / uppl) + 1
            n_celler = max(4, n_kol, n_rad)
            ruta = Ruta(
                e_min_m=e_min,
                n_min_m=n_min,
                storlek_m=n_celler * uppl,
                overlapp_m=0.0,
                upplosning_m=uppl,
            )

        assert ruta is not None

        brytlinjer: tuple[Brytlinje, ...] = ()
        byggnader: tuple[Byggnad, ...] = ()
        oppningar: tuple[Oppning, ...] = ()
        dxf_varningar: list[str] = []

        markslagsytor: tuple[MarkslagsYta, ...] = ()
        lagerprofil: Lagerprofil | None = None
        if args.dxf is not None and args.dwg is not None:
            raise PipelineFel("Ange antingen --dxf eller --dwg, inte båda.")
        if args.dwg is not None:
            from gemensamt.konfig import las_konfig

            try:
                konfig: dict[str, Any] | None = las_konfig()
            except Exception:  # config.toml saknas utanför repot: använd repots profil
                konfig = None
            lagerprofil = hitta_lagerprofil(args.lagerprofil, konfig)
            dwg_fil = Path(args.dwg)
            dwg_res = las_baskarta_dwg(dwg_fil, lagerprofil=lagerprofil)
            baskarta = dwg_res.baskarta
            markslagsytor = dwg_res.markslagsytor
            brytlinjer = baskarta.brytlinjer
            byggnader = baskarta.byggnader
            oppningar = baskarta.oppningar
            dxf_varningar = list(baskarta.varningar)
            extra_kallor.append(
                KallPost(roll="baskarta_dwg", kalla=dwg_fil.name, sha256=sha256_fil(dwg_fil))
            )
        if args.dxf is not None:
            dxf_fil = Path(args.dxf)
            baskarta = las_baskarta_dxf(dxf_fil)
            brytlinjer = baskarta.brytlinjer
            byggnader = baskarta.byggnader
            oppningar = baskarta.oppningar
            dxf_varningar = list(baskarta.varningar)
            extra_kallor.append(
                KallPost(
                    roll="baskarta_dxf",
                    kalla=dxf_fil.name,
                    sha256=sha256_fil(dxf_fil),
                )
            )

        byggnadskandidater: tuple[ByggnadsKandidat, ...] = ()
        if args.byggnader is not None:
            bygg_fil = Path(args.byggnader)
            bygg_res = las_byggnadskalla(
                bygg_fil, lager=args.byggnader_lager, fran_epsg=args.byggnader_epsg
            )
            byggnadskandidater = bygg_res.kandidater
            dxf_varningar.extend(bygg_res.varningar)
            extra_kallor.append(
                KallPost(roll="byggnadskalla", kalla=bygg_fil.name, sha256=bygg_res.sha256)
            )

        avstand_karta: NDArray[np.float32] | None = None
        anvand_barriar_idw = bool(
            args.barriar_idw
            and pe is not None
            and pn is not None
            and pz is not None
            and len(brytlinjer) > 0
        )
        if anvand_barriar_idw:
            assert pe is not None and pn is not None and pz is not None
            barriar_res = interpolera_med_brytlinjer(
                pe,
                pn,
                pz,
                ruta,
                brytlinjer,
                klasser=klasser,
            )
            if grund_z is None:
                grund_z = barriar_res.mark_z
            avstand_karta = barriar_res.avstand_m
            if barriar_res.antal_blockerade_celler > 0:
                dxf_varningar.append(
                    f"{barriar_res.antal_blockerade_celler} celler saknade oskuren "
                    "markpunkt vid barriär-IDW."
                )

        markslag_grund: NDArray[np.uint8] | None = None
        ortofoto_bild: NDArray[np.uint8] | None = None
        ortofoto_slag: NDArray[np.uint8] | None = None
        ortofoto_konf: NDArray[np.float32] | None = None
        belagd_mask: NDArray[np.bool_] | None = None
        belagd_inst: dict[str, float] | None = None
        if args.belagd_yta:
            if laser_moln is None or laser_moln.intensitet is None:
                raise PipelineFel("--belagd-yta kräver --laser-las med intensitet.")
            belagd_mask, belagd_res = belagd_mask_for_ruta(laser_moln, ruta)
            belagd_inst = belagd_res.installningar
            if belagd_res.skal is not None:
                dxf_varningar.append(f"Ingen belagd yta ur laser: {belagd_res.skal}.")
        # K1 v2-tillägget markslag_kalla.tif skrivs när fler källor än ortofotot används
        flerkalla = args.dwg is not None or belagd_mask is not None
        if args.ortofoto is not None:
            ortofoto_fil = Path(args.ortofoto)
            ortofoto_bild = _las_ortofoto_rgb(ortofoto_fil, ruta.form_rc)
            if flerkalla:
                _, bygg_slag = brann_in_byggnader(
                    np.zeros(ruta.form_rc, dtype=np.float32),
                    np.zeros(ruta.form_rc, dtype=np.uint8),
                    ruta,
                    byggnader,
                )
                kl = klassificera_ortofoto(ortofoto_bild, byggnad_mask=(bygg_slag == BYGGNAD))
                ortofoto_slag, ortofoto_konf = kl.markslag, kl.konfidens
            else:
                markslag_grund = np.full(ruta.form_rc, OKANT, dtype=np.uint8)
            extra_kallor.append(
                KallPost(
                    roll="ortofoto",
                    kalla=ortofoto_fil.name,
                    sha256=sha256_fil(ortofoto_fil),
                )
            )

        mal_ut = Path(args.ut)
        mal_ut.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory() as tmp_dir:
            res = bygg_markmodell_ruta(
                ruta,
                tmp_dir,
                grund_z=grund_z,
                mark_punkter_e=pe,
                mark_punkter_n=pn,
                mark_punkter_z=pz,
                laser_klasser=klasser,
                brytlinjer=brytlinjer,
                byggnader=byggnader,
                oppningar=oppningar,
                byggnadskandidater=byggnadskandidater,
                markslag_grund=markslag_grund,
                markslagsytor=markslagsytor,
                belagd_yta_mask=belagd_mask,
                belagd_installningar=belagd_inst,
                ortofoto_markslag=ortofoto_slag,
                ortofoto_konfidens=ortofoto_konf,
                lagerprofil=lagerprofil,
                avstand_till_punkt_m=avstand_karta,
                extra_kallor=extra_kallor,
            )

            slut_markslag = res.markslag
            slut_osakerhet = res.osakerhet_z

            if ortofoto_bild is not None and flerkalla:
                # markslag avgjordes av prioritetsordningen; ortofotots skuggtillägg på osäkerheten
                kl_o = klassificera_ortofoto(ortofoto_bild, byggnad_mask=(res.markslag == BYGGNAD))
                _, slut_osakerhet = kombinera_ortofoto_med_markmodell(
                    res.markslag, res.osakerhet_z, kl_o
                )
                skriv_k1_geotiff(
                    res.katalog / "osakerhet.tif", slut_osakerhet, ruta, nodata=-9999.0
                )
            elif ortofoto_bild is not None:
                klassning = klassificera_ortofoto(
                    ortofoto_bild,
                    byggnad_mask=(res.markslag == BYGGNAD),
                )
                slut_markslag, slut_osakerhet = kombinera_ortofoto_med_markmodell(
                    res.markslag,
                    res.osakerhet_z,
                    klassning,
                )
                skriv_k1_geotiff(
                    res.katalog / "markslag.tif",
                    slut_markslag,
                    ruta,
                    nodata=0,
                )
                skriv_k1_geotiff(
                    res.katalog / "osakerhet.tif",
                    slut_osakerhet,
                    ruta,
                    nodata=-9999.0,
                )

            manifest = las_manifest(res.katalog / "run.json")
            manifest.parametrar["ruta_id"] = args.ruta_id
            manifest.parametrar["barriar_idw"] = anvand_barriar_idw
            manifest.parametrar["ortofoto"] = ortofoto_bild is not None
            if dxf_varningar:
                manifest.varningar.extend(dxf_varningar)
            manifest.matvarden["osakerhet_medel_m"] = round(float(np.mean(slut_osakerhet)), 4)
            manifest.matvarden["osakerhet_max_m"] = round(float(np.max(slut_osakerhet)), 4)
            manifest.utdata = [
                FilPost(
                    roll=post.roll,
                    fil=post.fil,
                    sha256=sha256_fil(res.katalog / post.fil),
                )
                for post in manifest.utdata
            ]
            skriv_manifest(manifest, res.katalog / "run.json")

            slut_filer: dict[str, Path] = {}
            for roll, kalla in res.filer.items():
                mal_fil = mal_ut / kalla.name
                shutil.move(str(kalla), str(mal_fil))
                slut_filer[roll] = mal_fil

        varningar = [*res.varningar, *dxf_varningar]
        rader, kolumner = ruta.form_rc
        osak_medel = float(np.mean(slut_osakerhet))
        osak_max = float(np.max(slut_osakerhet))

        payload: dict[str, Any] = {
            "ruta_id": args.ruta_id,
            "ruta_namn": ruta.namn,
            "katalog": str(mal_ut),
            "form_rc": [rader, kolumner],
            "upplosning_m": float(ruta.upplosning_m),
            "barriar_idw": anvand_barriar_idw,
            "ortofoto": ortofoto_bild is not None,
            "antal_brytlinjer": len(brytlinjer),
            "antal_byggnader": len(byggnader),
            "antal_oppningar": len(oppningar),
            "osakerhet_medel_m": osak_medel,
            "osakerhet_max_m": osak_max,
            "recept_sha256": res.recept_sha256,
            "varningar": varningar,
            "filer": {k: str(v) for k, v in slut_filer.items()},
        }

        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0

        print(f"Markmodell byggd: {args.ruta_id} ({ruta.namn}) -> {mal_ut}")
        print(f"Rutnät: {kolumner}x{rader} celler ({ruta.upplosning_m:g} m upplösning)")
        print(
            f"Vektorlager: {len(brytlinjer)} brytlinjer, "
            f"{len(byggnader)} byggnader, {len(oppningar)} öppningar"
        )
        print(
            f"Osäkerhet: medel {osak_medel:.4f} m, max {osak_max:.4f} m "
            f"(barriär-IDW: {'ja' if anvand_barriar_idw else 'nej'})"
        )
        print(f"Recept SHA-256: {res.recept_sha256}")
        return 0
    except (
        PipelineFel,
        ByggnadsregisterFel,
        GrundkartaFel,
        InterpoleringFel,
        BrytlinjeFel,
        HinderOppningFel,
        OrtofotoFel,
        K1SkrivFel,
        K1FormatFel,
        RutnatFel,
        ValueError,
        OSError,
    ) as exc:
        print(f"Fel i markmodellkommando: {exc}", file=sys.stderr)
        return 2


def _kor_sankgraf_kommando(args: argparse.Namespace) -> int:
    try:
        indata = _hitta_omrade_mapp(args.k1, args.rot)
        mark_raw, geo = las_geotiff(indata / "mark.tif")
        osak_raw, _ = las_geotiff(indata / "osakerhet.tif")
        slag_raw, _ = las_geotiff(indata / "markslag.tif")
        mark_z = np.asarray(mark_raw, dtype=np.float32)
        osak_z = np.asarray(osak_raw, dtype=np.float32)
        markslag = np.asarray(slag_raw, dtype=np.uint8)

        bryt_fil = indata / "brytlinjer.gpkg"
        brytlinjer = tuple(las_brytlinjer_fran_gpkg(bryt_fil)) if bryt_fil.is_file() else ()
        opp_fil = indata / "oppningar.gpkg"
        oppningar = tuple(las_oppningar_fran_gpkg(opp_fil)) if opp_fil.is_file() else ()

        graf = bygg_sankgraf(
            mark_z,
            osak_z,
            markslag,
            geo,
            brytlinjer=brytlinjer,
            oppningar=oppningar,
        )
        if args.persistens_faktor is not None:
            graf = filtrera_persistens(graf, faktor=args.persistens_faktor)

        lovnoder = graf.lovnoder()
        max_sankvolym_m3 = max((n.max_volym_m3 for n in graf.noder.values()), default=0.0)

        skrivna_filer: dict[str, Path] = {}
        if args.ut is not None:
            indata_poster = [
                FilPost(roll="mark", fil="mark.tif", sha256=sha256_fil(indata / "mark.tif")),
                FilPost(
                    roll="osakerhet",
                    fil="osakerhet.tif",
                    sha256=sha256_fil(indata / "osakerhet.tif"),
                ),
                FilPost(
                    roll="markslag",
                    fil="markslag.tif",
                    sha256=sha256_fil(indata / "markslag.tif"),
                ),
            ]
            if bryt_fil.is_file():
                indata_poster.append(
                    FilPost(roll="brytlinjer", fil="brytlinjer.gpkg", sha256=sha256_fil(bryt_fil))
                )
            if opp_fil.is_file():
                indata_poster.append(
                    FilPost(roll="oppningar", fil="oppningar.gpkg", sha256=sha256_fil(opp_fil))
                )
            skrivna_filer = skriv_sankgraf_k2(
                graf,
                args.ut,
                indata=indata_poster,
                parametrar={"k1_mapp": str(indata)},
            )

        payload: dict[str, Any] = {
            "k1_mapp": str(indata),
            "antal_noder": len(graf.noder),
            "antal_lovnoder": len(lovnoder),
            "antal_rotnoder": len(graf.rotnoder()),
            "antal_flodesvagar": len(graf.flodesvagar),
            "max_sankvolym_m3": float(max_sankvolym_m3),
            "filtrerad": graf.filtrerad,
            "persistens_faktor": graf.persistens_faktor,
            "ut_filer": {k: str(v) for k, v in skrivna_filer.items()},
        }

        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0

        print(f"Sänkgraf byggd från: {indata}")
        print(
            f"Noder: {len(graf.noder)} (lövnoder: {len(lovnoder)}, "
            f"flödesvägar: {len(graf.flodesvagar)})"
        )
        print(f"Max sänkvolym: {max_sankvolym_m3:.3f} m³")
        if graf.filtrerad:
            print(f"Persistensfilter: faktor {graf.persistens_faktor:g}")
        if args.ut is not None:
            print(f"Skrev K2-utdata till: {args.ut}")
        return 0
    except (TestsvitFel, K1FormatFel, SankGrafFel, ValueError, OSError) as exc:
        print(f"Fel i sankgrafkommando: {exc}", file=sys.stderr)
        return 2


def _kor_blaytor_kommando(args: argparse.Namespace) -> int:
    """Blåytor vid X mm (systemdesign 4.1): sänkgraf + statisk Fill–Spill–Merge, K6-likt ut."""
    from vatten.blaytor import Blaytemodell, BlaytorFel, k1_filer, skriv_blaytor

    try:
        indata = _hitta_omrade_mapp(args.k1, args.rot)
        filer = k1_filer(indata)
        modell = Blaytemodell.fran_k1_mapp(indata, args.persistens_faktor)
        payload: list[dict[str, Any]] = []
        for mm in args.mm:
            r = modell.vid_mm(mm)
            ut = Path(args.ut) if len(args.mm) == 1 else Path(args.ut) / f"mm_{mm:g}"
            skriv_blaytor(
                r,
                modell.graf.geo,
                ut,
                indata_filer=filer,
                parametrar={"k1_mapp": str(indata), "persistens_faktor": args.persistens_faktor},
            )
            m = r.matvarden()
            m["ut"] = str(ut)
            payload.append(m)
        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0
        for m in payload:
            print(
                f"{m['regn_mm']:g} mm: lagrat {m['lagrat_m3']:.3f} m³, ut {m['ut_m3']:.3f} m³, "
                f"max djup {m['max_djup_m']:.3f} m, fyllda sänkor {m['antal_fyllda_sankor']}, "
                f"volymfel {m['volymfel_rel']:.1e} -> {m['ut']}"
            )
        return 0
    except (TestsvitFel, K1FormatFel, SankGrafFel, BlaytorFel, ValueError, OSError) as exc:
        print(f"Fel i blaytorkommando: {exc}", file=sys.stderr)
        return 2


IDF_VAL: tuple[str, ...] = (IDF_DAHLSTROM_2010, *sorted(IDF_KALLOR))


def _idf_kalla_fran_args(args: argparse.Namespace) -> IdfKalla | None:
    """Registrerad IDF-tabell vald med `--idf`, eller None för Dahlström (2010)."""
    val = getattr(args, "idf", IDF_DAHLSTROM_2010)
    return None if val == IDF_DAHLSTROM_2010 else IDF_KALLOR[val]


def _klimatfaktor_fran_args(args: argparse.Namespace, standard_utan_idf: float) -> float:
    """Uttryckligt `--klimatfaktor`, annars källans standard (Stockholmsregn 2024: 1,4)."""
    if args.klimatfaktor is not None:
        return float(args.klimatfaktor)
    kalla = _idf_kalla_fran_args(args)
    return kalla.standard_klimatfaktor if kalla is not None else standard_utan_idf


def _lagg_idf_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--idf",
        type=str,
        default=IDF_DAHLSTROM_2010,
        choices=IDF_VAL,
        help=(
            "IDF-källa: 'dahlstrom-2010' (standard, formel) eller 'stockholmsregn-2024' "
            "(Tabell 7, utan klimatfaktor; standardfaktor 1,4 enligt rapporten, 1,25 kan väljas "
            "med --klimatfaktor)."
        ),
    )


def _ladda_regn_for_kor(args: argparse.Namespace, indata: Path) -> tuple[RegnSerieK4, Path | None]:
    har_csv = args.regn_csv is not None
    har_spec = args.regn_id is not None or args.aterkomsttid_ar is not None
    idf_kalla = _idf_kalla_fran_args(args)
    if idf_kalla is not None:
        if har_csv or args.regn_id is not None:
            raise RegnFel(
                f"--idf {idf_kalla.kalla_id} kan inte kombineras med --regn-csv/--regn-id."
            )
        if args.aterkomsttid_ar is None:
            raise RegnFel(f"--idf {idf_kalla.kalla_id} kräver --aterkomsttid-ar.")
        return (
            skapa_regn_fran_idf_kalla(
                idf_kalla.kalla_id,
                args.aterkomsttid_ar,
                klimatfaktor=_klimatfaktor_fran_args(args, 1.0),
                typ=args.regntyp,
                varaktighet_min=args.varaktighet_min,
            ),
            None,
        )
    if har_csv and har_spec:
        raise RegnFel("Ange inte både --regn-csv och --regn-id/--aterkomsttid-ar samtidigt.")

    if har_csv:
        regn_fil = Path(args.regn_csv)
        return las_regn_k4_csv(regn_fil), regn_fil

    if har_spec:
        serie = skapa_regn_fran_spec(
            regn_id=args.regn_id,
            aterkomsttid_ar=args.aterkomsttid_ar,
            klimatfaktor=_klimatfaktor_fran_args(args, 1.0),
            varaktighet_min=args.varaktighet_min,
            typ=args.regntyp,
        )
        return serie, None

    k1_regn = indata / "regn.csv"
    if k1_regn.is_file():
        return las_regn_k4_csv(k1_regn), k1_regn

    raise RegnFel(
        f"Inget regn angavs (--regn-id, --regn-csv eller --aterkomsttid-ar) och '{k1_regn}' saknas."
    )


def _kor_kor_kommando(args: argparse.Namespace) -> int:
    try:
        indata = _hitta_omrade_mapp(args.k1, args.rot)
        mark_raw, geo = las_geotiff(indata / "mark.tif")
        osak_raw, _ = las_geotiff(indata / "osakerhet.tif")
        slag_raw, _ = las_geotiff(indata / "markslag.tif")
        mark_z = np.asarray(mark_raw, dtype=np.float32)
        osak_z = np.asarray(osak_raw, dtype=np.float32)
        markslag = np.asarray(slag_raw, dtype=np.uint8)

        bryt_fil = indata / "brytlinjer.gpkg"
        brytlinjer = tuple(las_brytlinjer_fran_gpkg(bryt_fil)) if bryt_fil.is_file() else ()
        opp_fil = indata / "oppningar.gpkg"
        oppningar = tuple(las_oppningar_fran_gpkg(opp_fil)) if opp_fil.is_file() else ()

        graf = bygg_sankgraf(
            mark_z,
            osak_z,
            markslag,
            geo,
            brytlinjer=brytlinjer,
            oppningar=oppningar,
        )
        # Takvatten (standard på) och avtappning (standard 0 mm/h), beslut 2026-11-22.
        from sankgraf.takvatten import med_takvatten_graf

        if args.takvatten == "pa":
            graf = med_takvatten_graf(graf, indata)

        serie, regn_fil = _ladda_regn_for_kor(args, indata)

        koppl: ForlustKopplingResultat | None = None
        if args.jordart is not None:
            koppl = berakna_effektivt_regn_k5(
                graf.markslag,
                serie.tid_s,
                serie.intensitet_mm_h,
                jordart=args.jordart,
                grundvatten=args.grundvatten,
                tjale=args.tjale,
                initial_mm=args.initial_mm,
                pixelstorlek_m=float(geo.pixelstorlek_x),
                mark_z=graf.mark_z,
                regn_ref=serie.regn_id,
            )
            regn_tid_s: Sequence[float] = koppl.effektiv_regn_tid_s
            regn_intensitet_mm_h: Sequence[float] = koppl.effektiv_regn_intensitet_mm_h
        else:
            regn_tid_s = serie.tid_s
            regn_intensitet_mm_h = serie.intensitet_mm_h

        indata_poster = [
            FilPost(roll="mark", fil="mark.tif", sha256=sha256_fil(indata / "mark.tif")),
            FilPost(
                roll="osakerhet",
                fil="osakerhet.tif",
                sha256=sha256_fil(indata / "osakerhet.tif"),
            ),
            FilPost(
                roll="markslag",
                fil="markslag.tif",
                sha256=sha256_fil(indata / "markslag.tif"),
            ),
        ]
        if regn_fil is not None:
            indata_poster.append(
                FilPost(roll="regn", fil=regn_fil.name, sha256=sha256_fil(regn_fil))
            )

        parametrar: dict[str, Any] = {
            "modell": args.modell,
            "regn_id": serie.regn_id,
            "brutto_regn_mm": float(serie.total_djup_mm),
            "regn_statistikkalla": serie.statistikkalla,
            "regn_klimatfaktor": float(serie.klimatfaktor),
            "subgrid_faktor": int(args.subgrid_faktor),
            "takvatten": args.takvatten == "pa",
            "avtappning_mm_h": float(args.avtappning_mm_h),
            "avtappning_kalla": (
                "angiven (--avtappning-mm-h)"
                if args.avtappning_mm_h > 0.0
                else "standard: 0 mm/h (ledningsnätet antas fullt)"
            ),
        }
        avt_kap = float(args.avtappning_mm_h) if args.avtappning_mm_h > 0.0 else None
        idf_kalla_kor = _idf_kalla_fran_args(args)
        if idf_kalla_kor is not None:
            parametrar.update(idf_kalla_kor.manifest_parametrar(serie.klimatfaktor))
            indata_poster.extend(
                FilPost(roll=roll, fil=fil.name, sha256=sha256_fil(fil))
                for roll, fil in idf_kalla_kor.indatafiler()
            )
        if koppl is not None:
            parametrar["t06"] = koppl.till_dict()

        skrivna_filer: dict[str, Path] = {}
        res_graf: DynamikResultat | None = None
        res_tvad: TvadResultat | None = None

        if args.modell == "graf":
            res_graf = kor_dynamik_handelsestyrd(
                graf, regn_tid_s, regn_intensitet_mm_h, avtappning_mm_h=avt_kap
            )
            if args.ut is not None:
                skrivna_filer = skriv_dynamik_resultat_k6(
                    res_graf,
                    graf,
                    args.ut,
                    indata=indata_poster,
                    parametrar=parametrar,
                )
            max_djup_m = float(np.max(res_graf.max_djup_m)) if res_graf.max_djup_m.size > 0 else 0.0
            in_m3 = float(res_graf.in_m3)
            lagrat_m3 = float(res_graf.lagrat_m3)
            ut_m3 = float(res_graf.ut_m3)
            volymfel_rel = float(res_graf.volymfel_rel)
            kortid_s = float(res_graf.kortid_s)
            metod = res_graf.metod
        elif args.modell == "2d":
            res_tvad = kor_2d_lokal_troghet(
                graf.mark_z,
                graf.markslag,
                geo,
                regn_tid_s,
                regn_intensitet_mm_h,
                subgrid_faktor=args.subgrid_faktor,
                takvatten=graf.takvatten,
                kalltermer=(
                    None
                    if avt_kap is None
                    else Kalltermer(avtappning=Avtappning.likformig(graf.mark_z.shape, avt_kap))
                ),
            )
            if args.ut is not None:
                skrivna_filer = skriv_tvad_resultat_k6(
                    res_tvad,
                    geo,
                    args.ut,
                    indata=indata_poster,
                    parametrar=parametrar,
                )
            max_djup_m = float(np.max(res_tvad.max_djup_m)) if res_tvad.max_djup_m.size > 0 else 0.0
            in_m3 = float(res_tvad.in_m3)
            lagrat_m3 = float(res_tvad.lagrat_m3)
            ut_m3 = float(res_tvad.ut_m3)
            volymfel_rel = float(res_tvad.volymfel_rel)
            kortid_s = float(res_tvad.kortid_s)
            metod = res_tvad.niva
        else:
            if avt_kap is not None:
                raise ValueError("--avtappning-mm-h stöds inte i hybriden; använd graf eller 2d.")
            res_tvad = kor_hybrid_2d_graf(
                graf.mark_z,
                graf.markslag,
                geo,
                regn_tid_s,
                regn_intensitet_mm_h,
                graf=graf,
                subgrid_faktor=args.subgrid_faktor,
            )

            if args.ut is not None:
                skrivna_filer = skriv_tvad_resultat_k6(
                    res_tvad,
                    geo,
                    args.ut,
                    indata=indata_poster,
                    parametrar=parametrar,
                )
            max_djup_m = float(np.max(res_tvad.max_djup_m)) if res_tvad.max_djup_m.size > 0 else 0.0
            in_m3 = float(res_tvad.in_m3)
            lagrat_m3 = float(res_tvad.lagrat_m3)
            ut_m3 = float(res_tvad.ut_m3)
            volymfel_rel = float(res_tvad.volymfel_rel)
            kortid_s = float(res_tvad.kortid_s)
            metod = res_tvad.niva

        payload: dict[str, Any] = {
            "k1_mapp": str(indata),
            "modell": args.modell,
            "metod": metod,
            "regn_id": serie.regn_id,
            "brutto_regn_mm": float(serie.total_djup_mm),
            "max_djup_m": max_djup_m,
            "in_m3": in_m3,
            "lagrat_m3": lagrat_m3,
            "ut_m3": ut_m3,
            "volymfel_rel": volymfel_rel,
            "kortid_s": kortid_s,
            "ut_filer": {k: str(v) for k, v in skrivna_filer.items()},
        }
        if koppl is not None:
            payload["t06"] = koppl.till_dict()
        if res_tvad is not None:
            payload["subgrid_faktor"] = int(args.subgrid_faktor)
            payload["max_hastighet_m_s"] = (
                float(np.max(res_tvad.max_hastighet_m_s))
                if res_tvad.max_hastighet_m_s.size > 0
                else 0.0
            )
            payload["max_fara_m2_s"] = (
                float(np.max(res_tvad.fara_m2_s)) if res_tvad.fara_m2_s.size > 0 else 0.0
            )

        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0

        print(f"Körning ({args.modell} / {metod}): {indata}")
        print(f"Regn: {serie.namn} ({serie.regn_id}), brutto {serie.total_djup_mm:.2f} mm")
        if koppl is not None:
            print(
                f"T06 markförluster ({koppl.jordart}): "
                f"nettoavrinning {koppl.netto_avrinning_medel_mm:.2f} mm "
                f"(C={koppl.effektiv_avrinningskoefficient:.3f})"
            )
        print(f"Maxdjup: {max_djup_m:.4f} m")
        print(
            f"Volym: in={in_m3:.3f} m³, lagrat={lagrat_m3:.3f} m³, "
            f"ut={ut_m3:.3f} m³ (fel={volymfel_rel:.4%})"
        )
        print(f"Körtid: {kortid_s:.4f} s")
        if args.ut is not None:
            print(f"Skrev K6-resultat till: {args.ut}")
        return 0
    except (
        TestsvitFel,
        K1FormatFel,
        SankGrafFel,
        DynamikFel,
        TvadFel,
        RegnFel,
        ForlustFel,
        ValueError,
        OSError,
    ) as exc:
        print(f"Fel i korkommando: {exc}", file=sys.stderr)
        return 2


def _kor_testsvit_kommando(rot: str, grupp: str | None) -> int:
    if grupp is not None and grupp.strip().upper() == "D":
        from testsvit.hunter import kor_hunter_svit

        _, ok, tabell = kor_hunter_svit()
        print(tabell)
        utfall = "GODKAND" if ok else "UNDERKAND"
        print(f"\nSammanfattning (Grupp D / analytiska 2D-facit): {utfall}.")
        return 0 if ok else 1
    if grupp is not None and grupp.strip().upper() == "E":
        from testsvit.dagsljus_fall import kor_dagsljus_testfall

        dl_res, dl_tabell = kor_dagsljus_testfall()
        print(dl_tabell)
        antal_ok = sum(1 for r in dl_res if r.godkand)
        print(f"\nSammanfattning (Grupp E / dagsljus): {antal_ok}/{len(dl_res)} passerade.")
        return 0 if antal_ok == len(dl_res) else 1
    if grupp is not None and grupp.strip().upper() == "C":
        try:
            ea_res, ea_tabell = kor_alla_ea_testfall()
        except EaBenchmarkFel as exc:
            print(f"Fel i EA-testsvit (grupp C): {exc}", file=sys.stderr)
            return 2
        print(ea_tabell)
        antal_ok = sum(1 for r in ea_res if r.godkand)
        print(f"\nSammanfattning (Grupp C / EA): {antal_ok}/{len(ea_res)} testfall passerade.")
        return 0 if antal_ok == len(ea_res) else 1

    try:
        resultat, tabell = kor_testsvit(rot=rot, grupp=grupp)
    except TestsvitFel as exc:
        print(f"Fel i testsvit: {exc}", file=sys.stderr)
        return 2

    if not resultat:
        filter_info = f" för grupp {grupp.upper()}" if grupp else ""
        print(f"Inga testfall hittades under '{rot}'{filter_info}.")
        return 1

    print(tabell)
    antal_ok = sum(1 for r in resultat if r.godkand)
    antal_totalt = len(resultat)
    if grupp is None:
        ea_res, ea_tabell = kor_alla_ea_testfall()
        print("\n" + ea_tabell)
        antal_ok += sum(1 for r in ea_res if r.godkand)
        antal_totalt += len(ea_res)
    print(f"\nSammanfattning: {antal_ok}/{antal_totalt} testfall passerade.")
    return 0 if antal_ok == antal_totalt else 1


def _kor_regn_kommando(args: argparse.Namespace) -> int:
    try:
        if args.lista or (args.id is None and args.aterkomsttid_ar is None):
            if _idf_kalla_fran_args(args) is not None:
                raise RegnFel("--idf gäller inte --lista (förvalen bygger på Dahlström 2010).")
            forval = lista_regnforval(region=args.region)
            if args.json:
                print(json.dumps([f.till_dict() for f in forval], indent=2, ensure_ascii=False))
                return 0
            print(
                "| Regn-ID | Region | T (år) | kf | Varaktighet (min) | Totalt (mm) | Max (mm/h) |"
            )
            print("| --- | --- | ---: | ---: | ---: | ---: | ---: |")
            for item in forval:
                info = item.till_dict()
                print(
                    f"| {item.regn_id} | {item.region} | {item.aterkomsttid_ar:g} "
                    f"| {item.klimatfaktor:.2f} | {item.varaktighet_min:g} "
                    f"| {info['total_djup_mm']:.1f} | {info['max_intensitet_mm_h']:.1f} |"
                )
            return 0

        idf_kalla = _idf_kalla_fran_args(args)
        if idf_kalla is not None:
            if args.id is not None or args.aterkomsttid_ar is None:
                raise RegnFel(
                    f"--idf {idf_kalla.kalla_id} kräver --aterkomsttid-ar och kan inte "
                    "kombineras med --id (förvalen bygger på Dahlström 2010)."
                )
            serie = skapa_regn_fran_idf_kalla(
                idf_kalla.kalla_id,
                args.aterkomsttid_ar,
                klimatfaktor=_klimatfaktor_fran_args(args, 1.0),
                typ=args.typ,
                varaktighet_min=args.varaktighet_min,
                tidssteg_min=args.tidssteg_min,
                toppfaktor=args.toppfaktor,
            )
        else:
            serie = skapa_regn_fran_spec(
                regn_id=args.id,
                aterkomsttid_ar=args.aterkomsttid_ar,
                klimatfaktor=_klimatfaktor_fran_args(args, 1.0),
                varaktighet_min=args.varaktighet_min,
                typ=args.typ,
                tidssteg_min=args.tidssteg_min,
                toppfaktor=args.toppfaktor,
            )
        if args.ut is not None:
            skriv_regn_k4_csv(args.ut, serie)

        if args.json:
            print(json.dumps(serie.till_dict(), indent=2, ensure_ascii=False))
        else:
            print(f"Regn: {serie.namn} ({serie.regn_id})")
            print(f"Typ: {serie.typ}, varaktighet: {serie.varaktighet_min:g} min")
            print(f"Klimatfaktor: {serie.klimatfaktor:.2f}, totalt: {serie.total_djup_mm:.2f} mm")
            print(f"Maxintensitet: {serie.max_intensitet_mm_h:.2f} mm/h")
            print(f"Källa: {serie.statistikkalla}")
            if idf_kalla is not None:
                print(f"Klimatfaktor-standard: {idf_kalla.standard_klimatfaktor_motivering}")
            if args.ut is not None:
                print(f"Skrev K4-CSV till: {args.ut}")
        return 0
    except (RegnFel, OSError) as exc:
        print(f"Fel i regnkommando: {exc}", file=sys.stderr)
        return 2


def _hitta_omrade_mapp(omrade_arg: str, rot: str) -> Path:
    direkt = Path(omrade_arg)
    if (direkt / "mark.tif").is_file():
        return direkt
    if (direkt / "indata" / "mark.tif").is_file():
        return direkt / "indata"

    fall_lista = hitta_testfall(rot=rot)
    for fall in fall_lista:
        if fall.id.upper() == omrade_arg.upper() or fall.mapp.name == omrade_arg:
            indata = fall.mapp / "indata"
            if (indata / "mark.tif").is_file():
                return indata
    raise TestsvitFel(
        f"Hittade inget K1-område för '{omrade_arg}' (sökte direkt sökväg och under '{rot}')."
    )


def _kor_risk_kommando(args: argparse.Namespace) -> int:
    try:
        indata = _hitta_omrade_mapp(args.omrade, args.rot)
        mark_raw, geo = las_geotiff(indata / "mark.tif")
        osak_raw, _ = las_geotiff(indata / "osakerhet.tif")
        slag_raw, _ = las_geotiff(indata / "markslag.tif")
        mark_z = np.asarray(mark_raw, dtype=np.float32)
        osak_z = np.asarray(osak_raw, dtype=np.float32)
        markslag = np.asarray(slag_raw, dtype=np.uint8)

        bryt_fil = indata / "brytlinjer.gpkg"
        brytlinjer = tuple(las_brytlinjer_fran_gpkg(bryt_fil)) if bryt_fil.is_file() else ()
        opp_fil = indata / "oppningar.gpkg"
        oppningar = tuple(las_oppningar_fran_gpkg(opp_fil)) if opp_fil.is_file() else ()

        graf = bygg_sankgraf(
            mark_z,
            osak_z,
            markslag,
            geo,
            brytlinjer=brytlinjer,
            oppningar=oppningar,
        )

        aterkomst_lista: list[float] | None = None
        if args.aterkomsttider:
            aterkomst_lista = [
                float(x.strip()) for x in args.aterkomsttider.split(",") if x.strip()
            ]

        idf_kalla = _idf_kalla_fran_args(args)
        idf_indata = (
            [
                FilPost(roll=roll, fil=fil.name, sha256=sha256_fil(fil))
                for roll, fil in idf_kalla.indatafiler()
            ]
            if idf_kalla is not None
            else None
        )
        res = berakna_kumulativ_oversvamningsrisk(
            graf,
            gransdjup_m=args.gransdjup_m,
            max_aterkomsttid_ar=args.max_aterkomsttid_ar,
            aterkomsttider_ar=aterkomst_lista,
            klimatfaktor=_klimatfaktor_fran_args(args, 1.24),
            idf_tabell=idf_kalla.las() if idf_kalla is not None else None,
            indata=idf_indata,
            varaktighet_min=args.varaktighet_min,
            regntyp=args.regntyp,
            tidshorisont_ar=args.tidshorisont_ar,
            infiltration_jordart=args.jordart,
            grundvatten=args.grundvatten,
            tjale=args.tjale,
            infiltration_initial_mm=args.initial_mm,
        )

        if args.json:
            print(json.dumps(res.sammanfattning_dict(), indent=2, ensure_ascii=False))
            return 0

        min_t = (
            f"{res.min_kritisk_aterkomsttid_ar:.1f} år"
            if math.isfinite(res.min_kritisk_aterkomsttid_ar)
            else f">{res.max_aterkomsttid_ar:g} år (ej uppnådd)"
        )
        print(
            f"Kumulativ översvämningsrisk (gränsdjup >= {res.gransdjup_m:.2f} m, "
            f"upp till {res.max_aterkomsttid_ar:g}-årsregn, kf={res.klimatfaktor:.2f}, "
            f"horisont {res.tidshorisont_ar:g} år)"
        )
        print(
            f"Yta över gränsdjup: {res.area_over_grans_m2:.1f} m² "
            f"({res.andel_over_grans * 100:.1f} %)"
        )
        print(f"Lägsta kritiska återkomsttid: {min_t}")
        print(f"Max årlig överskridandesannolikhet: {res.max_arlig_sannolikhet * 100:.2f} %/år")
        print(
            f"Max kumulativ sannolikhet ({res.tidshorisont_ar:g} år): "
            f"{res.max_kumulativ_sannolikhet * 100:.1f} %"
        )
        print(f"Max förväntat årligt djup: {res.max_forvantat_arligt_djup_m:.4f} m/år")
        print("")
        print("| Återkomsttid (år) | Regndjup (mm) | Maxdjup (m) | Yta >= gräns (m²) |")
        print("| ---: | ---: | ---: | ---: |")
        for steg in res.steg:
            print(
                f"| {steg.aterkomsttid_ar:g} | {steg.regn.total_djup_mm:.1f} "
                f"| {steg.max_djup_m:.3f} | {steg.area_over_grans_m2:.1f} |"
            )
        return 0
    except (
        TestsvitFel,
        K1FormatFel,
        SankGrafFel,
        DynamikFel,
        RegnFel,
        ForlustFel,
        ValueError,
        OSError,
    ) as exc:
        print(f"Fel i riskkommando: {exc}", file=sys.stderr)
        return 2


def bygg_parser() -> argparse.ArgumentParser:
    """Bygger huvudparsern för kommandoradsverktyget `floden`."""
    parser = argparse.ArgumentParser(
        prog="floden",
        description="Floden – öppen dynamisk skyfallsmodell på gatunivå.",
    )
    subparsers = parser.add_subparsers(dest="kommando", metavar="KOMMANDO")

    mm_parser = subparsers.add_parser(
        "markmodell",
        help="Bygg markmodell-ruta (K1/v2) från laser/GeoTIFF, DXF-baskarta och ortofoto.",
        description="Bygg komplett K1-markmodellruta i EPSG:3011 med recept.json och run.json.",
    )
    mm_parser.add_argument(
        "--ut",
        type=str,
        required=True,
        help="Målkatalog för K1-utdata (mark.tif, osakerhet.tif, recept.json, run.json m.m.).",
    )
    mm_parser.add_argument(
        "--grund-tif",
        type=str,
        default=None,
        help="Valfri GeoTIFF med grundhöjder i EPSG:3011.",
    )
    mm_parser.add_argument(
        "--laser-csv",
        type=str,
        default=None,
        help="Valfri CSV med laserpunkter (kolumner e_m,n_m,z_m eller e,n,z[,klass]).",
    )
    mm_parser.add_argument(
        "--laser-las",
        type=str,
        default=None,
        help="Valfri LAS eller LAZ med laserpunkter inklusive intensitet (LAZ via tools/lasclip, "
        "se `cargo build --release --manifest-path tools/lasclip/Cargo.toml`).",
    )
    mm_parser.add_argument(
        "--laser-epsg",
        type=int,
        default=3006,
        help="Koordinatsystem i --laser-las (standard 3006, Lantmäteriets laser); konverteras "
        "till EPSG:3011.",
    )
    mm_parser.add_argument(
        "--belagd-yta",
        action="store_true",
        help="Belagd yta ur laserintensiteten (kräver --laser-las) som markslagskälla; "
        "baskarta > belagd yta > ortofoto > standard, med markslag_kalla.tif.",
    )
    mm_parser.add_argument(
        "--dxf",
        type=str,
        default=None,
        help="Valfri ASCII-DXF baskarta (brytlinjer, byggnader, öppningar).",
    )
    mm_parser.add_argument(
        "--dwg",
        type=str,
        default=None,
        help="Valfri baskarta i DWG (eller dwgreads JSON): som --dxf plus markslagsytor ur "
        "lagerprofilens ytregler och markslag_kalla.tif "
        "(prioritet baskarta > ortofoto > standard).",
    )
    mm_parser.add_argument(
        "--lagerprofil",
        type=str,
        default=None,
        help="Lagerprofil (TOML) för --dwg; annars [markmodell] lagerprofil i config.local.toml, "
        "annars repots exempelprofil.",
    )
    mm_parser.add_argument(
        "--byggnader",
        type=str,
        default=None,
        help="Valfri byggnadskälla (GeoPackage/GeoJSON, t.ex. Lantmäteriet eller OSM) till "
        "byggnader.gpkg (K1 v2). Slås ihop med byggnader ur --dxf.",
    )
    mm_parser.add_argument("--byggnader-lager", type=str, default=None, help="Lager i --byggnader.")
    mm_parser.add_argument(
        "--byggnader-epsg",
        type=int,
        default=None,
        help="Koordinatsystem om --byggnader saknar eget (konverteras till EPSG:3011).",
    )
    mm_parser.add_argument(
        "--ortofoto",
        type=str,
        default=None,
        help="Valfri PNG/TIFF RGB-bild för ortofotoklassning av markslag och skuggosäkerhet.",
    )
    mm_parser.add_argument(
        "--barriar-idw",
        action="store_true",
        help="Använd ensidig barriär-IDW när både laserpunkter och brytlinjer finns.",
    )
    mm_parser.add_argument(
        "--ruta-id",
        type=str,
        default="ruta_01",
        help="Rutas identifikator (standard: ruta_01).",
    )
    mm_parser.add_argument(
        "--upplosning-m",
        type=float,
        default=0.25,
        help="Pixelupplösning i meter vid punktmolnsinterpolering (standard: 0.25).",
    )
    mm_parser.add_argument(
        "--json",
        action="store_true",
        help="Skriv ut sammanfattning som JSON.",
    )

    sg_parser = subparsers.add_parser(
        "sankgraf",
        help="Bygg sänkgraf från K1-markmodell och exportera valfritt K2.",
        description=(
            "Bygg sänkhierarki och flödesvägar enligt K2 (v1, eller v2 med slutsänkor) "
            "från K1-indata."
        ),
    )
    sg_parser.add_argument(
        "--k1",
        type=str,
        required=True,
        help="K1-indatamapp eller testfalls-ID (t.ex. A3).",
    )
    sg_parser.add_argument(
        "--ut",
        type=str,
        default=None,
        help="Valfri målkatalog för K2-export.",
    )
    sg_parser.add_argument(
        "--persistens-faktor",
        type=float,
        default=None,
        help="Valfri persistensfaktor för brusfiltrering (t.ex. 2.0).",
    )
    sg_parser.add_argument(
        "--rot",
        type=str,
        default="testsvit",
        help="Rotmapp för testsviten vid testfalls-ID (standard: testsvit).",
    )
    sg_parser.add_argument(
        "--json",
        action="store_true",
        help="Skriv ut sammanfattning som JSON.",
    )

    bl_parser = subparsers.add_parser(
        "blaytor",
        help="Blåytor vid X mm regn (sänkgraf + statisk fyllning, K6-likt ut).",
        description="Fördelar X mm likformigt regn genom sänkgrafens fill–spill-träd.",
    )
    bl_parser.add_argument(
        "--k1", type=str, required=True, help="K1-indatamapp eller testfalls-ID."
    )
    bl_parser.add_argument("--mm", type=float, nargs="+", required=True, help="Regnmängd(er) i mm.")
    bl_parser.add_argument("--ut", type=str, required=True, help="Målkatalog.")
    bl_parser.add_argument("--persistens-faktor", type=float, default=None)
    bl_parser.add_argument("--rot", type=str, default="testsvit")
    bl_parser.add_argument("--json", action="store_true", help="Skriv mätvärden som JSON.")

    kor_parser = subparsers.add_parser(
        "kor",
        help="Kör skyfallsberäkning (graf, 2d eller hybrid) till K6.",
        description="Kör dynamisk graf-, 2D- eller hybridmodell och exportera K6-resultat.",
    )
    kor_parser.add_argument(
        "--k1",
        type=str,
        required=True,
        help="K1-indatamapp eller testfalls-ID (t.ex. A3).",
    )
    kor_parser.add_argument(
        "--modell",
        type=str,
        default="graf",
        choices=("graf", "2d", "hybrid"),
        help="Beräkningsmodell: 'graf' (standard), '2d' eller 'hybrid'.",
    )
    kor_parser.add_argument(
        "--regn-id",
        type=str,
        default=None,
        help="Inbyggt regnförval, t.ex. stockholm_cds_6h_100ar_kf124.",
    )
    kor_parser.add_argument(
        "--regn-csv",
        type=str,
        default=None,
        help="Sökväg till punktregn i K4-CSV-format.",
    )
    kor_parser.add_argument(
        "--aterkomsttid-ar",
        type=float,
        default=None,
        help="Återkomsttid i år för syntetiskt regn (t.ex. 100).",
    )
    kor_parser.add_argument(
        "--klimatfaktor",
        type=float,
        default=None,
        help="Klimatfaktor (standard: 1.0; med --idf stockholmsregn-2024: 1.4).",
    )
    kor_parser.add_argument(
        "--takvatten",
        choices=("pa", "av"),
        default="pa",
        help="Regn på tak avrinner till marken längs fasaderna (standard pa; okänd takform = "
        "brutet tak, hälften till varje långsida).",
    )
    kor_parser.add_argument(
        "--avtappning-mm-h",
        type=float,
        default=0.0,
        help="Avtappning till ledningsnätet i mm/h (standard 0: ledningsnätet antas fullt).",
    )
    _lagg_idf_arg(kor_parser)
    kor_parser.add_argument(
        "--varaktighet-min",
        type=float,
        default=STANDARD_VARAKTIGHET_MIN,
        help="Regnvaraktighet i minuter (standard: 360.0).",
    )
    kor_parser.add_argument(
        "--regntyp",
        type=str,
        default="cds",
        choices=("cds", "block"),
        help="Regntyp: 'cds' (standard) eller 'block'.",
    )
    kor_parser.add_argument(
        "--jordart",
        type=str,
        default=None,
        help="Aktivera T06 Green–Ampt-infiltration för jordart (t.ex. sand, moran, lera).",
    )
    kor_parser.add_argument(
        "--grundvatten",
        type=str,
        default="normal",
        choices=("normal", "hog"),
        help="Grundvattenläge vid T06-infiltration: 'normal' (standard) eller 'hog'.",
    )
    kor_parser.add_argument(
        "--tjale",
        action="store_true",
        help="Aktivera tjäle vid T06-infiltration.",
    )
    kor_parser.add_argument(
        "--initial-mm",
        type=float,
        default=2.0,
        help="Initial ytmagasinering i mm vid T06-infiltration (standard: 2.0).",
    )
    kor_parser.add_argument(
        "--subgrid-faktor",
        type=int,
        default=2,
        help="Subgrid-aggregeringsfaktor för '2d' och 'hybrid' (standard: 2).",
    )
    kor_parser.add_argument(
        "--ut",
        type=str,
        default=None,
        help="Valfri målkatalog för K6-export (max_djup.tif, run.json m.m.).",
    )
    kor_parser.add_argument(
        "--rot",
        type=str,
        default="testsvit",
        help="Rotmapp för testsviten vid testfalls-ID (standard: testsvit).",
    )
    kor_parser.add_argument(
        "--json",
        action="store_true",
        help="Skriv ut sammanfattning som JSON.",
    )

    testsvit_parser = subparsers.add_parser(
        "testsvit",
        help="Kör valideringstestsviten och visa en tabell med mått.",
        description="Kör testfall i testsviten och skriver ut en tabell med mätvärden.",
    )
    testsvit_parser.add_argument(
        "--grupp",
        type=str,
        default=None,
        help="Filtrera på testgrupp, t.ex. A, B, C eller D (analytiska 2D-facit).",
    )
    testsvit_parser.add_argument(
        "--rot",
        type=str,
        default="testsvit",
        help="Rotmapp för testsviten (standard: testsvit).",
    )

    regn_parser = subparsers.add_parser(
        "regn",
        help="Lista eller exportera svenska och stockholmska regn (K4/v1).",
        description="Lista inbyggda Sverige/Stockholm-regn eller generera K4-CSV.",
    )
    regn_parser.add_argument(
        "--lista",
        action="store_true",
        help="Lista alla inbyggda regnförval.",
    )
    regn_parser.add_argument(
        "--region",
        type=str,
        default=None,
        help="Filtrera förval på region ('Stockholm' eller 'Sverige').",
    )
    regn_parser.add_argument(
        "--id",
        type=str,
        default=None,
        help="Inbyggt regn-ID, t.ex. stockholm_cds_6h_100ar_kf140.",
    )
    regn_parser.add_argument(
        "--aterkomsttid-ar",
        type=float,
        default=None,
        help="Återkomsttid i år (t.ex. 20, 50, 100, 200, 500).",
    )
    regn_parser.add_argument(
        "--klimatfaktor",
        type=float,
        default=None,
        help=(
            "Klimatfaktor (t.ex. 1.0, 1.24, 1.25, 1.4). Standard: 1.0 (eller förvalets); "
            "med --idf stockholmsregn-2024: 1.4."
        ),
    )
    _lagg_idf_arg(regn_parser)
    regn_parser.add_argument(
        "--varaktighet-min",
        type=float,
        default=STANDARD_VARAKTIGHET_MIN,
        help="Regnvaraktighet i minuter (standard: 360 min = 6 h).",
    )
    regn_parser.add_argument(
        "--tidssteg-min",
        type=float,
        default=STANDARD_TIDSSTEG_MIN,
        help="Tidssteg för CDS-regn i minuter (standard: 5 min).",
    )
    regn_parser.add_argument(
        "--toppfaktor",
        type=float,
        default=STANDARD_CDS_TOPPFAKTOR,
        help="Toppfaktor r för CDS-regn (standard: 0.37).",
    )
    regn_parser.add_argument(
        "--typ",
        type=str,
        default="cds",
        choices=("cds", "block"),
        help="Regnprofil: 'cds' (standard) eller 'block'.",
    )
    regn_parser.add_argument(
        "--ut",
        type=str,
        default=None,
        help="Sökväg för att skriva K4-regnfil (.csv).",
    )
    regn_parser.add_argument(
        "--json",
        action="store_true",
        help="Skriv ut resultat som JSON.",
    )

    risk_parser = subparsers.add_parser(
        "risk",
        help="Beräkna kumulativ översvämningsrisk upp till gränsdjup och max återkomsttid.",
        description="Beräknar kumulativ översvämningsrisk över återkomsttider för ett K1-område.",
    )
    risk_parser.add_argument(
        "--omrade",
        type=str,
        required=True,
        help="Områdes-ID (t.ex. A3) eller sökväg till K1-indatamapp.",
    )
    risk_parser.add_argument(
        "--gransdjup-m",
        type=float,
        required=True,
        help="Tröskeldjup i meter (t.ex. 0.20 eller 0.30 för räddningstjänst).",
    )
    risk_parser.add_argument(
        "--max-aterkomsttid-ar",
        type=float,
        default=100.0,
        help="Högsta återkomsttid i år (t.ex. 100 eller 500). Standard: 100.",
    )
    risk_parser.add_argument(
        "--aterkomsttider",
        type=str,
        default=None,
        help="Kommaseparerade återkomsttider i år, t.ex. '2,5,10,20,50,100'.",
    )
    risk_parser.add_argument(
        "--klimatfaktor",
        type=float,
        default=None,
        help=(
            "Klimatfaktor (t.ex. 1.0, 1.24, 1.25, 1.4). Standard: 1.24; "
            "med --idf stockholmsregn-2024: 1.4."
        ),
    )
    _lagg_idf_arg(risk_parser)
    risk_parser.add_argument(
        "--tidshorisont-ar",
        type=float,
        default=50.0,
        help="Tidshorisont i år för kumulativ sannolikhet (standard: 50).",
    )
    risk_parser.add_argument(
        "--varaktighet-min",
        type=float,
        default=STANDARD_VARAKTIGHET_MIN,
        help="Regnvaraktighet i minuter (standard: 360).",
    )
    risk_parser.add_argument(
        "--regntyp",
        type=str,
        default="cds",
        choices=("cds", "block"),
        help="Regntyp: 'cds' (standard) eller 'block'.",
    )
    risk_parser.add_argument(
        "--jordart",
        type=str,
        default=None,
        help="Aktivera T06 Green–Ampt-infiltration för jordart (t.ex. moran, sand, lera, berg).",
    )
    risk_parser.add_argument(
        "--grundvatten",
        type=str,
        default="normal",
        choices=("normal", "hog"),
        help="Grundvattenläge vid T06-infiltration: 'normal' (standard) eller 'hog'.",
    )
    risk_parser.add_argument(
        "--tjale",
        action="store_true",
        help="Aktivera tjäle (reducerar Ksat och porvolym) vid T06-infiltration.",
    )
    risk_parser.add_argument(
        "--initial-mm",
        type=float,
        default=2.0,
        help="Initial ytmagasinering i mm vid T06-infiltration (standard: 2.0).",
    )
    risk_parser.add_argument(
        "--rot",
        type=str,
        default="testsvit",
        help="Rotmapp för testsviten (standard: testsvit).",
    )
    risk_parser.add_argument(
        "--json",
        action="store_true",
        help="Skriv ut sammanfattning som JSON.",
    )

    from karna.cli import lagg_till_parser as _lagg_till_fraga

    _lagg_till_fraga(subparsers)

    from dagsljus.cli import registrera as registrera_dagsljus

    registrera_dagsljus(subparsers)

    from luft.cli import registrera as registrera_luft

    registrera_luft(subparsers)

    from demovarld.cli import registrera as registrera_demo

    registrera_demo(subparsers)

    from benchmark.cli import registrera as registrera_benchmark

    registrera_benchmark(subparsers)

    from kommuner.cli import registrera as registrera_kommuner
    from lantmateriet.cli import registrera as registrera_lantmateriet

    registrera_lantmateriet(subparsers)
    registrera_kommuner(subparsers)
    _registrera_geografi_och_projekt_tillagg(subparsers)

    from floden_mcp.cli import registrera as registrera_mcp

    registrera_mcp(subparsers)

    from gemensamt.lagring_cli import registrera as registrera_lagring

    registrera_lagring(subparsers)

    from konto.cli import registrera as registrera_konto

    registrera_konto(subparsers)

    from drift.arbetare_cli import registrera as registrera_drift

    registrera_drift(subparsers)

    webb_parser = subparsers.add_parser(
        "webb",
        help="Starta Floden i webbläsaren: klient och API från samma port.",
        description="Bygger webbklienten vid behov och serverar den tillsammans med det lokala "
        "HTTP/JSON-API:t från samma port (http://127.0.0.1:8765 som standard).",
    )
    webb_parser.add_argument(
        "--bygg",
        action="store_true",
        help="Bygg om klienten (npm ci och npm run build) även om den verkar vara aktuell.",
    )
    webb_parser.add_argument(
        "--ingen-bygg",
        action="store_true",
        help="Bygg inte klienten (servera bara API:t om webb/dist saknas).",
    )
    webb_parser.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="Värdadress (standard: 127.0.0.1).",
    )
    webb_parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="TCP-port (standard: 8765).",
    )
    webb_parser.add_argument(
        "--rot",
        type=str,
        default=None,
        help="Rotmapp för K1-områden/testsvit (standard: testsvit bredvid konfigurationsfilen).",
    )
    webb_parser.add_argument(
        "--konfig",
        type=str,
        default="config.toml",
        help="Sökväg till config.toml (standard: config.toml).",
    )
    webb_parser.add_argument(
        "--server",
        choices=("trad", "asgi"),
        default="trad",
        help="Serverläge: 'trad' (standardbibliotekets trådserver, lokalt) eller 'asgi' "
        "(uvicorn med kroppstak och gräns för samtidiga beräkningar; kräver extras [server]).",
    )
    webb_parser.add_argument(
        "--ingen-mcp",
        action="store_true",
        help="Bara --server asgi: montera inte MCP på /mcp (annars monteras den när inloggningen "
        "är på eller värden är loopback).",
    )
    webb_parser.add_argument(
        "--max-samtidiga",
        type=int,
        default=None,
        help="Bara --server asgi: högsta antal samtidiga tunga beräkningar "
        "(standard FLODEN_MAX_SAMTIDIGA_BERAKNINGAR eller 4).",
    )

    forberakna_parser = subparsers.add_parser(
        "forberakna",
        help="Förberäkna ett större område rutvis med återupptagning och valfri GPU.",
    )
    forberakna_parser.add_argument(
        "--omrade",
        type=Path,
        required=True,
        help="Områdespolygon (.geojson, .json eller .gpkg).",
    )
    forberakna_parser.add_argument(
        "--moduler",
        default="vatten2d,dagsljus",
        help="Kommaseparerade moduler att köra (standard: vatten2d,dagsljus).",
    )
    forberakna_parser.add_argument(
        "--enhet",
        choices=("auto", "cpu", "cuda"),
        default="auto",
        help="Beräkningsenhet (standard: auto).",
    )
    forberakna_parser.add_argument(
        "--precision",
        choices=("f64", "f32"),
        default="f64",
        help="Flyttalsprecision för GPU/vatten2d (standard: f64).",
    )
    forberakna_parser.add_argument(
        "--utdata",
        type=Path,
        required=True,
        help="Utdatamapp för rutcache och batch_status.json.",
    )
    forberakna_parser.add_argument(
        "--dataklass",
        choices=("oppen", "intern", "skyddad"),
        default="oppen",
        help="Dataklass (standard: oppen; icke-öppen vägras i moln-/Colab-miljö).",
    )
    forberakna_parser.add_argument(
        "--rutstorlek-m",
        type=float,
        default=500.0,
        help="Inre rutstorlek i meter (standard: 500).",
    )
    forberakna_parser.add_argument(
        "--overlapp-m",
        type=float,
        default=25.0,
        help="Överlapp per sida i meter (standard: 25).",
    )
    forberakna_parser.add_argument(
        "--upplosning-m",
        type=float,
        default=1.0,
        help="Rasterupplösning i meter (standard: 1.0).",
    )
    forberakna_parser.add_argument(
        "--max-arbetare",
        type=int,
        default=1,
        help="Antal arbetare för CPU-fas (standard: 1).",
    )
    forberakna_parser.add_argument(
        "--k1-rot",
        type=Path,
        default=None,
        help="Valfri rotmapp med förberedda K1-rutor (<k1-rot>/mm_<E>_<N>/) för vatten2d/dagsljus.",
    )
    forberakna_parser.add_argument(
        "--lagring",
        choices=("lokal", "s3"),
        default="lokal",
        help="Mållagring för rutor: 'lokal' (standard) eller 's3' (Hetzner Object Storage).",
    )
    forberakna_parser.add_argument(
        "--kommun",
        type=str,
        default="standard",
        help="Kommunnamn i objektlagringsprefixet geografi/<kommun>/<ruta>/ (standard: standard).",
    )
    forberakna_parser.add_argument(
        "--behall-radata",
        action="store_true",
        default=False,
        help="Behåll temporär arbetskatalog efter uppladdning (för felsökning; standard: False).",
    )
    forberakna_parser.add_argument(
        "--konfig",
        type=Path,
        default=Path("config.toml"),
        help="Sökväg till config.toml för [lagring] vid --lagring s3 (standard: config.toml).",
    )
    forberakna_parser.add_argument(
        "--torrkor",
        action="store_true",
        help="Lista rutor som täcker området utan att starta beräkning.",
    )

    return parser


def _kor_webb_asgi(args: argparse.Namespace) -> int:
    """`floden webb --server asgi`: samma app som trådservern, men i uvicorn (src/webb/asgi.py).

    En arbetsprocess (kontodatabasen, cachen och körningsloggen ligger i processen). Proxyhuvuden
    godtas bara från localhost och Docker-nätet bakom Caddy (FORWARDED_ALLOW_IPS, standard
    127.0.0.1)."""
    try:
        import uvicorn
    except ImportError:
        print(
            "uvicorn saknas: installera med pip install -e '.[server]' eller kör --server trad.",
            file=sys.stderr,
        )
        return 1
    from webb.asgi import skapa_asgi_app

    def _bygg(mcp_host: str | None) -> Any:
        return skapa_asgi_app(
            testsvit_rot=args.rot,
            konfig_fil=args.konfig,
            max_samtidiga_berakningar=args.max_samtidiga,
            mcp_host=mcp_host,
        )

    mcp_text = "MCP: av (--ingen-mcp)"
    if args.ingen_mcp:
        app = _bygg(None)
    else:
        try:
            app = _bygg(args.host)
            mcp_text = "MCP: /mcp"
        except ModuleNotFoundError as exc:
            if (exc.name or "").split(".")[0] not in ("mcp", "mcp_types", "starlette"):
                raise
            print('MCP-biblioteket saknas: /mcp är av. pip install -e ".[mcp]"', file=sys.stderr)
            app = _bygg(None)
            mcp_text = "MCP: av (biblioteket saknas)"
        except Exception as exc:  # noqa: BLE001 - McpAvstangd och liknande: förklara och kör vidare
            if type(exc).__name__ != "McpAvstangd":
                raise
            print(f"Floden: {exc}", file=sys.stderr)
            app = _bygg(None)
            mcp_text = "MCP: av"
    print(f"Floden körs på http://{args.host}:{args.port} (uvicorn, ASGI; {mcp_text})")
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        workers=1,
        proxy_headers=True,
        lifespan="on",
        log_level="warning",
        access_log=False,
        server_header=False,
        timeout_graceful_shutdown=10,
    )
    return 0


def _kommando_webb(args: argparse.Namespace) -> int:
    """Startar `floden webb` (ASGI eller trådserver) och valfri in-container auto-diskstädare."""
    from drift.auto_stadare import AutoStadareFel, starta_auto_diskstadare_om_aktiv
    from webb.api import skapa_http_server
    from webb.klientbygge import KlientByggeFel, sakerstall_klient

    if not args.ingen_bygg:
        try:
            sakerstall_klient(Path(args.konfig).resolve().parent / "webb", tvinga=args.bygg)
        except KlientByggeFel as exc:
            print(f"Kunde inte bygga webbklienten: {exc}", file=sys.stderr)
            return 1

    try:
        auto_stadare = starta_auto_diskstadare_om_aktiv(args.konfig)
    except AutoStadareFel as exc:
        print(f"Fel i konfiguration för automatisk diskstädning: {exc}", file=sys.stderr)
        return 2

    try:
        if args.server == "asgi":
            return _kor_webb_asgi(args)
        server = skapa_http_server(
            host=args.host,
            port=args.port,
            testsvit_rot=args.rot,
            konfig_fil=args.konfig,
        )
        print(f"Floden körs på http://{args.host}:{args.port}  (Ctrl+C avslutar)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    finally:
        if auto_stadare is not None:
            auto_stadare.stoppa()


def _los_cli_rot(sokvag: str) -> Path:
    """Löser en katalogsökväg för CLI: absolut direkt, annars CWD (med fallback till reporot)."""
    p = Path(sokvag)
    if p.is_absolute():
        return p
    cwd_p = Path.cwd() / p
    if cwd_p.exists():
        return cwd_p
    from lantmateriet.nycklar import _lokal_konfig_och_rot

    _, rot = _lokal_konfig_och_rot()
    if rot is not None and (rot / p).exists():
        return rot / p
    return cwd_p


def _hitta_underparser_action(
    parser: argparse.ArgumentParser,
) -> Any:
    """Hittar `_SubParsersAction` på en befintlig argparse-underparser."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    raise RuntimeError(f"Parsern '{parser.prog}' saknar underkommandon.")


def _registrera_geografi_och_projekt_tillagg(subparsers: Any) -> None:
    """Lägger till tunna CLI-steg `geografi publicera` (A7) och `projekt flytta` (A8)."""
    from geografi.modell import STANDARD_GEOROT
    from kommuner.cli import STANDARD_PROJEKTMAPP

    choices = getattr(subparsers, "choices", None)
    if not isinstance(choices, dict):
        return

    geo_parser = choices.get("geografi")
    if isinstance(geo_parser, argparse.ArgumentParser):
        geo_sub = _hitta_underparser_action(geo_parser)
        mappa_parser = geo_sub.choices.get("mappa") if isinstance(geo_sub.choices, dict) else None
        if isinstance(mappa_parser, argparse.ArgumentParser):
            mappa_parser.add_argument(
                "--utkast",
                action="store_true",
                help=(
                    "Mappa som om-mappningsbart utkast (<id>@utkast, status='utkast') utan att "
                    "bränna vN (publicera senare med 'floden geografi publicera')."
                ),
            )
        pub = geo_sub.add_parser(
            "publicera",
            help="Publicera ett godkänt geografiutkast till nästa oföränderliga vN (A7).",
            description=(
                "Verifierar kvalitetsgrinden (A6), förberäknar vid behov K2-sänkgraf och "
                "horisontprofiler (A20), skapar nästa oföränderliga vN och arkiverar tidigare "
                "publicerade versioner utan att ändra deras manifest-SHA256."
            ),
        )
        pub.add_argument(
            "geografi",
            metavar="id",
            help="Geografi-id vars utkast ska publiceras, t.ex. goteborg-test.",
        )
        pub.add_argument(
            "--georot",
            default=STANDARD_GEOROT,
            help=f"Rotmapp för geografier (standard: {STANDARD_GEOROT}).",
        )
        pub.add_argument(
            "--version",
            default=None,
            help="Valfri målversion (t.ex. v2); annars väljs nästa lediga vN automatiskt.",
        )
        pub.add_argument(
            "--ingen-roktest",
            action="store_true",
            help="Hoppa över röktest i kvalitetsgrinden.",
        )
        pub.add_argument(
            "--ingen-forberakning",
            action="store_true",
            help="Hoppa över förberäkning av K2-sänkgraf och horisontprofiler vid publicering.",
        )
        pub.add_argument(
            "--tvinga-ny-grind",
            action="store_true",
            help="Kör om kvalitetsgrinden även om utkastet redan har en godkänd grind.",
        )
        pub.add_argument(
            "--villkor-kontrollerade",
            action="store_const",
            const=True,
            default=None,
            help="Markera att källvillkoren är kontrollerade vid publicering.",
        )
        pub.add_argument(
            "--json",
            action="store_true",
            help="Skriv ut resultatet som JSON.",
        )

        komp = geo_sub.add_parser(
            "komplettera",
            help=(
                "Fyll på nya tilläggslager (trafik/ekologi/väder/träd) "
                "utan omräkning av K1/sänkgraf/horisont."
            ),
            description=(
                "Skapar ny oföränderlig geografiversion v(N+1) ur en publicerad <id>@vN genom att "
                "enbart bygga begärda tilläggslager och kopiera oförändrade SHA-256-pekare för "
                "k1_rutnat, sankgraf_k2, horisont och radata (0 omräkning)."
            ),
        )
        komp.add_argument(
            "ref",
            metavar="id@vN",
            help="Befintlig publicerad geografi att komplettera, t.ex. goteborg-centrum@v1.",
        )
        komp.add_argument(
            "--georot",
            default=STANDARD_GEOROT,
            help=f"Rotmapp för geografier (standard: {STANDARD_GEOROT}).",
        )
        komp.add_argument(
            "--ny-version",
            default=None,
            help="Valfri målversion (t.ex. v2); annars väljs nästa lediga vN automatiskt.",
        )
        komp.add_argument(
            "--trafik-fil",
            default=None,
            help="Valfri trafikfil (GeoPackage eller CSV) för lager.trafik.",
        )
        komp.add_argument(
            "--hamta-trafikverket",
            action="store_true",
            help="Hämta NVDB-vägnät från Trafikverket Öppet API till lager.trafik.",
        )
        komp.add_argument(
            "--trafik-fran-baskarta",
            action="store_true",
            help="Bygg klickbara väglänkar utan påhittat ÅDT ur geografins gator.gpkg.",
        )
        komp.add_argument(
            "--trafikverket-nyckel",
            default=None,
            help="Valfri API-nyckel för Trafikverket (annars miljö/konfig/nyckelförråd).",
        )
        komp.add_argument(
            "--hamta-skyddad-natur",
            action="store_true",
            help=(
                "Hämta Naturvårdsverket WFS + Skogsstyrelsen ArcGIS REST "
                "(+ VMI) till lager.skyddad_natur."
            ),
        )
        komp.add_argument(
            "--nmd",
            dest="nmd_fil",
            default=None,
            help="Lokal NMD-GeoTIFF (Naturvårdsverket CC0) för lager.nmd.",
        )
        komp.add_argument(
            "--vmi",
            dest="vmi_fil",
            default=None,
            help="Lokal VMI-fil (.gpkg/.shp) för lager.vmi.",
        )
        komp.add_argument(
            "--vmi-lan",
            default=None,
            help="VMI-länskatalog på Naturvårdsverket (t.ex. O_VastraGotaland).",
        )
        komp.add_argument(
            "--hamta-vader-luft",
            action="store_true",
            help="Hämta SMHI MetObs/STRÅNG och urban bakgrundsluft till lager.vader_luft.",
        )
        komp.add_argument(
            "--luft-bakgrund-fil",
            default=None,
            help="Lokal bakgrundsluftfil för urban bakgrund i lager.vader_luft.",
        )
        komp.add_argument(
            "--hamta-artfynd",
            action="store_true",
            help="Hämta publika artfynd via SLU Artdatabanken SOS med hård OSL-spärr.",
        )
        komp.add_argument(
            "--artdatabanken-nyckel",
            default=None,
            help="Valfri API-nyckel för SLU Artdatabanken (annars miljö/konfig/nyckelförråd).",
        )
        komp.add_argument(
            "--trad",
            dest="trad_fil",
            default=None,
            help="Lokal trädpunktsfil (.gpkg/.shp/.geojson) för lager.tradpunkter.",
        )
        komp.add_argument(
            "--trad-natverk",
            default=None,
            help=(
                "Nätverk vars fältkonfiguration används vid inläsning av --trad "
                "(standard: adellov-nacka)."
            ),
        )
        komp.add_argument(
            "--konto",
            default=None,
            help="Valfritt konto-id för nyckelförråd (Trafikverket/SLU Artdatabanken).",
        )
        komp.add_argument(
            "--villkor-kontrollerade",
            action="store_true",
            help="Bekräfta att villkoren för nya tilläggslager är kontrollerade (K38).",
        )
        komp.add_argument(
            "--json",
            action="store_true",
            help="Skriv ut resultatet som JSON.",
        )

        hs3 = geo_sub.add_parser(
            "hamta-s3",
            help="Hämta och registrera en Colab-byggd S3-stadsgeografi från objektlagringen.",
            description=(
                "Hämtar manifest.json, rutindex.json, oppenhet.toml och extra _lager/<sha>/ "
                "för en öppen S3-stadsgeografi (K38 fail-closed + SHA-256) och registrerar den "
                "i lokal geo-rot."
            ),
        )
        hs3.add_argument(
            "ref",
            metavar="id@vN",
            help="Geografireferens att hämta från S3, t.ex. goteborg-centrum@v1.",
        )
        hs3.add_argument(
            "--kommun",
            required=True,
            help="Kommun-id under S3-prefixet geografi/<kommun>/ (t.ex. goteborg).",
        )
        hs3.add_argument(
            "--georot",
            default=STANDARD_GEOROT,
            help=f"Lokal rotmapp för geografier (standard: {STANDARD_GEOROT}).",
        )
        hs3.add_argument(
            "--skriv-over",
            action="store_true",
            help="Skriv över om versionen redan finns lokalt i --georot.",
        )
        hs3.add_argument(
            "--ej-publicera",
            action="store_true",
            help="Sätt inte status.json till 'publicerad' och arkivera inte äldre versioner.",
        )
        hs3.add_argument(
            "--json",
            action="store_true",
            help="Skriv ut resultatet som JSON.",
        )

        fbs = geo_sub.add_parser(
            "forberakna-stad",
            help=(
                "Bygg och ladda upp återupptagbar S3-stadsgeografi "
                "(K1 v2 + Rust sankgraf_k2 + GPU/CPU horisont)."
            ),
            description=(
                "Kör 2-fas stadsgeografi-byggaren (`geografi.stadsbatch.kor_stadsbatch`) för en "
                "verifierat öppen kommun (K38 fail-closed): Fas 1 bygger K1 v2 + inbränd NMD + "
                "Rust sankgraf_k2, Fas 2 bygger GPU/CPU horisont och Fas 3 publicerar "
                "rutindex.json, manifest.json, oppenhet.toml och öppna tilläggslager till S3."
            ),
        )
        fbs.add_argument(
            "--kommun",
            required=True,
            help="Öppen kommun i data/kommuner/<id>.toml (t.ex. goteborg).",
        )
        fbs.add_argument(
            "--omrade",
            default=None,
            help="Områdesnamn ur kommunfilen [omraden.<namn>] (t.ex. centrum-5km).",
        )
        fbs.add_argument(
            "--omrade-fil",
            default=None,
            help="Valfri GeoJSON/GeoPackage-fil som definierar området i stället för [omraden].",
        )
        fbs.add_argument(
            "--geografi-id",
            default=None,
            help="Geografi-id (standard: <kommun>-centrum).",
        )
        fbs.add_argument(
            "--version",
            default="v1",
            help="Versionsnummer på formen v1, v2, ... (standard: v1).",
        )
        fbs.add_argument(
            "--georot",
            "--geo-rot",
            dest="georot",
            default=STANDARD_GEOROT,
            help=(
                "Lokal geo-rot för manifest.json, rutindex.json och _filcache "
                f"(standard: {STANDARD_GEOROT})."
            ),
        )
        fbs.add_argument(
            "--fas",
            choices=("alla", "fas1", "fas2", "k1"),
            default="alla",
            help=(
                "Vilka faser som körs: 'alla' (K1 + sankgraf + horisont), 'fas1' (K1 + sankgraf), "
                "'fas2' (horisont på befintliga K1-rutor) eller 'k1' (endast K1)."
            ),
        )
        fbs.add_argument(
            "--enhet",
            choices=("auto", "cuda", "cpu"),
            default="auto",
            help="Beräkningsenhet för horisont (standard: auto).",
        )
        fbs.add_argument(
            "--max-rutor",
            type=int,
            default=None,
            help="Begränsa antal 500 m-rutor (t.ex. rökprov).",
        )
        fbs.add_argument(
            "--tvinga-omrakning",
            action="store_true",
            help="Räkna om rutor även om SHA-256 redan matchar i S3.",
        )
        fbs.add_argument(
            "--ateranvand-horisont",
            default=None,
            help=(
                "Återanvänd verifierad Fas 2-horisont från en tidigare version (t.ex. 'v5') "
                "utan att räkna om GPU-horisonten när enbart hydrologi/K1 uppdateras."
            ),
        )
        fbs.add_argument(
            "--versionerade-s3-nycklar",
            action="store_true",
            help=(
                "Skriv K1/sankgraf_k2 (och ev. ny horisont) under versionsprefix "
                "geografi/<kommun>/<rut_id>/<version>/... utan att röra tidigare versioner."
            ),
        )
        fbs.add_argument(
            "--tillat-horisont-vid-dem-diff",
            action="store_true",
            help=(
                "Tillåt återanvändning av --ateranvand-horisont trots uppdaterad "
                "terrang.tif (t.ex. vatten-/broöppningar); loggas öppet i manifest.json."
            ),
        )
        fbs.add_argument(
            "--torrkor",
            action="store_true",
            help="Lista rutor och parametrar utan att bygga eller ladda upp.",
        )
        fbs.add_argument(
            "--rutstorlek-m",
            type=float,
            default=500.0,
            help="Rutstorlek i meter (standard: 500).",
        )
        fbs.add_argument(
            "--upplosning-m",
            type=float,
            default=None,
            help="Valfri K1-upplösning i meter (standard: kommunfilens värde).",
        )
        fbs.add_argument(
            "--azimutriktningar",
            type=int,
            default=None,
            help="Antal azimutriktningar K för horisont (standard: kommunfilens värde).",
        )
        fbs.add_argument(
            "--hojd-max-m",
            type=float,
            default=None,
            help="Max hinderhöjd i meter för dagsljusets påverkansradie.",
        )
        fbs.add_argument(
            "--h-min-grader",
            type=float,
            default=None,
            help="Minsta solhöjd i grader för dagsljusets påverkansradie.",
        )
        fbs.add_argument(
            "--nmd-fil",
            default=None,
            help="Valfri lokal NMD-GeoTIFF för inbränning i markslag.tif och lager.nmd.",
        )
        fbs.add_argument(
            "--vmi-fil",
            default=None,
            help="Valfri lokal VMI-fil (.gpkg/.shp) för lager.vmi.",
        )
        fbs.add_argument(
            "--vmi-lan",
            default=None,
            help="Valfri VMI-länskatalog på Naturvårdsverket (t.ex. O_VastraGotaland).",
        )
        fbs.add_argument(
            "--trafik-fil",
            default=None,
            help="Valfri öppen trafikfil (.csv/.gpkg) för lager.trafik.",
        )
        fbs.add_argument(
            "--trafik-fran-baskarta",
            action="store_true",
            help="Bygg klickbara väglänkar utan påhittat ÅDT ur baskartans gator.gpkg.",
        )
        fbs.add_argument(
            "--hamta-vader-luft",
            action="store_true",
            help="Hämta SMHI + urban bakgrundsluft i Fas 3.",
        )
        fbs.add_argument(
            "--hamta-skyddad-natur",
            action="store_true",
            help="Hämta Naturvårdsverket WFS + Skogsstyrelsen + VMI i Fas 3.",
        )
        fbs.add_argument(
            "--k1-kalla-rot",
            default=None,
            help="Valfri lokal katalog med förberedda K1-rutor att utgå ifrån.",
        )
        fbs.add_argument(
            "--lagring",
            choices=("s3", "lokal"),
            default="s3",
            help="Objektlagringstyp (standard: s3; använd 'lokal' med --utdata för lokalt test).",
        )
        fbs.add_argument(
            "--utdata",
            default=None,
            help="Lokal bucket-mapp när --lagring lokal används.",
        )
        fbs.add_argument(
            "--json",
            action="store_true",
            help="Skriv ut resultatet som JSON.",
        )

    proj_parser = choices.get("projekt")
    if isinstance(proj_parser, argparse.ArgumentParser):
        proj_sub = _hitta_underparser_action(proj_parser)
        fl = proj_sub.add_parser(
            "flytta",
            help=(
                "Flytta ett projekt till en ny geografiversion med deterministisk "
                "nuläges-diff (A8)."
            ),
            description=(
                "Torrkör eller flyttar ett projekt till en ny geografiversion (<id>@vN), "
                "visar deterministisk nuläges-diff inom avgränsningen och bevarar ritade "
                "K50-scenarier orörda."
            ),
        )
        fl.add_argument(
            "projekt_id",
            help="Projekt-id (katalog under --projektrot).",
        )
        fl.add_argument(
            "--till",
            required=True,
            metavar="GEOGRAFI@VN",
            help="Målgeografi i formatet <id>@v<nummer>, t.ex. goteborg-test@v2.",
        )
        fl.add_argument(
            "--torrkor",
            action="store_true",
            help="Visa nuläges-diff utan att ändra projekt.json eller frågefiler.",
        )
        fl.add_argument(
            "--projektrot",
            "--projektmapp",
            dest="projektrot",
            default=STANDARD_PROJEKTMAPP,
            help=f"Rotmapp för projekt (standard: {STANDARD_PROJEKTMAPP}).",
        )
        fl.add_argument(
            "--georot",
            default=STANDARD_GEOROT,
            help=f"Rotmapp för geografier (standard: {STANDARD_GEOROT}).",
        )
        fl.add_argument(
            "--utford-av",
            default=None,
            help="Valfritt konto-id som loggas i flyttlogg (inga personuppgifter).",
        )
        fl.add_argument(
            "--utan-skyfall",
            action="store_true",
            help="Hoppa över snabb skyfallsjämförelse i nuläges-diffen.",
        )
        fl.add_argument(
            "--regn-mm",
            type=float,
            default=None,
            help="Valfritt regndjup i mm för skyfallsjämförelsen i nuläges-diffen.",
        )
        fl.add_argument(
            "--json",
            action="store_true",
            help="Skriv ut resultatet som JSON.",
        )


def _kor_geografi_publicera_kommando(args: argparse.Namespace) -> int:
    """Tunt CLI-steg för `floden geografi publicera <id>` → `geografi.modell.publicera_utkast`."""
    from geografi.modell import GeografiFel, publicera_utkast

    try:
        geo_rot = _los_cli_rot(args.georot)
        res = publicera_utkast(
            geo_rot,
            args.geografi,
            version=args.version,
            kor_roktest=not bool(args.ingen_roktest),
            tvinga_ny_grind=bool(args.tvinga_ny_grind),
            forberakna=not bool(args.ingen_forberakning),
            villkor_kontrollerade=args.villkor_kontrollerade,
            skriv=lambda _rad: None,
        )
    except (GeografiFel, ValueError, OSError) as exc:
        print(f"Fel vid publicering av geografi: {exc}", file=sys.stderr)
        return 2

    payload: dict[str, Any] = {
        "ref": res.ref,
        "version": res.version,
        "status": res.status,
        "manifest_fil": str(res.manifest_fil),
        "manifest_sha256": res.manifest_sha256,
        "arkiverade_versioner": list(res.arkiverade_versioner),
        "oppen_for_mcp": res.oppen_for_mcp,
        "kvalitetsgrind": res.kvalitetsgrind,
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    ark_text = ", ".join(res.arkiverade_versioner) if res.arkiverade_versioner else "inga"
    print(f"Publicerad geografi: {res.ref} (status: {res.status})")
    print(f"Ny version: {res.version}")
    print(f"Manifestfil: {res.manifest_fil}")
    print(f"Manifest SHA-256: {res.manifest_sha256}")
    print(f"Öppen för MCP: {'ja' if res.oppen_for_mcp else 'nej'}")
    print(f"Arkiverade tidigare versioner: {ark_text}")
    return 0


def _kor_geografi_komplettera_kommando(args: argparse.Namespace) -> int:
    """Tunt CLI-steg för `floden geografi komplettera <id@vN>`."""
    from geografi.komplettera import komplettera_geografi
    from geografi.modell import GeografiFel
    from lantmateriet.nycklar import _lokal_konfig_och_rot

    try:
        geo_rot = _los_cli_rot(args.georot)
        konfig, konfig_rot = _lokal_konfig_och_rot()
        res = komplettera_geografi(
            geo_rot,
            args.ref,
            trafik_fil=Path(args.trafik_fil) if args.trafik_fil else None,
            hamta_trafikverket=bool(args.hamta_trafikverket),
            trafik_fran_baskarta=bool(args.trafik_fran_baskarta),
            trafikverket_nyckel=args.trafikverket_nyckel,
            nmd_fil=Path(args.nmd_fil) if args.nmd_fil else None,
            vmi_fil=Path(args.vmi_fil) if args.vmi_fil else None,
            vmi_lan=args.vmi_lan,
            hamta_skyddad_natur=bool(args.hamta_skyddad_natur),
            hamta_artfynd=bool(args.hamta_artfynd),
            artdatabanken_nyckel=args.artdatabanken_nyckel,
            hamta_vader_luft=bool(args.hamta_vader_luft),
            luft_bakgrund_fil=Path(args.luft_bakgrund_fil) if args.luft_bakgrund_fil else None,
            trad_fil=Path(args.trad_fil) if args.trad_fil else None,
            trad_natverk=args.trad_natverk,
            villkor_kontrollerade=bool(args.villkor_kontrollerade),
            ny_version=args.ny_version,
            konto_id=args.konto,
            konfig=konfig,
            konfig_fil=(konfig_rot / "config.toml") if konfig_rot is not None else None,
            konfig_rot=konfig_rot,
            skriv=(lambda _rad: None) if args.json else print,
        )
    except (GeografiFel, ValueError, OSError) as exc:
        print(f"Fel vid komplettering av geografi: {exc}", file=sys.stderr)
        return 2

    payload: dict[str, Any] = {
        "ref": res.ref,
        "bas_ref": res.bas_ref,
        "bas_version": res.bas_version,
        "version": res.version,
        "status": res.status,
        "manifest_fil": str(res.manifest_fil),
        "manifest_sha256": res.manifest_sha256,
        "andrade_lager": list(res.andrade_lager),
        "bevarade_lager": list(res.bevarade_lager),
        "arkiverade_versioner": list(res.arkiverade_versioner),
        "oppen_for_mcp": res.oppen_for_mcp,
        "varningar": list(res.varningar),
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    ark_text = ", ".join(res.arkiverade_versioner) if res.arkiverade_versioner else "inga"
    print(f"Kompletterad geografi: {res.ref} (bas: {res.bas_ref}, 0 omräkning)")
    print(f"Ändrade tilläggslager: {', '.join(res.andrade_lager)}")
    print(f"Bevarade lager (oförändrad SHA-256): {', '.join(res.bevarade_lager)}")
    print(f"Manifestfil: {res.manifest_fil}")
    print(f"Manifest SHA-256: {res.manifest_sha256}")
    print(f"Öppen för MCP: {'ja' if res.oppen_for_mcp else 'nej'}")
    print(f"Arkiverade tidigare versioner: {ark_text}")
    for varning in res.varningar:
        print(f"Varning: {varning}")
    return 0


def _kor_geografi_hamta_s3_kommando(args: argparse.Namespace) -> int:
    """Tunt CLI-steg för `floden geografi hamta-s3 <id@vN> --kommun <kommun>`."""
    from geografi.modell import GeografiFel, tolka_ref
    from geografi.s3_hamta import hamta_stadsgeografi_fran_s3
    from lantmateriet.nycklar import _lokal_konfig_och_rot

    try:
        geo_id, version = tolka_ref(str(args.ref).strip(), tillat_utkast=False)
        geo_rot = _los_cli_rot(args.georot)
        konfig, _ = _lokal_konfig_och_rot()
        res = hamta_stadsgeografi_fran_s3(
            geo_id,
            version,
            kommun=str(args.kommun).strip(),
            geo_rot=geo_rot,
            konfig=konfig,
            skriv_over=bool(args.skriv_over),
            publicera=not bool(args.ej_publicera),
        )
    except (GeografiFel, ValueError, OSError) as exc:
        print(f"Fel vid hämtning av S3-stadsgeografi: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(res.till_dict(), indent=2, ensure_ascii=False))
        return 0

    print(f"Hämtad S3-stadsgeografi: {res.ref} (kommun: {res.kommun}, status: {res.status})")
    print(f"Antal rutor i rutindex: {res.antal_rutor} (SHA-256: {res.rutindex_sha256[:12]})")
    print(f"Manifestfil: {res.manifest_fil} (SHA-256: {res.manifest_sha256[:12]})")
    if res.hamtade_lager:
        print(f"Hämtade tilläggslager: {', '.join(res.hamtade_lager)}")
    if res.cache_traffade_lager:
        print(f"Återanvända lokala tilläggslager: {', '.join(res.cache_traffade_lager)}")
    if res.arkiverade_versioner:
        print(f"Arkiverade tidigare versioner: {', '.join(res.arkiverade_versioner)}")
    return 0


def _kor_geografi_forberakna_stad_kommando(args: argparse.Namespace) -> int:
    """Tunt CLI-steg för `floden geografi forberakna-stad` → `stadsbatch.kor_stadsbatch`."""
    from dataclasses import fields as dataclass_fields
    from dataclasses import replace

    from gemensamt.objektlagring import (
        LokalLagring,
        ObjektLagring,
        ObjektLagringFel,
        las_lagring_konfig,
        skapa_lagring,
    )
    from geografi.modell import GeografiFel
    from geografi.stadsbatch import StadsbatchKonfig, kor_stadsbatch
    from lantmateriet.nycklar import _lokal_konfig_och_rot

    try:
        geo_rot = _los_cli_rot(args.georot)
        konfig, konfig_rot = _lokal_konfig_och_rot()
        kommun_id = str(args.kommun).strip()
        geografi_id = str(args.geografi_id).strip() if args.geografi_id else f"{kommun_id}-centrum"

        fas = str(args.fas)
        bygg_sankgraf = fas in ("alla", "fas1")
        bygg_horisont = fas in ("alla", "fas2")

        objektlagring: ObjektLagring
        if args.lagring == "lokal":
            utdata_rot = Path(args.utdata) if args.utdata else (geo_rot / "_lokal_s3")
            objektlagring = LokalLagring(utdata_rot)
        else:
            lk = las_lagring_konfig(konfig)
            if lk.typ != "s3":
                lk = replace(lk, typ="s3")
            objektlagring = skapa_lagring(lk)

        sb_kwargs: dict[str, Any] = {
            "kommun_id": kommun_id,
            "geografi_id": geografi_id,
            "omrade_namn": args.omrade,
            "version": str(args.version).strip(),
            "geo_rot": geo_rot,
            "enhet": args.enhet,
            "rutstorlek_m": float(args.rutstorlek_m),
            "upplosning_m": args.upplosning_m,
            "azimutriktningar": args.azimutriktningar,
            "hojd_max_m": args.hojd_max_m,
            "h_min_grader": args.h_min_grader,
            "bygg_sankgraf": bygg_sankgraf,
            "bygg_horisont": bygg_horisont,
            "torrkor": bool(args.torrkor),
            "max_rutor": args.max_rutor,
            "k1_kalla_rot": Path(args.k1_kalla_rot) if args.k1_kalla_rot else None,
            "nmd_fil": Path(args.nmd_fil) if args.nmd_fil else None,
            "vmi_fil": Path(args.vmi_fil) if args.vmi_fil else None,
            "vmi_lan": args.vmi_lan,
            "trafik_fil": Path(args.trafik_fil) if args.trafik_fil else None,
            "trafik_fran_baskarta": bool(args.trafik_fran_baskarta),
            "hamta_vader_luft": bool(args.hamta_vader_luft),
            "hamta_skyddad_natur": bool(args.hamta_skyddad_natur),
            "omrade_fil": Path(args.omrade_fil) if args.omrade_fil else None,
            "kommun_rot": konfig_rot,
        }
        tillgangliga_falt = {f.name for f in dataclass_fields(StadsbatchKonfig)}
        if "tvinga_omrakning" in tillgangliga_falt:
            sb_kwargs["tvinga_omrakning"] = bool(args.tvinga_omrakning)
        if "horisont_fran_version" in tillgangliga_falt and args.ateranvand_horisont is not None:
            sb_kwargs["horisont_fran_version"] = str(args.ateranvand_horisont)
        if "versionerade_s3_nycklar" in tillgangliga_falt:
            sb_kwargs["versionerade_s3_nycklar"] = bool(args.versionerade_s3_nycklar)
        if "tillat_horisont_vid_dem_diff" in tillgangliga_falt:
            sb_kwargs["tillat_horisont_vid_dem_diff"] = bool(args.tillat_horisont_vid_dem_diff)

        sb_konfig = StadsbatchKonfig(**sb_kwargs)
        res = kor_stadsbatch(
            sb_konfig,
            objektlagring=objektlagring,
            skriv=(lambda _rad: None) if args.json else print,
        )
    except (GeografiFel, ObjektLagringFel, ValueError, OSError) as exc:
        print(f"Fel vid stadsförberäkning: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(res.till_dict(), indent=2, ensure_ascii=False))
        return 0

    print(
        f"Stadsgeografi {res.ref} ({res.kommun}, {res.berakningsplats}): "
        f"{res.antal_rutor} rutor "
        f"(K1 {res.k1_byggda}/{res.k1_hoppade}, "
        f"sänkgraf {res.sankgraf_byggda}/{res.sankgraf_hoppade}, "
        f"horisont {res.horisont_byggda}/{res.horisont_hoppade})."
    )
    if res.manifest_fil is not None:
        print(f"Manifest: {res.manifest_fil} (SHA-256: {res.manifest_sha256})")
    return 0


def _formatera_valfritt_m(varde: Any) -> str:
    if isinstance(varde, int | float) and math.isfinite(float(varde)):
        return f"{float(varde):.4f} m"
    return "–"


def _skriv_projektflytt_diff(
    diff_dict: dict[str, Any],
    *,
    torrkor: bool,
    antal_flyttar: int | None = None,
    regenererade_fragor: Sequence[str] = (),
) -> None:
    rubrik = "Torrkörning projektflytt" if torrkor else "Projekt flyttat"
    pid = diff_dict["projekt_id"]
    fran_ref = diff_dict["fran_geografi"]
    till_ref = diff_dict["till_geografi"]
    fran_sha = diff_dict.get("fran_sha256") or "–"
    till_sha = diff_dict["till_sha256"]

    print(f"{rubrik}: {pid} ({fran_ref} → {till_ref})")
    print(f"Manifest SHA-256: {fran_sha} → {till_sha}")
    if diff_dict.get("samma_geografi"):
        print("Status: projektet pekar redan på samma geografiversion och manifest-SHA256.")
    if diff_dict.get("geometri_oforandrad"):
        print("Snabbspår: K1-rutnät och geometri oförändrade (0 omräkning, cacher bevaras).")
        for post in diff_dict.get("andrade_tillaggslager", ()):
            print(f"  Tilläggslager {post['lager']} ({post['status']}): {post['sammanfattning']}")

    bygg = diff_dict["byggnader"]
    b_delta = int(bygg["delta"])
    b_detalj = ""
    if bygg.get("tillagda_ids") or bygg.get("borttagna_ids"):
        b_detalj = (
            f" (+{len(bygg.get('tillagda_ids', []))} tillagda, "
            f"-{len(bygg.get('borttagna_ids', []))} borttagna)"
        )
    print(
        f"Byggnader inom avgränsningen: {bygg['fore']} → {bygg['efter']} "
        f"(Δ {b_delta:+d}){b_detalj}"
    )

    mh = diff_dict["markhojd"]
    print(
        f"Markhöjd Δz ({mh['antal_celler']} celler): "
        f"median {_formatera_valfritt_m(mh.get('median_m'))}, "
        f"p95 |Δz| {_formatera_valfritt_m(mh.get('p95_abs_m'))}, "
        f"max |Δz| {_formatera_valfritt_m(mh.get('max_abs_m'))}"
    )
    if mh.get("nan_fore", 0) or mh.get("nan_efter", 0):
        print(f"NaN i markhöjd inom avgränsningen: {mh['nan_fore']} → {mh['nan_efter']} celler")

    sf = diff_dict["skyfall"]
    if sf.get("beraknad"):
        print(
            f"Skyfall ({sf['regn_mm']:g} mm): "
            f"maxdjup {sf['max_djup_fore_m']:.4f} → {sf['max_djup_efter_m']:.4f} m "
            f"(Δ {sf['delta_max_djup_m']:+.4f} m), "
            f"yta ≥ 20 cm {sf['yta_over_0_2m_fore_m2']:.2f} → "
            f"{sf['yta_over_0_2m_efter_m2']:.2f} m² "
            f"(Δ {sf['delta_yta_over_0_2m_m2']:+.2f} m²)"
        )
    else:
        orsak = sf.get("orsak_ej_beraknad") or "ej tillgänglig"
        print(f"Skyfall: ej beräknad ({orsak})")

    for varning in diff_dict.get("varningar", ()):
        print(f"Varning: {varning}")

    if not torrkor and antal_flyttar is not None:
        fragor_text = ", ".join(regenererade_fragor) if regenererade_fragor else "inga"
        print(f"Flyttlogg: post #{antal_flyttar} sparad; regenererade frågefiler: {fragor_text}")


def _kor_projekt_flytta_kommando(args: argparse.Namespace) -> int:
    """Tunt CLI-steg för `floden projekt flytta <projekt_id> --till <ref> [--torrkor]`."""
    from geografi.modell import GeografiFel
    from lantmateriet.nycklar import _lokal_konfig_och_rot
    from webb.projektflytt import (
        STATUS_TORRKORT,
        ProjektflyttFel,
        flytta_projekt,
        torrkor_projektflytt,
    )

    projekt_id = str(args.projekt_id).strip()
    if not projekt_id or "/" in projekt_id or "\\" in projekt_id or projekt_id in (".", ".."):
        print(f"Fel vid projektflytt: ogiltigt projekt-id '{args.projekt_id}'.", file=sys.stderr)
        return 2

    try:
        projektrot = _los_cli_rot(args.projektrot).resolve()
        geo_rot = _los_cli_rot(args.georot)
        projekt_mapp = (projektrot / projekt_id).resolve()
        if projekt_mapp.parent != projektrot:
            raise ProjektflyttFel(f"Ogiltigt projekt-id '{args.projekt_id}'.", status_kod=400)

        if args.torrkor:
            diff = torrkor_projektflytt(
                projekt_mapp,
                geo_rot,
                args.till,
                inkluder_skyfall=not bool(args.utan_skyfall),
                regn_mm=args.regn_mm,
            )
            diff_dict = diff.till_dict()
            if args.json:
                print(
                    json.dumps(
                        {"status": STATUS_TORRKORT, "torrkor": True, **diff_dict},
                        indent=2,
                        ensure_ascii=False,
                    )
                )
                return 0
            _skriv_projektflytt_diff(diff_dict, torrkor=True)
            return 0

        _, konfig_rot = _lokal_konfig_och_rot()
        res = flytta_projekt(
            projekt_mapp,
            geo_rot,
            args.till,
            utford_av=args.utford_av,
            konfig_rot=konfig_rot,
            inkluder_skyfall=not bool(args.utan_skyfall),
            regn_mm=args.regn_mm,
        )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0
        _skriv_projektflytt_diff(
            res["diff"],
            torrkor=False,
            antal_flyttar=int(res["antal_flyttar"]),
            regenererade_fragor=res.get("regenererade_fragor", ()),
        )
        return 0
    except (ProjektflyttFel, GeografiFel, ValueError, OSError) as exc:
        print(f"Fel vid projektflytt: {exc}", file=sys.stderr)
        return 2


def main(argv: Sequence[str] | None = None) -> int:
    """Startpunkt för CLI:t `floden`."""
    parser = bygg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.kommando is None:
        parser.print_help()
        return 0
    if args.kommando == "markmodell":
        return _kor_markmodell_kommando(args)
    if args.kommando == "sankgraf":
        return _kor_sankgraf_kommando(args)
    if args.kommando == "blaytor":
        return _kor_blaytor_kommando(args)
    if args.kommando == "kor":
        return _kor_kor_kommando(args)
    if args.kommando == "testsvit":
        return _kor_testsvit_kommando(rot=args.rot, grupp=args.grupp)
    if args.kommando == "regn":
        return _kor_regn_kommando(args)
    if args.kommando == "risk":
        return _kor_risk_kommando(args)
    if args.kommando == "fraga":
        from karna.cli import kor_kommando as _kor_fraga

        return _kor_fraga(args)
    if args.kommando == "dagsljus":
        from dagsljus.cli import kor as kor_dagsljus

        return kor_dagsljus(args)
    if args.kommando == "luft":
        from luft.cli import kor as kor_luft

        return kor_luft(args)
    if args.kommando == "benchmark":
        from benchmark.cli import kor as kor_benchmark

        return kor_benchmark(args)
    if args.kommando == "demo":
        from demovarld.cli import kor as kor_demo

        return kor_demo(args)
    if args.kommando == "geografi":
        geo_cmd = getattr(args, "geografi_kommando", None)
        if geo_cmd == "publicera":
            return _kor_geografi_publicera_kommando(args)
        if geo_cmd == "komplettera":
            return _kor_geografi_komplettera_kommando(args)
        if geo_cmd == "hamta-s3":
            return _kor_geografi_hamta_s3_kommando(args)
        if geo_cmd == "forberakna-stad":
            return _kor_geografi_forberakna_stad_kommando(args)
    if args.kommando == "projekt" and getattr(args, "projekt_kommando", None) == "flytta":
        return _kor_projekt_flytta_kommando(args)
    if args.kommando in ("projekt", "geografi"):
        if (
            args.kommando == "geografi"
            and getattr(args, "geografi_kommando", None) == "mappa"
            and bool(getattr(args, "utkast", False))
        ):
            from geografi.modell import UTKAST_VERSION

            args.version = UTKAST_VERSION
        from kommuner.cli import kor as kor_kommuner

        return kor_kommuner(args)
    if args.kommando in ("data", "omrade"):
        from lantmateriet.cli import kor as kor_lantmateriet

        return kor_lantmateriet(args)
    if args.kommando == "mcp":
        from floden_mcp.cli import kor as kor_mcp

        return kor_mcp(args)
    if args.kommando == "lagring":
        from gemensamt.lagring_cli import kor as kor_lagring

        return kor_lagring(args)
    if args.kommando == "konto":
        from konto.cli import kor as kor_konto

        return kor_konto(args)
    if args.kommando == "drift":
        from drift.arbetare_cli import kor as kor_drift

        return kor_drift(args)
    if args.kommando == "forberakna":
        from karna.batch import (
            BatchFel,
            BatchKonfig,
            generera_rutor_for_omrade,
            kontrollera_dataskydd,
            kor_batch_rutor,
            skapa_k1_rutkorare,
        )

        try:
            kontrollera_dataskydd(args.dataklass)
            rutor = generera_rutor_for_omrade(
                args.omrade,
                rutstorlek_m=args.rutstorlek_m,
                overlapp_m=args.overlapp_m,
                upplosning_m=args.upplosning_m,
            )
            if args.torrkor:
                print(f"Totalt {len(rutor)} rutor för {args.omrade}:")
                for r in rutor:
                    print(f"  {r.namn}")
                return 0
            moduler = tuple(m.strip() for m in args.moduler.split(",") if m.strip())
            konfig = BatchKonfig(
                moduler=moduler,
                utdata_rot=args.utdata,
                enhet=args.enhet,
                precision=args.precision,
                dataklass=args.dataklass,
                rutstorlek_m=args.rutstorlek_m,
                overlapp_m=args.overlapp_m,
                upplosning_m=args.upplosning_m,
                max_arbetare=args.max_arbetare,
                kommun=args.kommun,
                lagring_typ=args.lagring,
                behall_radata=bool(args.behall_radata),
                indata_filer=(args.omrade,),
            )
            objektlagring = None
            if args.lagring == "s3":
                from gemensamt.konfig import KonfigFel, las_konfig
                from gemensamt.objektlagring import (
                    ObjektLagringFel,
                    las_lagring_konfig,
                    skapa_lagring,
                )

                try:
                    app_konfig: dict[str, Any] = {}
                    if args.konfig.is_file():
                        lokal_k = args.konfig.parent / "config.local.toml"
                        app_konfig = las_konfig(args.konfig, lokal_k if lokal_k.is_file() else None)
                    lk = las_lagring_konfig(app_konfig)
                    if lk.typ != "s3":
                        from dataclasses import replace

                        lk = replace(lk, typ="s3")
                    objektlagring = skapa_lagring(lk)
                except (KonfigFel, ObjektLagringFel) as exc:
                    raise BatchFel(str(exc)) from exc
            rutkorare = skapa_k1_rutkorare(args.k1_rot) if args.k1_rot is not None else None
            status = kor_batch_rutor(
                rutor, konfig, rutkorare=rutkorare, objektlagring=objektlagring
            )
        except BatchFel as exc:
            print(f"Fel vid förberäkning: {exc}", file=sys.stderr)
            return 2
        print(
            f"Förberäkning klar ({status.berakningsplats}): {len(status.klara)} beräknade, "
            f"{len(status.hoppade)} återanvända ur cache, {len(status.felade)} felade "
            f"({status.total_tid_s:.2f} s)."
        )
        return 0 if not status.felade else 1
    if args.kommando == "webb":
        return _kommando_webb(args)

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
