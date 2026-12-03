# ruff: noqa: E501
"""Hjälpfunktioner för rumsliga trafikfiler och baskartans `gator.gpkg` i `geografi.mappa`."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from kommuner.konfig import _REPO_ROT, KommunKonfig


def _los_kommun_referens_trafik_fil(
    kommun: KommunKonfig | None,
    *,
    konfig_rot: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Löser valfri `[trafik].referens_csv` ur kommunfilen till `(fil, licens)` om filen finns."""
    if kommun is None:
        return None, None
    trafik_kfg = getattr(kommun, "trafik", None)
    if trafik_kfg is None:
        return None, None
    ref_csv = str(getattr(trafik_kfg, "referens_csv", "") or "").strip()
    if not ref_csv:
        return None, None
    p = Path(ref_csv)
    lic = str(getattr(trafik_kfg, "licens", "") or "CC0-1.0").strip() or "CC0-1.0"
    if p.is_absolute():
        return (p, lic) if p.is_file() else (None, None)
    kandidater: list[Path] = []
    k_fil = getattr(kommun, "fil", None)
    if isinstance(k_fil, Path) and str(k_fil) not in ("", "."):
        k_res = k_fil.resolve()
        kandidater.extend([k_res.parent.parent.parent / p, k_res.parent / p])
    if konfig_rot is not None:
        kandidater.append(Path(konfig_rot) / p)
    kandidater.append(_REPO_ROT / p)
    for kand in kandidater:
        if kand.is_file():
            return kand, lic
    return None, None


def _lankar_fran_gator_gpkg(
    gator_fil: Path,
    bbox_3011: tuple[float, float, float, float],
) -> list[Any]:
    """Bygger klickbara `TrafikLank`-linjer ur baskartans `gator.gpkg` utan påhittat ÅDT."""
    import geopandas as gpd
    import shapely
    from shapely.geometry import LineString, box

    from data_inlasning.trafikverket import TrafikLank

    try:
        gdf = gpd.read_file(gator_fil, layer="gator")
    except Exception:  # noqa: BLE001 - fallback till första lagret
        gdf = gpd.read_file(gator_fil)
    if gdf.empty:
        return []
    if gdf.crs is not None and gdf.crs.to_epsg() != 3011:
        gdf = gdf.to_crs(epsg=3011)
    if "kategori" in gdf.columns:
        gdf = gdf[gdf["kategori"].astype(str).str.lower() == "gata"]
    namn_kol = next(
        (
            kol
            for kand in ("gatunamn", "namn", "vagnamn", "gata", "street_name")
            for kol in gdf.columns
            if str(kol).lower() == kand
        ),
        None,
    )
    klipp = box(*bbox_3011)
    linje_poster: list[tuple[tuple[tuple[float, float], ...], str | None]] = []
    for _idx_row, row in gdf.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        gatunamn: str | None = None
        if namn_kol is not None:
            raw_namn = row[namn_kol]
            if raw_namn is not None:
                s_namn = str(raw_namn).strip()
                if s_namn and s_namn.lower() not in ("none", "nan", "null", "<na>"):
                    gatunamn = s_namn
        snitt = geom.intersection(klipp)
        if snitt.is_empty:
            continue
        for del_g in shapely.get_parts(snitt):
            if isinstance(del_g, LineString) and float(del_g.length) > 1.0e-3:
                pts = tuple((round(float(c[0]), 3), round(float(c[1]), 3)) for c in del_g.coords)
                if len(pts) >= 2:
                    linje_poster.append((pts, gatunamn))
    linje_poster.sort(key=lambda item: (item[0], item[1] or ""))
    return [
        TrafikLank(
            lank_id=f"baskarta_gata_{idx:04d}",
            koordinater_3011=pts,
            gatunamn=gatunamn,
            vagnummer=None,
            vaghallare="kommunal",
            hastighet_km_h=None,
            korfalt=None,
            adt_fordon_dygn=None,
            andel_tung_pct=None,
            matar=None,
            adt_kalla=None,
            osaker=False,
        )
        for idx, (pts, gatunamn) in enumerate(linje_poster, start=1)
    ]


