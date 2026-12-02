"""Hela beräkningskedjan för att bygga en K1-markmodellruta och jämförelsebild."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageDraw

from gemensamt.hash import sha256_bytes, sha256_fil
from gemensamt.manifest import FilPost, hamta_kodversion, skapa_manifest, skriv_manifest
from markmodell.brytlinjer import Brytlinje, SnapStatistik, brann_in_brytlinjer, fast_losa_andar
from markmodell.byggnadsregister import (
    ByggnadsKandidat,
    ByggnadsPost,
    ByggnadsregisterFel,
    hojdsatt_byggnader,
    kandidat_fran_byggnad,
    kandidater_underlag,
    skriv_byggnader_gpkg,
)
from markmodell.dwg import MarkslagsYta
from markmodell.hinder_oppningar import (
    BYGGNAD,
    HARDGJORT,
    SKOG,
    Byggnad,
    Oppning,
    brann_in_byggnader,
    brann_in_oppningar,
    oppning_mask_i_ruta,
)
from markmodell.interpolering import interpolera_markpunkter
from markmodell.k1_skrivare import (
    skriv_brytlinjer_gpkg,
    skriv_geotiff,
    skriv_oppningar_gpkg,
)
from markmodell.lagerprofil import Lagerprofil
from markmodell.markslagskallor import (
    SVAG_KONFIDENS,
    MarkslagKallor,
    MarkslagKallorFel,
    efter_inbranning,
    installningar_post,
    kombinera_markslag,
    rasterisera_ytor,
    ytor_sha256,
)
from markmodell.osakerhet import OsakerhetParametrar, berakna_osakerhet
from markmodell.recept import KONTRAKT_K1_V2, KallPost, MarkmodellRecept, skriv_recept
from markmodell.rutnat import Ruta, RutnatFel
from markmodell.vegetation import (
    VEGETATION_UPPLOSNING_M,
    VegetationFel,
    faktor_mot_marknat,
    vegetation_fran_laser,
)

K1_VERSION = 2


class PipelineFel(Exception):
    """Fel vid körning av markmodellens beräkningskedja."""


@dataclass(frozen=True)
class RutaResultat:
    """Resultat och sökvägar från en byggd K1-markmodellruta."""

    ruta: Ruta
    katalog: Path
    mark_z: NDArray[np.float32]
    osakerhet_z: NDArray[np.float32]
    markslag: NDArray[np.uint8]
    terrang_z: NDArray[np.float32]
    byggnader: tuple[ByggnadsPost, ...]
    vegetation_hojd_m: NDArray[np.float32] | None
    snap_statistik: SnapStatistik
    recept: MarkmodellRecept
    recept_sha256: str
    varningar: list[str]
    filer: dict[str, Path]


def _antal_per_kalla(kalla: NDArray[np.uint8]) -> dict[str, int]:
    """Antal celler per avgörande källa ur `markslag_kalla` (till run.json)."""
    return MarkslagKallor(markslag=kalla, kalla=kalla).antal_per_kalla()


def _hasha_array_och_parametrar(
    mark_punkter_e: NDArray[np.float64] | None,
    mark_punkter_n: NDArray[np.float64] | None,
    mark_punkter_z: NDArray[np.float64] | None,
    grund_z: NDArray[np.float32] | None,
    brytlinjer: Sequence[Brytlinje],
    byggnader: Sequence[Byggnad],
    oppningar: Sequence[Oppning],
) -> list[KallPost]:
    """Skapar deterministiska källposter för in-memory-indata i receptet."""
    kallor: list[KallPost] = []
    if mark_punkter_e is not None and mark_punkter_n is not None and mark_punkter_z is not None:
        buf = (
            np.ascontiguousarray(mark_punkter_e, dtype=np.float64).tobytes()
            + np.ascontiguousarray(mark_punkter_n, dtype=np.float64).tobytes()
            + np.ascontiguousarray(mark_punkter_z, dtype=np.float64).tobytes()
        )
        kallor.append(
            KallPost(roll="laser_markpunkter", kalla="minne:punktmoln", sha256=sha256_bytes(buf))
        )
    if grund_z is not None:
        buf_g = np.ascontiguousarray(grund_z, dtype=np.float32).tobytes()
        kallor.append(
            KallPost(roll="grundraster", kalla="minne:grundraster", sha256=sha256_bytes(buf_g))
        )

    bryt_json = json.dumps(
        [{"typ": b.typ, "hojd_m": b.hojd_m, "punkter": b.punkter} for b in brytlinjer],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    kallor.append(
        KallPost(roll="brytlinjer", kalla="baskarta", sha256=sha256_bytes(bryt_json))
    )

    bygg_json = json.dumps(
        [
            {
                "polygon": bg.polygon,
                "hinderhojd_m": bg.hinderhojd_m,
                "takhoyd_rh2000": bg.takhoyd_rh2000,
            }
            for bg in byggnader
        ],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    kallor.append(
        KallPost(roll="byggnader", kalla="baskarta", sha256=sha256_bytes(bygg_json))
    )

    opp_json = json.dumps(
        [
            {
                "typ": o.typ,
                "bredd_m": o.bredd_m,
                "botten_rh2000": o.botten_rh2000,
                "kalla": o.kalla,
                "linje": o.linje,
            }
            for o in oppningar
        ],
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    kallor.append(
        KallPost(roll="oppningar", kalla="oppningar", sha256=sha256_bytes(opp_json))
    )
    return kallor


def bygg_markmodell_ruta(
    ruta: Ruta,
    ut_mapp: str | Path,
    *,
    grund_z: NDArray[np.float32] | None = None,
    mark_punkter_e: NDArray[np.float64] | None = None,
    mark_punkter_n: NDArray[np.float64] | None = None,
    mark_punkter_z: NDArray[np.float64] | None = None,
    laser_klasser: NDArray[np.int32] | NDArray[np.uint8] | None = None,
    brytlinjer: Sequence[Brytlinje] = (),
    byggnader: Sequence[Byggnad] = (),
    oppningar: Sequence[Oppning] = (),
    byggnadskandidater: Sequence[ByggnadsKandidat] = (),
    byggnadshojd_fran_laser: bool = True,
    vegetation_hojd_m: NDArray[np.float32] | None = None,
    vegetation_upplosning_m: float = VEGETATION_UPPLOSNING_M,
    markslag_grund: NDArray[np.uint8] | None = None,
    markslagsytor: Sequence[MarkslagsYta] = (),
    belagd_yta_mask: NDArray[np.bool_] | None = None,
    belagd_installningar: dict[str, float] | None = None,
    ortofoto_markslag: NDArray[np.uint8] | None = None,
    ortofoto_konfidens: NDArray[np.float32] | None = None,
    standard_markslag: int = HARDGJORT,
    lagerprofil: Lagerprofil | None = None,
    punkt_tathet_per_m2: NDArray[np.float32] | None = None,
    avstand_till_punkt_m: NDArray[np.float32] | None = None,
    under_vegetation: NDArray[np.bool_] | None = None,
    skanning_alder_ar: float = 0.0,
    snaptolerans_m: float = 0.25,
    max_avstand_m: float = 3.0,
    osakerhet_parametrar: OsakerhetParametrar | None = None,
    extra_kallor: Sequence[KallPost] = (),
    kodversion: str | None = None,
    start_tid: str | None = None,
    recipient_mask: NDArray[np.bool_] | None = None,
) -> RutaResultat:
    """Kör hela markmodellkedjan för en ruta och skriver komplett K1-katalog + `run.json`.

    Antingen `grund_z` eller punktmolnet (`mark_punkter_e`, `mark_punkter_n`, `mark_punkter_z`)
    måste anges. Om punktmoln anges beräknas `grund_z`, avståndskarta och punkttäthet
    automatiskt via `interpolera_markpunkter`.

    Skriver K1 v2: utöver v1-filerna `terrang.tif` (marken före byggnader och öppningar),
    `byggnader.gpkg` (register med höjder satta mot laser klass 6) och, om vegetation kan
    härledas (laser klass 3–5) eller anges i `vegetation_hojd_m`, `vegetation.tif`.
    `byggnader` (t.ex. ur DXF) och `byggnadskandidater` (generisk källa) slås ihop.

    Markslag ur flera källor (K1 v2-tillägget `markslag_kalla.tif`): ges `markslagsytor` (DWG),
    `belagd_yta_mask` (laserintensitet) eller `ortofoto_markslag` slås de ihop med prioriteten
    baskarta > belagd yta > ortofoto > `standard_markslag` (se `markmodell.markslagskallor`) och
    `markslag_kalla.tif` skrivs. Utan dem är resultatet oförändrat. `lagerprofil` (om angiven)
    skrivs med sin sha256 i receptet. `markslag_grund` kan inte kombineras med de nya källorna.
    """
    t_start = time.perf_counter()
    mal_katalog = Path(ut_mapp) / ruta.namn
    mal_katalog.mkdir(parents=True, exist_ok=True)

    rader, kolumner = ruta.form_rc

    if mark_punkter_e is not None and mark_punkter_n is not None and mark_punkter_z is not None:
        z_bas, avst_karta, tathet_karta = interpolera_markpunkter(
            mark_punkter_e,
            mark_punkter_n,
            mark_punkter_z,
            ruta,
            max_avstand_m=max_avstand_m,
            klasser=laser_klasser,
        )
        if grund_z is not None:
            if grund_z.shape != ruta.form_rc:
                raise PipelineFel(f"grund_z har form {grund_z.shape}, förväntade {ruta.form_rc}.")
            z_bas = np.array(grund_z, dtype=np.float32, copy=True)
    elif grund_z is not None:
        if grund_z.shape != ruta.form_rc:
            raise PipelineFel(f"grund_z har form {grund_z.shape}, förväntade {ruta.form_rc}.")
        z_bas = np.array(grund_z, dtype=np.float32, copy=True)
        tathet_karta = (
            np.array(punkt_tathet_per_m2, dtype=np.float32, copy=True)
            if punkt_tathet_per_m2 is not None
            else np.full((rader, kolumner), 2.0, dtype=np.float32)
        )
        avst_karta = (
            np.array(avstand_till_punkt_m, dtype=np.float32, copy=True)
            if avstand_till_punkt_m is not None
            else np.full((rader, kolumner), 0.5, dtype=np.float32)
        )
    else:
        raise PipelineFel(
            "Antingen grund_z eller (mark_punkter_e, mark_punkter_n, mark_punkter_z) måste anges."
        )

    if punkt_tathet_per_m2 is not None:
        tathet_karta = np.array(punkt_tathet_per_m2, dtype=np.float32, copy=True)
    if avstand_till_punkt_m is not None:
        avst_karta = np.array(avstand_till_punkt_m, dtype=np.float32, copy=True)

    nya_markslagskallor = bool(markslagsytor) or (
        belagd_yta_mask is not None or ortofoto_markslag is not None
    )
    kallor_fore: MarkslagKallor | None = None
    if nya_markslagskallor:
        if markslag_grund is not None:
            raise PipelineFel(
                "markslag_grund kan inte kombineras med markslagsytor/belagd yta/ortofoto."
            )
        bas_kod, bas_konflikt, bas_osaker = rasterisera_ytor(markslagsytor, ruta)
        try:
            kallor_fore = kombinera_markslag(
                ruta.form_rc,
                baskarta_kod=bas_kod if markslagsytor else None,
                baskarta_konflikt=bas_konflikt if markslagsytor else None,
                baskarta_osaker=bas_osaker if markslagsytor else None,
                belagd_mask=belagd_yta_mask,
                ortofoto=ortofoto_markslag,
                ortofoto_konfidens=ortofoto_konfidens,
                standard=standard_markslag,
            )
        except MarkslagKallorFel as exc:
            raise PipelineFel(str(exc)) from exc
        slag = np.array(kallor_fore.markslag, dtype=np.uint8, copy=True)
    elif markslag_grund is not None:
        if markslag_grund.shape != ruta.form_rc:
            raise PipelineFel(
                f"markslag_grund har form {markslag_grund.shape}, förväntade {ruta.form_rc}."
            )
        slag = np.array(markslag_grund, dtype=np.uint8, copy=True)
    else:
        slag = np.full((rader, kolumner), HARDGJORT, dtype=np.uint8)

    # Steg 5: fäst lösa ändar på brytlinjer och bränn in 4-sammanhängande
    snappade_linjer, snap_stat = fast_losa_andar(brytlinjer, tolerans_m=snaptolerans_m)
    z_med_bryt = brann_in_brytlinjer(z_bas, ruta, snappade_linjer, snappa=False)

    # Steg 4: byggnader som hinder. Registret höjdsätts mot laser och taket brännas in platt på
    # takhojd_rh2000 (max(terräng, tak)), så att mark.tif = terrang + byggnader kan återskapas.
    terrang_z = z_med_bryt
    kandidater = [kandidat_fran_byggnad(b) for b in byggnader] + list(byggnadskandidater)
    har_punktmoln = (
        mark_punkter_e is not None and mark_punkter_n is not None and mark_punkter_z is not None
    )
    try:
        bygg_poster, bygg_varningar = hojdsatt_byggnader(
            kandidater,
            terrang_z,
            ruta,
            laser_e=mark_punkter_e if har_punktmoln else None,
            laser_n=mark_punkter_n if har_punktmoln else None,
            laser_z=mark_punkter_z if har_punktmoln else None,
            laser_klasser=laser_klasser if har_punktmoln else None,
            byggnadshojd_fran_laser=byggnadshojd_fran_laser,
        )
    except ByggnadsregisterFel as exc:
        raise PipelineFel(str(exc)) from exc
    z_med_bygg, slag = brann_in_byggnader(
        z_med_bryt, slag, ruta, [p.till_byggnad() for p in bygg_poster]
    )

    # Steg 6: trummor, portar och passager
    slag_fore_oppn = slag
    z_slut, slag = brann_in_oppningar(z_med_bygg, slag, ruta, oppningar)
    markslag_kalla: NDArray[np.uint8] | None = None
    if kallor_fore is not None:
        _, bygg_slag = brann_in_byggnader(
            np.zeros(ruta.form_rc, dtype=np.float32),
            np.zeros(ruta.form_rc, dtype=np.uint8),
            ruta,
            [p.till_byggnad() for p in bygg_poster],
        )
        inbrand = (bygg_slag == BYGGNAD) | (slag != slag_fore_oppn)
        markslag_kalla = efter_inbranning(kallor_fore, slag, inbrand).kalla

    # Steg 7: osäkerhet per cell
    under_bygg_mask = slag == BYGGNAD
    if under_vegetation is not None:
        if under_vegetation.shape != ruta.form_rc:
            raise PipelineFel(
                f"under_vegetation har form {under_vegetation.shape}, förväntade {ruta.form_rc}."
            )
        under_veg_mask = np.asarray(under_vegetation, dtype=bool)
    else:
        under_veg_mask = slag == SKOG

    osak_res = berakna_osakerhet(
        punkt_tathet_per_m2=tathet_karta,
        avstand_till_punkt_m=avst_karta,
        under_byggnad=under_bygg_mask,
        under_vegetation=under_veg_mask,
        skanning_alder_ar=skanning_alder_ar,
        parametrar=osakerhet_parametrar,
    )

    # Vegetation (K1 v2): angiven eller härledd ur laser klass 3-5
    veg_hojd: NDArray[np.float32] | None = None
    veg_ruta: Ruta | None = None
    veg_varningar: list[str] = []
    onskar_veg = vegetation_hojd_m is not None or (
        har_punktmoln
        and laser_klasser is not None
        and bool(np.any(np.isin(np.asarray(laser_klasser), (3, 4, 5))))
    )
    if onskar_veg:
        try:
            faktor_mot_marknat(ruta, vegetation_upplosning_m)
            veg_ruta = replace(ruta, upplosning_m=vegetation_upplosning_m)
        except (VegetationFel, RutnatFel) as exc:
            if vegetation_hojd_m is not None:
                raise PipelineFel(f"Vegetationsrutnätet passar inte rutan: {exc}") from exc
            veg_varningar.append(f"vegetation.tif hoppades över: {exc}")
    if veg_ruta is not None:
        if vegetation_hojd_m is not None:
            if vegetation_hojd_m.shape != veg_ruta.form_rc:
                raise PipelineFel(
                    f"vegetation_hojd_m har form {vegetation_hojd_m.shape}, "
                    f"förväntade {veg_ruta.form_rc}."
                )
            veg_hojd = np.array(vegetation_hojd_m, dtype=np.float32, copy=True)
        else:
            assert mark_punkter_e is not None and mark_punkter_n is not None
            assert mark_punkter_z is not None and laser_klasser is not None
            veg_hojd = vegetation_fran_laser(
                mark_punkter_e,
                mark_punkter_n,
                mark_punkter_z,
                laser_klasser,
                terrang_z,
                ruta,
                upplosning_m=vegetation_upplosning_m,
                bort_mask=slag == BYGGNAD,
            )
    bygg_varningar = [*bygg_varningar, *veg_varningar]

    # Steg 9: skriv K1-filer
    mark_tif = skriv_geotiff(mal_katalog / "mark.tif", z_slut, ruta, nodata=-9999.0)
    osakerhet_tif = skriv_geotiff(
        mal_katalog / "osakerhet.tif", osak_res.sigma_z_m, ruta, nodata=-9999.0
    )
    markslag_tif = skriv_geotiff(mal_katalog / "markslag.tif", slag, ruta, nodata=0)
    terrang_tif = skriv_geotiff(mal_katalog / "terrang.tif", terrang_z, ruta, nodata=-9999.0)
    byggnader_gpkg = skriv_byggnader_gpkg(
        mal_katalog / "byggnader.gpkg", bygg_poster, ruta.yttre_bbox
    )
    vegetation_tif: Path | None = None
    if veg_hojd is not None and veg_ruta is not None:
        vegetation_tif = skriv_geotiff(
            mal_katalog / "vegetation.tif", veg_hojd, veg_ruta, nodata=-9999.0
        )
    elif (mal_katalog / "vegetation.tif").exists():
        (mal_katalog / "vegetation.tif").unlink()  # gammal fil från en tidigare körning
    kalla_tif: Path | None = None
    if markslag_kalla is not None:
        kalla_tif = skriv_geotiff(
            mal_katalog / "markslag_kalla.tif", markslag_kalla, ruta, nodata=255
        )
    elif (mal_katalog / "markslag_kalla.tif").exists():
        (mal_katalog / "markslag_kalla.tif").unlink()  # gammal fil från en tidigare körning
    brytlinjer_gpkg = skriv_brytlinjer_gpkg(
        mal_katalog / "brytlinjer.gpkg", snappade_linjer, ruta
    )
    oppningar_gpkg = skriv_oppningar_gpkg(mal_katalog / "oppningar.gpkg", oppningar, ruta)
    recipient_tif: Path | None = None
    rec_arr: NDArray[np.bool_] | None = None
    if recipient_mask is not None:
        rec_arr = np.asarray(recipient_mask, dtype=bool).copy()
        if rec_arr.shape != ruta.form_rc:
            raise PipelineFel(
                f"recipient_mask har form {rec_arr.shape}, förväntade {ruta.form_rc}."
            )
        for opp in oppningar:
            if opp.kalla != "baskarta_bro":
                continue
            traff = oppning_mask_i_ruta(opp, ruta)
            if traff is None:
                continue
            omask, (or0, or1, ok0, ok1) = traff
            # Kontrollera 4-grannskap (inkl. 1 cell utanför subfönstret) mot befintlig recipient.
            pr0, pr1 = max(0, or0 - 1), min(rader, or1 + 1)
            pk0, pk1 = max(0, ok0 - 1), min(kolumner, ok1 + 1)
            sub_rec = rec_arr[pr0:pr1, pk0:pk1]
            if np.any(sub_rec):
                from scipy import ndimage

                dil_rec = ndimage.binary_dilation(
                    sub_rec, structure=ndimage.generate_binary_structure(2, 1)
                )
                lo_r, hi_r = or0 - pr0, or1 - pr0
                lo_k, hi_k = ok0 - pk0, ok1 - pk0
                if np.any(omask & dil_rec[lo_r:hi_r, lo_k:hi_k]):
                    rec_arr[or0:or1, ok0:ok1] |= omask
        recipient_tif = skriv_geotiff(
            mal_katalog / "recipient.tif", rec_arr.astype(np.uint8), ruta, nodata=255
        )
    elif (mal_katalog / "recipient.tif").exists():
        (mal_katalog / "recipient.tif").unlink()

    ver = kodversion if kodversion is not None else hamta_kodversion()
    kallor = _hasha_array_och_parametrar(
        mark_punkter_e,
        mark_punkter_n,
        mark_punkter_z,
        grund_z,
        brytlinjer,
        byggnader,
        oppningar,
    ) + list(extra_kallor)
    if rec_arr is not None:
        kallor.append(
            KallPost(
                roll="recipient_mask",
                kalla="in_memory:recipient_mask",
                sha256=sha256_bytes(np.ascontiguousarray(rec_arr, dtype=np.uint8).tobytes()),
            )
        )
    if byggnadskandidater:
        kallor.append(
            KallPost(
                roll="byggnadskandidater",
                kalla="byggnadskalla",
                sha256=sha256_bytes(kandidater_underlag(byggnadskandidater).encode("utf-8")),
            )
        )
    if har_punktmoln and laser_klasser is not None:
        kallor.append(
            KallPost(
                roll="laser_klasser",
                kalla="minne:punktmoln",
                sha256=sha256_bytes(np.ascontiguousarray(laser_klasser, dtype=np.int32).tobytes()),
            )
        )
    if vegetation_hojd_m is not None:
        kallor.append(
            KallPost(
                roll="vegetation_hojd",
                kalla="minne:vegetationsraster",
                sha256=sha256_bytes(np.ascontiguousarray(vegetation_hojd_m).tobytes()),
            )
        )

    if lagerprofil is not None:
        kallor.append(
            KallPost(
                roll="lagerprofil",
                kalla=f"{lagerprofil.namn}@v{lagerprofil.version}:{lagerprofil.kalla}",
                sha256=lagerprofil.sha256,
            )
        )
    if markslagsytor:
        kallor.append(
            KallPost(roll="markslagsytor", kalla="baskarta_dwg", sha256=ytor_sha256(markslagsytor))
        )
    if belagd_yta_mask is not None:
        kallor.append(
            KallPost(
                roll="belagd_yta",
                kalla="minne:laserintensitet",
                sha256=sha256_bytes(
                    np.ascontiguousarray(belagd_yta_mask, dtype=np.uint8).tobytes()
                ),
            )
        )
    if ortofoto_markslag is not None:
        kallor.append(
            KallPost(
                roll="ortofoto_markslag",
                kalla="minne:ortofototolkning",
                sha256=sha256_bytes(np.ascontiguousarray(ortofoto_markslag).tobytes()),
            )
        )
    osak_p = osakerhet_parametrar if osakerhet_parametrar is not None else OsakerhetParametrar()
    installningar: dict[str, Any] = {
        "snaptolerans_m": snaptolerans_m,
        "max_avstand_m": max_avstand_m,
        "skanning_alder_ar": skanning_alder_ar,
        "osakerhet_max_avstand_varning_m": osak_p.max_avstand_varning_m,
        "storlek_m": ruta.storlek_m,
        "overlapp_m": ruta.overlapp_m,
        "upplosning_m": ruta.upplosning_m,
        "k1_version": K1_VERSION,
        "byggnadshojd_fran_laser": byggnadshojd_fran_laser,
        "vegetation_upplosning_m": vegetation_upplosning_m,
    }
    if kallor_fore is not None:
        installningar.update(
            installningar_post(
                standard=standard_markslag,
                belagd=belagd_installningar,
                svag_konfidens=SVAG_KONFIDENS,
            )
        )
    recept = MarkmodellRecept(
        kontrakt=KONTRAKT_K1_V2,
        ruta_namn=ruta.namn,
        yttre_bbox=ruta.yttre_bbox,
        upplosning_m=ruta.upplosning_m,
        kodversion=ver,
        kallor=tuple(kallor),
        installningar=installningar,
    )
    recept_sha = recept.recept_sha256()
    recept_fil = skriv_recept(recept, mal_katalog / "recept.json")

    utdata_poster = [
        FilPost(roll="mark", fil="mark.tif", sha256=sha256_fil(mark_tif)),
        FilPost(roll="osakerhet", fil="osakerhet.tif", sha256=sha256_fil(osakerhet_tif)),
        FilPost(roll="markslag", fil="markslag.tif", sha256=sha256_fil(markslag_tif)),
        FilPost(roll="terrang", fil="terrang.tif", sha256=sha256_fil(terrang_tif)),
        FilPost(roll="byggnader", fil="byggnader.gpkg", sha256=sha256_fil(byggnader_gpkg)),
        FilPost(roll="brytlinjer", fil="brytlinjer.gpkg", sha256=sha256_fil(brytlinjer_gpkg)),
        FilPost(roll="oppningar", fil="oppningar.gpkg", sha256=sha256_fil(oppningar_gpkg)),
        FilPost(roll="recept", fil="recept.json", sha256=sha256_fil(recept_fil)),
    ]
    if vegetation_tif is not None:
        utdata_poster.append(
            FilPost(roll="vegetation", fil="vegetation.tif", sha256=sha256_fil(vegetation_tif))
        )
    if kalla_tif is not None:
        utdata_poster.append(
            FilPost(roll="markslag_kalla", fil="markslag_kalla.tif", sha256=sha256_fil(kalla_tif))
        )
    if recipient_tif is not None:
        utdata_poster.append(
            FilPost(roll="recipient", fil="recipient.tif", sha256=sha256_fil(recipient_tif))
        )
    indata_poster = [
        FilPost(roll=k.roll, fil=k.kalla, sha256=k.sha256) for k in recept.kallor
    ]

    kortid_s = round(time.perf_counter() - t_start, 4)
    manifest = skapa_manifest(
        "markmodell",
        indata=indata_poster,
        parametrar={**installningar, "ruta": ruta.namn, "recept_sha256": recept_sha},
        utdata=utdata_poster,
        matvarden={
            "antal_celler": int(z_slut.size),
            "snap_losa_fore": snap_stat.antal_losa_andar_fore,
            "snap_slutna": snap_stat.antal_slutna_andar,
            "osakerhet_medel_m": round(osak_res.medel_sigma_m, 4),
            "osakerhet_max_m": round(osak_res.max_sigma_m, 4),
            "antal_byggnader": len(bygg_poster),
            "vegetation_skriven": vegetation_tif is not None,
            **(
                {
                    **{
                        f"markslag_celler_{k}": v
                        for k, v in _antal_per_kalla(markslag_kalla).items()
                    },
                    "markslag_motsagelser": int(np.sum((markslag_kalla & 4) != 0)),
                    "markslag_svaga": int(np.sum((markslag_kalla & 8) != 0)),
                    "markslag_osakra_kallor": int(np.sum((markslag_kalla & 16) != 0)),
                }
                if markslag_kalla is not None
                else {}
            ),
            "kortid_s": kortid_s,
        },
        varningar=[*osak_res.varningar, *bygg_varningar],
        kodversion=ver,
        start=start_tid,
    )
    run_fil = skriv_manifest(manifest, mal_katalog / "run.json")

    return RutaResultat(
        ruta=ruta,
        katalog=mal_katalog,
        mark_z=z_slut,
        osakerhet_z=osak_res.sigma_z_m,
        markslag=slag,
        terrang_z=terrang_z,
        byggnader=bygg_poster,
        vegetation_hojd_m=veg_hojd,
        snap_statistik=snap_stat,
        recept=recept,
        recept_sha256=recept_sha,
        varningar=[*osak_res.varningar, *bygg_varningar],
        filer={
            "mark": mark_tif,
            "osakerhet": osakerhet_tif,
            "markslag": markslag_tif,
            "terrang": terrang_tif,
            "byggnader": byggnader_gpkg,
            **({"vegetation": vegetation_tif} if vegetation_tif is not None else {}),
            **({"markslag_kalla": kalla_tif} if kalla_tif is not None else {}),
            **({"recipient": recipient_tif} if recipient_tif is not None else {}),
            "brytlinjer": brytlinjer_gpkg,
            "oppningar": oppningar_gpkg,
            "recept": recept_fil,
            "run": run_fil,
        },
    )


def _skala_till_rgb_terrain(
    matris: NDArray[np.float32],
    vmin: float,
    vmax: float,
) -> NDArray[np.uint8]:
    """Färgsätter höjddata i en tydlig terrängskala (blå-grön-gul-brun-vit)."""
    spännvidd = vmax - vmin if vmax > vmin else 1.0
    norm = np.clip((matris.astype(np.float64) - vmin) / spännvidd, 0.0, 1.0)
    # 4-stopps färginterpolering: låg (blå/grön) -> medel (sand) -> hög (mörkbrun/grå)
    r = np.interp(norm, [0.0, 0.35, 0.70, 1.0], [45.0, 115.0, 210.0, 240.0])
    g = np.interp(norm, [0.0, 0.35, 0.70, 1.0], [110.0, 175.0, 185.0, 240.0])
    b = np.interp(norm, [0.0, 0.35, 0.70, 1.0], [160.0, 95.0, 125.0, 245.0])
    return np.asarray(np.stack([r, g, b], axis=-1), dtype=np.uint8)


def _skala_till_rgb_diff(
    diff: NDArray[np.float32],
    max_abs: float,
) -> NDArray[np.uint8]:
    """Färgsätter höjddifferens (markmodell - referens): blå (lägre), vit (0), röd (högre)."""
    grans = max_abs if max_abs > 1e-6 else 1.0
    norm = np.clip(diff.astype(np.float64) / grans, -1.0, 1.0)
    r = np.where(norm >= 0.0, 255.0, 255.0 * (1.0 + norm))
    g = 255.0 * (1.0 - np.abs(norm))
    b = np.where(norm <= 0.0, 255.0, 255.0 * (1.0 - norm))
    return np.asarray(np.stack([r, g, b], axis=-1), dtype=np.uint8)


def skapa_jamforelsebild(
    mark_z: NDArray[np.float32],
    referens_z: NDArray[np.float32],
    ruta: Ruta,
    ut_fil: str | Path,
    tvarsnitt_rad: int | None = None,
) -> Path:
    """Genererar PNG-jämförelsebild (markmodell, referens, differens och tvärsnitt).

    Visar uppifrån/vänster till höger:
    - Panel 1: Flodens markmodell (`mark_z`) med markerad tvärsnittslinje.
    - Panel 2: Referensmodell (t.ex. Lantmäteriets 1 m-modell, `referens_z`).
    - Panel 3: Differenskarta (`mark_z - referens_z`) som tydliggör kantstenar/trummor.
    - Nedre panel: Höjdprofil (tvärsnitt längs vald rad) för båda modellerna.
    """
    if mark_z.shape != ruta.form_rc or referens_z.shape != ruta.form_rc:
        raise PipelineFel(
            f"mark_z {mark_z.shape} och referens_z {referens_z.shape} "
            f"måste matcha rutans form {ruta.form_rc}."
        )

    rader, kolumner = ruta.form_rc
    rad = rader // 2 if tvarsnitt_rad is None else int(tvarsnitt_rad)
    if not (0 <= rad < rader):
        raise PipelineFel(f"tvarsnitt_rad {rad} ligger utanför [0, {rader - 1}].")

    giltig_min = min(float(np.nanmin(mark_z)), float(np.nanmin(referens_z)))
    # Använd 98:e percentilen så enstaka 10 m-byggnader inte trycker ihop gatans nyanser
    giltig_max = max(
        float(np.nanpercentile(mark_z, 98.0)),
        float(np.nanpercentile(referens_z, 98.0)),
    )
    if giltig_max <= giltig_min:
        giltig_max = giltig_min + 1.0

    diff = (mark_z - referens_z).astype(np.float32)
    max_abs_diff = float(np.nanpercentile(np.abs(diff), 98.0))
    max_abs_diff = max(max_abs_diff, 0.15)

    panel_w = 240
    panel_h = max(120, int(round(panel_w * (rader / kolumner))))
    marginal = 16
    rubrik_h = 26
    profil_h = 150

    rgb_mark = _skala_till_rgb_terrain(mark_z, giltig_min, giltig_max)
    rgb_ref = _skala_till_rgb_terrain(referens_z, giltig_min, giltig_max)
    rgb_diff = _skala_till_rgb_diff(diff, max_abs_diff)

    img_mark = Image.fromarray(rgb_mark, mode="RGB").resize(
        (panel_w, panel_h), Image.Resampling.NEAREST
    )
    img_ref = Image.fromarray(rgb_ref, mode="RGB").resize(
        (panel_w, panel_h), Image.Resampling.NEAREST
    )
    img_diff = Image.fromarray(rgb_diff, mode="RGB").resize(
        (panel_w, panel_h), Image.Resampling.NEAREST
    )

    total_w = marginal * 4 + panel_w * 3
    total_h = marginal * 3 + rubrik_h + panel_h + profil_h + 24
    duk = Image.new("RGB", (total_w, total_h), (250, 250, 250))
    draw = ImageDraw.Draw(duk)

    x_paneler = [marginal, marginal * 2 + panel_w, marginal * 3 + panel_w * 2]
    y_top = marginal + rubrik_h
    titlar = [
        f"Floden ({ruta.namn})",
        "Referens (Lantmateriet)",
        "Differens (Floden - Ref)",
    ]
    for xp, titel, bild in zip(x_paneler, titlar, (img_mark, img_ref, img_diff), strict=True):
        draw.text((xp, marginal), titel, fill=(20, 20, 20))
        duk.paste(bild, (xp, y_top))
        # Rita streck för valt tvärsnitt
        y_rad = y_top + int(round((rad / max(1, rader - 1)) * (panel_h - 1)))
        draw.line([(xp, y_rad), (xp + panel_w - 1, y_rad)], fill=(20, 20, 20), width=1)
        draw.rectangle([xp, y_top, xp + panel_w - 1, y_top + panel_h - 1], outline=(80, 80, 80))

    # Nedre panel: tvärsnitt längs vald rad
    px0 = marginal
    px1 = total_w - marginal
    py0 = y_top + panel_h + marginal + 18
    py1 = total_h - marginal
    draw.text(
        (px0, py0 - 18),
        f"Tvarsnitt rad {rad} (svart = Floden, bla = Referens)",
        fill=(20, 20, 20),
    )
    draw.rectangle([px0, py0, px1, py1], fill=(255, 255, 255), outline=(100, 100, 100))

    profil_mark = mark_z[rad, :].astype(np.float64)
    profil_ref = referens_z[rad, :].astype(np.float64)
    p_min = min(float(np.nanmin(profil_mark)), float(np.nanmin(profil_ref)))
    p_max = max(float(np.nanmax(profil_mark)), float(np.nanmax(profil_ref)))
    if p_max <= p_min:
        p_max = p_min + 1.0
    p_span = p_max - p_min

    def _till_px(kol_arr: NDArray[np.float64], z_arr: NDArray[np.float64]) -> list[tuple[int, int]]:
        pts: list[tuple[int, int]] = []
        w_in = max(1, (px1 - px0) - 8)
        h_in = max(1, (py1 - py0) - 12)
        for k_val, z_val in zip(kol_arr, z_arr, strict=True):
            if not np.isfinite(z_val):
                continue
            x = int(round(px0 + 4 + (k_val / max(1, kolumner - 1)) * w_in))
            y = int(round((py1 - 6) - ((z_val - p_min) / p_span) * h_in))
            pts.append((x, y))
        return pts

    xs = np.arange(kolumner, dtype=np.float64)
    pts_ref = _till_px(xs, profil_ref)
    pts_mark = _till_px(xs, profil_mark)
    if len(pts_ref) >= 2:
        draw.line(pts_ref, fill=(40, 100, 210), width=2)
    if len(pts_mark) >= 2:
        draw.line(pts_mark, fill=(20, 20, 20), width=2)

    mal = Path(ut_fil)
    mal.parent.mkdir(parents=True, exist_ok=True)
    duk.save(mal, format="PNG")
    return mal