def _deduplicera_gator_mot_fil_lankar(
    gator_lankar: Sequence[Any],
    fil_lankar: Sequence[Any],
) -> list[Any]:
    """Tar bort `gator.gpkg`-länkar som redan täcks av LineString-länkar från `trafik_fil`."""
    if not gator_lankar or not fil_lankar:
        return list(gator_lankar)

    from shapely.geometry import LineString

    from data_inlasning.trafikverket import (
        STANDARD_MAX_MATCH_AVSTAND_M,
        _ascii_vik_gatunamn,
        normalisera_gatunamn,
    )

    fil_poster: list[tuple[LineString, Any, str, str]] = []
    for flk in fil_lankar:
        f_geom = LineString(flk.koordinater_3011)
        f_norm = normalisera_gatunamn(flk.gatunamn)
        f_ascii = _ascii_vik_gatunamn(f_norm) if f_norm else ""
        fil_poster.append((f_geom, f_geom.buffer(10.0), f_norm, f_ascii))

    kvar: list[Any] = []
    for glk in gator_lankar:
        g_geom = LineString(glk.koordinater_3011)
        g_langd = max(float(g_geom.length), 1.0e-6)
        g_norm = normalisera_gatunamn(glk.gatunamn)
        g_ascii = _ascii_vik_gatunamn(g_norm) if g_norm else ""

        tacks = False
        for f_geom, f_buf10, f_norm, f_ascii in fil_poster:
            if g_norm and f_norm:
                if (g_norm == f_norm or g_ascii == f_ascii) and float(
                    g_geom.distance(f_geom)
                ) <= STANDARD_MAX_MATCH_AVSTAND_M:
                    tacks = True
                    break
            else:
                if float(f_buf10.intersection(g_geom).length) / g_langd >= 0.70:
                    tacks = True
                    break
        if not tacks:
            kvar.append(glk)
    return kvar


def _las_rumslig_trafik_fil(
    tf_path: Path,
    *,
    extent: tuple[float, float, float, float],
    kall_epsg: int,
    gator_lankar: list[Any],
    nvdb_lankar: list[Any],
) -> tuple[list[Any], list[Any], list[Any]]:
    """Läser icke-CSV trafikfil (LineString-GPKG först, annars punktmatchning mot gator/NVDB)."""
    from data_inlasning.cache import DataInlasningFel
    from data_inlasning.trafikverket import (
        las_kommunal_trafik_fil,
        las_lastkajen_trafik_gpkg,
    )

    fil_lankar: list[Any] = []
    try:
        fil_lankar = las_lastkajen_trafik_gpkg(
            tf_path,
            bbox_3011=extent,
            kall_epsg=kall_epsg,
        )
        if not fil_lankar:
            # Punkt-GPKG ger tom lista i las_lastkajen_trafik_gpkg — prova kommunal LineString-läsare,
            # som kastar DataInlasningFel om filen saknar LineString-geometrier så punktmatchning körs.
            fil_lankar = las_kommunal_trafik_fil(
                tf_path,
                vagnat_lankar=None,
                bbox_3011=extent,
                kall_epsg=kall_epsg,
            )
    except DataInlasningFel:
        try:
            fil_lankar = las_kommunal_trafik_fil(
                tf_path,
                vagnat_lankar=None,
                bbox_3011=extent,
                kall_epsg=kall_epsg,
            )
        except DataInlasningFel:
            if not gator_lankar and not nvdb_lankar:
                raise
            if gator_lankar:
                gator_lankar = las_kommunal_trafik_fil(
                    tf_path,
                    vagnat_lankar=gator_lankar,
                    bbox_3011=extent,
                    kall_epsg=kall_epsg,
                )
            if nvdb_lankar:
                umatda_nvdb = [lk for lk in nvdb_lankar if lk.adt_fordon_dygn is None]
                if umatda_nvdb:
                    matda_nvdb = [lk for lk in nvdb_lankar if lk.adt_fordon_dygn is not None]
                    nvdb_lankar = matda_nvdb + las_kommunal_trafik_fil(
                        tf_path,
                        vagnat_lankar=umatda_nvdb,
                        bbox_3011=extent,
                        kall_epsg=kall_epsg,
                    )

    if fil_lankar and gator_lankar:
        gator_lankar = _deduplicera_gator_mot_fil_lankar(gator_lankar, fil_lankar)
    return fil_lankar, gator_lankar, nvdb_lankar
