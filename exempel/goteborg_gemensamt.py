# SPDX-License-Identifier: GPL-3.0-or-later
"""Delad reproducerbar körmotor för öppna Göteborgsexempel över Flodens samtliga domäner.

Körs enbart på självförsörjande öppna CC0/CC-BY-4.0-data under `exempel/<projekt>/indata/`
utan stängda lokala data eller hårdkodade maskinsökvägar.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
from shapely.geometry import LineString

from buller.losare_k21 import METODSTATUS as BULLER_METODSTATUS
from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD, BullerNord2000
from floden_mcp.karna_api import FlodenTjanst
from gemensamt.gpu import gpu_diagnostik, wgpu_tillganglig
from gemensamt.hash import sha256_fil
from gemensamt.manifest import FilPost, RunManifest, skapa_manifest, skriv_manifest
from geografi.modell import KONTRAKT_GEOGRAFI, lagra
from geografi.modell import skriv_manifest as skriv_geografi_manifest
from karna.analyslosare import LosarKontext
from karna.rutscenario import RutScenario, las_bas
from karna.scenario import Andring, Planscenario, skriv_scenario
from kommuner.konfig import las_kommun
from kommuner.projekt import las_projekt, skapa_projekt
from luft.skiss_emissionsfaktorer import hamta_emissionsfaktorer
from rapport.export import generera_rapport
from rapport.skissrapport import RapportTjanst
from rapport.underlag import RapportUnderlag, TabellData
from rapport.webbflode import pastaenden_for
from surrogat import (
    BESKED_ETIKETTER,
    FlodenMotor,
    LatinHypercubeUrval,
    berakna_punkt_sha256,
    bygg_lapp_och_regn,
    klassificera_besked,
    skriv_forskningsdataset,
)
from testsvit.k1_io import las_geotiff
from vatten.blaytor import k1_filer, las_k1
from webb.api import FlodenApiApp


@dataclass(frozen=True)
class GoteborgExempelKonfig:
    """Deklarativ specifikation för ett självförsörjande öppet Göteborgsexempel."""

    exempel_rot: Path
    projekt_id: str
    projekt_namn: str
    geografi_id: str
    scenario_slug: str
    scenario_namn: str
    scenario_beskrivning: str
    scenario_kropp: dict[str, Any]
    ekologi_natverk: str
    ekologi_kvalitetskalla_notis: str
    surrogat_byggare: Callable[[str], tuple[Any, list[Any]]]
    omrade_karaktar: str


def _skriv_json(fil: Path, data: Any) -> Path:
    fil.parent.mkdir(parents=True, exist_ok=True)
    fil.write_text(
        json.dumps(data, indent=2, ensure_ascii=False, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return fil


def _post_json(
    app: FlodenApiApp,
    sokvag: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    kropp = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    status, _, svar_bytes = app.hantera_forfragan("POST", sokvag, kropp)
    try:
        data = json.loads(svar_bytes.decode("utf-8"))
    except ValueError as exc:
        raise RuntimeError(f"POST {sokvag} gav ogiltig JSON (HTTP {status})") from exc
    if status < 200 or status >= 300:
        raise RuntimeError(f"POST {sokvag} misslyckades (HTTP {status}): {data}")
    if not isinstance(data, dict):
        raise RuntimeError(f"POST {sokvag} returnerade inte ett JSON-objekt")
    return data


def _registrera_exempel_geografi(
    indata: Path,
    geo_rot: Path,
    konfig: GoteborgExempelKonfig,
    projekt_meta: Mapping[str, Any],
) -> tuple[Path, Path, str]:
    """Packar projektets öppna `indata/` till en lokal `floden-geografi/v1` i arbetsytan."""
    k1_rot = indata / "k1"
    rutor = sorted(p for p in k1_rot.iterdir() if p.is_dir() and (p / "mark.tif").is_file())
    if len(rutor) != 1:
        raise FileNotFoundError(f"Förväntade exakt 1 K1-ruta i {k1_rot}, fann {len(rutor)}")
    k1_ruta_namn = rutor[0].name

    # `geografi.modell.lagra` flyttar källkatalogen; kopiera därför alltid via temporär staging.
    staging = geo_rot.parent / "_staging_geo"
    if staging.exists():
        shutil.rmtree(staging)
    k1_stage = staging / "k1"
    nmd_stage = staging / "nmd"
    vl_stage = staging / "vader_luft"
    shutil.copytree(k1_rot, k1_stage)
    shutil.copytree(indata / "nmd", nmd_stage)
    shutil.copytree(indata / "vader_luft", vl_stage)

    k1_lager = lagra(geo_rot, k1_stage)
    nmd_lager = lagra(geo_rot, nmd_stage)
    vl_lager = lagra(geo_rot, vl_stage)

    vl_data = json.loads((indata / "vader_luft" / "utci_sommar.json").read_text(encoding="utf-8"))
    karna_3011 = [float(x) for x in projekt_meta["karna_3011"]]
    k1_bbox = [float(x) for x in projekt_meta["k1_utbredning_3011"]]

    manifest: dict[str, Any] = {
        "kontrakt": KONTRAKT_GEOGRAFI,
        "id": konfig.geografi_id,
        "version": "v1",
        "namn": konfig.projekt_namn,
        "kommun": "goteborg",
        "status": "publicerad",
        "kvalitetsgrind": {"godkand": True},
        "karna_3011": karna_3011,
        "gransen_3011": k1_bbox,
        "lager": {
            "k1_rutnat": {"sha256": k1_lager.sha256},
            "nmd": {
                "sha256": nmd_lager.sha256,
                "buffert_m": 500.0,
                "cell_m": 10.0,
            },
            "vader_luft": {
                "sha256": vl_lager.sha256,
                "ar": int(vl_data.get("ar", 2025)),
                "station_id": str(vl_data.get("station_id", "71420")),
                "station_namn": str(vl_data.get("station_namn", "Göteborg A")),
                "station_avstand_km": float(vl_data.get("station_avstand_km", 2.15)),
                "har_bakgrund_luft": True,
                "har_vader_timserie": True,
                "filer": [{"fil": f, "sha256": s} for f, s in vl_lager.filer],
            },
        },
        "kallor": {
            "hojd": {"licens": "CC0-1.0", "kalla": "Göteborgs Stad höjdmodell 2022 (CC0)"},
            "byggnader": {"licens": "CC0-1.0", "kalla": "Göteborgs Stad baskarta (CC0)"},
            "nmd": {"licens": "CC0", "kalla": "Naturvårdsverket NMD 2018 (CC0)"},
            "vader_luft": {
                "licens": "CC-BY-4.0",
                "kalla": "SMHI Öppna data station 71420 Göteborg A (2025). © SMHI.",
                "station_id": "71420",
                "station_namn": "Göteborg A",
                "ar": 2025,
            },
        },
        "oppen_for_mcp": True,
    }
    manifest_fil, _ = skriv_geografi_manifest(geo_rot, manifest)
    opp_fil = manifest_fil.parent / "oppenhet.toml"
    opp_fil.write_text(
        'kontrakt = "floden-oppenhet/v1"\noppen = true\nlicens = "CC0-1.0"\n',
        encoding="utf-8",
    )
    lagrad_k1_ruta = geo_rot / "_lager" / k1_lager.sha256 / k1_ruta_namn
    return manifest_fil, lagrad_k1_ruta, k1_lager.sha256


def _skriv_vagar_gpkg(segment: Sequence[Mapping[str, Any]], ut_gpkg: Path) -> Path:
    """Bygger EPSG:3011-GeoPackage med `emission_g_m_s` (NOx skiss-schablon) för `luft.halt`."""
    ef = hamta_emissionsfaktorer(anvand_skiss_schablon=True)
    rader: list[dict[str, Any]] = []
    geoms: list[LineString] = []
    for seg in segment:
        adt = float(seg["adt_fordon_dygn"])
        hast = float(seg["hastighet_km_h"])
        tung_andel = float(seg["andel_tung_pct"]) / 100.0
        nox_l = ef.hamta_faktor("latt", hast).nox_g_km
        nox_t = ef.hamta_faktor("tung", hast).nox_g_km
        ef_viktad_g_km = (1.0 - tung_andel) * nox_l + tung_andel * nox_t
        emission_g_m_s = (adt / 86_400.0) * (ef_viktad_g_km / 1000.0)
        geoms.append(LineString([(float(x), float(y)) for x, y in seg["koordinater"]]))
        rader.append(
            {
                "id": str(seg["id"]),
                "gatunamn": str(seg.get("gatunamn", seg["id"])),
                "adt_fordon_dygn": adt,
                "hastighet_km_h": hast,
                "andel_tung_pct": float(seg["andel_tung_pct"]),
                "emission_g_m_s": float(emission_g_m_s),
            }
        )
    gdf = gpd.GeoDataFrame(rader, geometry=geoms, crs="EPSG:3011")
    ut_gpkg.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(ut_gpkg, driver="GPKG")
    return ut_gpkg


def _uppdatera_manifest_hashar(rot: Path) -> None:
    """Räknar om sha256 för existerande utdata/indata-filer i alla K0/v1 run.json under `rot`."""
    run_filer = sorted(rot.rglob("run.json"), key=lambda p: len(p.parts), reverse=True)
    for rf in run_filer:
        data = json.loads(rf.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("kontrakt") != "K0/v1":
            continue
        andrad = False
        for sektion in ("utdata", "indata"):
            poster = data.get(sektion)
            if not isinstance(poster, list):
                continue
            for post in poster:
                if not isinstance(post, dict):
                    continue
                fil_rel = post.get("fil")
                if not isinstance(fil_rel, str) or not fil_rel or Path(fil_rel).is_absolute():
                    continue
                kandidat = rf.parent / fil_rel
                if kandidat.is_file():
                    ny_sha = sha256_fil(kandidat)
                    if post.get("sha256") != ny_sha:
                        post["sha256"] = ny_sha
                        andrad = True
        if andrad:
            skriv_manifest(RunManifest.fran_dict(data), rf)


def _rensa_prefix_i_katalog(
    rot: Path,
    borttagna_prefix: Sequence[str],
) -> None:
    """Strippar temporära arbets- och repoprefix samt uppdaterar K0/v1-kontrollsummor."""
    if borttagna_prefix:
        text_andelser = {".json", ".md", ".html", ".txt", ".toml"}
        for fil in sorted(rot.rglob("*")):
            if not fil.is_file() or fil.suffix.lower() not in text_andelser:
                continue
            txt = fil.read_text(encoding="utf-8")
            ny = txt
            for pref in borttagna_prefix:
                p = pref.rstrip("/") + "/"
                ny = ny.replace(p, "")
            if ny != txt:
                fil.write_text(ny, encoding="utf-8")
    _uppdatera_manifest_hashar(rot)


def _kopiera_korningsresultat(
    kalla_res: Path,
    mal_dir: Path,
    *,
    borttagna_prefix: Sequence[str] = (),
) -> Path:
    if mal_dir.exists():
        shutil.rmtree(mal_dir)
    shutil.copytree(kalla_res, mal_dir)
    if borttagna_prefix:
        _rensa_prefix_i_katalog(mal_dir, borttagna_prefix)
    return mal_dir


def _skriv_api_manifest(
    *,
    modul: str,
    ut_mapp: Path,
    indata_filer: Sequence[tuple[str, Path]],
    parametrar: dict[str, Any],
    resultat_data: Mapping[str, Any],
    resultat_filnamn: str,
    matvarden: dict[str, Any],
    varningar: Sequence[str] = (),
) -> tuple[Path, Path]:
    ut_mapp.mkdir(parents=True, exist_ok=True)
    res_fil = _skriv_json(ut_mapp / resultat_filnamn, resultat_data)
    indata_poster = [
        FilPost(roll=roll, fil=sokvag.name, sha256=sha256_fil(sokvag))
        for roll, sokvag in indata_filer
        if sokvag.is_file()
    ]
    utdata_poster = [
        FilPost(roll="resultat", fil=res_fil.name, sha256=sha256_fil(res_fil)),
    ]
    manifest = skapa_manifest(
        modul=modul,
        indata=indata_poster,
        parametrar=parametrar,
        utdata=utdata_poster,
        matvarden=matvarden,
        varningar=list(varningar),
    )
    run_fil = skriv_manifest(manifest, ut_mapp / "run.json")
    return res_fil, run_fil


def _kor_k20_och_spara(
    app: FlodenApiApp,
    fragemapp: Path,
    projekt_id: str,
    fraga_id: str,
    fraga_dict: dict[str, Any],
    mal_dir: Path,
    *,
    borttagna_prefix: Sequence[str] = (),
) -> tuple[str, dict[str, Any]]:
    fraga_fil = fragemapp / f"{fraga_id}.json"
    _skriv_json(fraga_fil, fraga_dict)
    app.fragor.kor_synkront(fraga_id, fraga_id, projekt_id=projekt_id)
    kor_res_dir = app.fragor.korningsmapp / fraga_id / "resultat"
    _kopiera_korningsresultat(kor_res_dir, mal_dir, borttagna_prefix=borttagna_prefix)
    sam = json.loads((mal_dir / "sammanstallning.json").read_text(encoding="utf-8"))
    return fraga_id, sam


def _exportera_formell_rapport(
    rt: RapportTjanst,
    projekt_id: str,
    *,
    amne: str,
    amnen: list[str] | None = None,
    korningar: list[str],
    mal_dir: Path,
    fragor: list[str] | None = None,
) -> dict[str, Any]:
    mal_dir.mkdir(parents=True, exist_ok=True)
    best = rt.bestallning_skapa(
        syfte=f"Orienterande skissunderlag ({amne}) för öppet Göteborgsexempel",
        amnen=amnen if amnen is not None else [amne],
        projekt=projekt_id,
        skede="skiss",
        mottagare_roll="planhandlaggare",
        fragor=fragor if fragor is not None else (),
    )
    r = rt.skapa(
        projekt=projekt_id,
        amne=amne,
        amnen=amnen,
        korningar=korningar,
        bestallning=best,
        ai_stod=False,
        av="goteborg-exempel",
    )
    for kw in pastaenden_for(rt, r):
        rt.lagg_till_pastaende(
            r.rapport_id,
            forfattare="referensflode",
            av="goteborg-exempel",
            **kw,
        )
    kontroll = rt.kontrollera(r.rapport_id, av="goteborg-exempel")
    if not kontroll.get("godkand"):
        raise RuntimeError(f"Rapportkontroll underkände {amne}: {kontroll}")

    pdf_src = Path(rt.exportera(r.rapport_id, "pdf", av="goteborg-exempel"))
    docx_src = Path(rt.exportera(r.rapport_id, "word", av="goteborg-exempel"))
    rap_mapp = rt.arkiv.rapportmapp(r.rapport_id)
    rap_json_src = rap_mapp / "rapport.json"

    rap_json_dst = mal_dir / "rapport.json"
    pdf_dst = mal_dir / f"{amne}_skissrapport.pdf"
    docx_dst = mal_dir / f"{amne}_skissrapport.docx"
    shutil.copy2(rap_json_src, rap_json_dst)
    shutil.copy2(pdf_src, pdf_dst)
    shutil.copy2(docx_src, docx_dst)

    # Komplettera rapport.json med explicita brasklappsfält om de inte redan finns i klartext
    rap_obj = json.loads(rap_json_dst.read_text(encoding="utf-8"))
    if isinstance(rap_obj.get("katalog"), dict) and "fil" in rap_obj["katalog"]:
        rap_obj["katalog"]["fil"] = "floden:fragekatalog/v1"
    rap_obj["rapportkontroll"] = {
        "godkand": bool(kontroll["godkand"]),
        "antal_punkter": len(kontroll.get("punkter", [])),
    }
    if amne in ("buller", "samlad"):
        rap_obj["nord2000_konform"] = bool(NORD2000_KONFORM)
        rap_obj["buller_metodstatus"] = str(BULLER_METODSTATUS)
        rap_obj["rapport_sparrad"] = bool(RAPPORT_SPARRAD)
    if amne in ("luft", "samlad"):
        rap_obj["luft_cedval_validerad"] = False
    _skriv_json(rap_json_dst, rap_obj)

    return {
        "rapport_id": r.rapport_id,
        "amne": amne,
        "godkand": bool(kontroll["godkand"]),
        "rapport_json": rap_json_dst.relative_to(mal_dir.parent.parent).as_posix(),
        "pdf": pdf_dst.relative_to(mal_dir.parent.parent).as_posix(),
        "docx": docx_dst.relative_to(mal_dir.parent.parent).as_posix(),
    }


def _skriv_markdown_rapporter(
    *,
    mal_dir: Path,
    konfig: GoteborgExempelKonfig,
    buller_run_fil: Path,
    luft_run_fil: Path,
    laeq_max_dba: float,
    nox_max_ug_m3: float,
) -> list[str]:
    mal_dir.mkdir(parents=True, exist_ok=True)
    filer_ut: list[str] = []

    b_manifest = RunManifest.fran_dict(json.loads(buller_run_fil.read_text(encoding="utf-8")))
    u_buller = RapportUnderlag(
        rapport_typ="planbeskrivning",
        titel=f"{konfig.projekt_namn} – Bullerskiss",
        omrade=konfig.projekt_namn,
        metod="buller.nord2000 (skiss)",
        osakerhet_text=(
            "NORD2000_KONFORM = False; testsvit grupp N är inte godkänd; "
            "homogen atmosfär. Se docs/buller-och-luft-brister.md."
        ),
        kalla_angivelser=("Göteborgs Stad Trafikmängdskatalogen (CC0)",),
        manifest=b_manifest,
        tal={"laeq_max_dba": laeq_max_dba},
        gransvarden=[],
        tabeller=[
            TabellData(
                titel="Nyckeltal buller (skiss)",
                kolumner=["Mått", "Värde"],
                rader=[["LAeq,24h max (dBA)", round(laeq_max_dba, 1)]],
            )
        ],
    )
    res_b = generera_rapport(u_buller, mal_dir / "buller_md")
    filer_ut.append(res_b.filer["md"].relative_to(mal_dir.parent.parent).as_posix())

    l_manifest = RunManifest.fran_dict(json.loads(luft_run_fil.read_text(encoding="utf-8")))
    u_luft = RapportUnderlag(
        rapport_typ="planbeskrivning",
        titel=f"{konfig.projekt_namn} – Luftskiss",
        omrade=konfig.projekt_namn,
        metod="luft.halt + luft.vindkomfort + luft.mkn (skiss)",
        osakerhet_text=(
            "Metoden är en skiss. Inte en statistisk konfidens. Saknar CEDVAL-vindtunnelvalidering "
            "och fotokemisk NO2-kemi i den tredimensionella lösaren. "
            "Se docs/buller-och-luft-brister.md."
        ),
        kalla_angivelser=(
            "SMHI Göteborg A (CC BY)",
            "Göteborgs Stad Trafikmängdskatalogen (CC0)",
        ),
        manifest=l_manifest,
        tal={"max_arsmedel_ug_m3": nox_max_ug_m3},
        gransvarden=[],
        tabeller=[
            TabellData(
                titel="Nyckeltal luft (skiss)",
                kolumner=["Mått", "Värde"],
                rader=[["Max lokalt NOx-årsmedel (µg/m³)", round(nox_max_ug_m3, 2)]],
            )
        ],
    )
    res_l = generera_rapport(u_luft, mal_dir / "luft_md")
    filer_ut.append(res_l.filer["md"].relative_to(mal_dir.parent.parent).as_posix())
    return filer_ut


def _resolva_enhet(enhet: str) -> tuple[str, str, dict[str, Any]]:
    diag = gpu_diagnostik()
    har_wgpu = bool(diag.get("wgpu_tillganglig")) and wgpu_tillganglig()
    if enhet == "cpu":
        return "cpu", "numpy", diag
    if enhet == "wgpu":
        if not har_wgpu:
            raise RuntimeError("Begärde --enhet wgpu men ingen wgpu-adapter är tillgänglig.")
        return "wgpu", "wgpu", diag
    if har_wgpu:
        return "wgpu", "wgpu", diag
    return "cpu", "numpy", diag


def kor_goteborg_exempel(
    konfig: GoteborgExempelKonfig,
    *,
    utdata_rot: Path | None = None,
    enhet: str = "auto",
) -> dict[str, Any]:
    """Kör samtliga Floden-domäner deterministiskt för ett öppet Göteborgsexempel."""
    t_tot_start = time.perf_counter()
    ex_rot = konfig.exempel_rot.resolve()
    indata = ex_rot / "indata"
    projekt_meta = json.loads((ex_rot / "projekt.json").read_text(encoding="utf-8"))
    trafik_meta = json.loads((indata / "trafiksegment.json").read_text(encoding="utf-8"))
    vagsegment = list(trafik_meta["segment"])
    bakgrund_luft = json.loads(
        (indata / "vader_luft" / "bakgrund_luft.json").read_text(encoding="utf-8")
    )
    no2_bg_arsmedel = float(bakgrund_luft["amnen"]["NO2"]["arsmedel_ug_m3"])

    mal_rot = (utdata_rot.resolve() if utdata_rot is not None else ex_rot / "resultat")
    mal_rot.mkdir(parents=True, exist_ok=True)
    karna_3011 = [float(x) for x in projekt_meta["karna_3011"]]

    buller_gpu_enhet, luft_backend, gpu_diag = _resolva_enhet(enhet)

    with tempfile.TemporaryDirectory(prefix="floden-gbg-exempel-") as tmp_str:
        bas = Path(tmp_str)
        fragemapp = bas / "fragor"
        geo_rot = fragemapp / "geo"
        proj_rot = bas / "projekt"
        cachemapp = bas / "cache"
        korningsmapp = bas / "korningar"
        kartmapp = bas / "kartverktyg"
        rapportmapp = bas / "rapporter"
        testsvit_rot = bas / "testsvit"
        for d in (fragemapp, cachemapp, korningsmapp, kartmapp, rapportmapp):
            d.mkdir(parents=True, exist_ok=True)

        geo_manifest, k1_ruta_mapp, k1_sha = _registrera_exempel_geografi(
            indata, geo_rot, konfig, projekt_meta
        )
        geo_manifest_rel = geo_manifest.relative_to(fragemapp).as_posix()
        k1_ruta_rel = k1_ruta_mapp.relative_to(fragemapp).as_posix()
        repo_rot = ex_rot.parents[1]
        rensa_prefix = tuple(
            sorted(
                {str(bas), str(bas.resolve()), str(repo_rot), str(repo_rot.resolve())},
                key=len,
                reverse=True,
            )
        )
        kommun = las_kommun("goteborg", rot=repo_rot)
        proj_res = skapa_projekt(
            kommun,
            ref=f"{konfig.geografi_id}@v1",
            avgransning=(karna_3011[0], karna_3011[1], karna_3011[2], karna_3011[3]),
            namn=konfig.projekt_namn,
            konto_id=None,
            geo_rot=geo_rot,
            projektrot=proj_rot,
            konfig={},
            konfig_fil=bas / "saknas_config.toml",
            skriv=lambda _msg: None,
        )
        proj_id = str(las_projekt(proj_res.mapp)["projekt_id"])

        # Temporär testsvit-omslag för POST /api/rutt mot exakt samma K1-ruta
        rutt_omrade = testsvit_rot / "goteborg_rutt"
        rutt_indata = rutt_omrade / "indata"
        shutil.copytree(k1_ruta_mapp, rutt_indata)
        (rutt_indata / "regn.csv").write_text(
            "tid_s,intensitet_mm_h\n0.0,60.000\n3600.0,60.000\n",
            encoding="utf-8",
        )
        (rutt_omrade / "fall.toml").write_text(
            'id = "A99"\n'
            f'namn = "{konfig.projekt_namn}"\n'
            'grupp = "A"\n'
            'typ = "oppen"\n'
            'beskrivning = "Öppen Göteborgsruta för rutt-analys"\n'
            'status = "redo"\n',
            encoding="utf-8",
        )

        app = FlodenApiApp(
            testsvit_rot=testsvit_rot,
            konfig_fil=bas / "saknas_config.toml",
            fragemappar=[fragemapp],
            cachemapp=cachemapp,
            korningsmapp=korningsmapp,
            klientmapp=repo_rot / "webb" / "dist",
            kartverktygsmapp=kartmapp,
            datamappar=[bas],
            rapportmapp=rapportmapp,
            geomapp=geo_rot,
            projektmapp=proj_rot,
        )
        try:
            # Spara ritat förslag (byggnad_ny + bullerskarm) och extrahera K9-fil relativt fragemapp
            scen_svar = _post_json(
                app,
                f"/api/kartverktyg/{proj_id}/scenarier/{konfig.scenario_slug}",
                konfig.scenario_kropp,
            )
            k9_katalog = fragemapp / "k9" / konfig.scenario_slug
            k9_katalog.mkdir(parents=True, exist_ok=True)
            k9_fil = k9_katalog / "forslag_k9.json"
            bas_rutor = las_bas(k1_ruta_mapp)
            bas_recept_sha = sha256_fil(k1_ruta_mapp / "recept.json")
            skriv_scenario(
                Planscenario(
                    scenario_id=konfig.scenario_slug,
                    bas_recept=(str(bas_recept_sha),),
                    andringar=tuple(Andring.fran_dict(a) for a in scen_svar["andringar"]),
                    beskrivning=konfig.scenario_beskrivning,
                ),
                k9_fil,
            )
            k9_rel = k9_fil.relative_to(fragemapp).as_posix()

            scenarier_k20 = {
                "fore": {"bas": k1_ruta_rel},
                "efter": {"bas": k1_ruta_rel, "k9": [k9_rel]},
            }

            # 1. Skyfall / Vatten + Geometri + M2 intervall
            t0 = time.perf_counter()
            skyfall_kid, skyfall_sam = _kor_k20_och_spara(
                app,
                fragemapp,
                proj_id,
                f"{konfig.projekt_id}-skyfall",
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": f"{konfig.projekt_id}-skyfall",
                    "beskrivning": (
                        "Skyfall (Dahlström 2010, 100 år) och marklutning, "
                        "före och efter ritat förslag."
                    ),
                    "scenarier": scenarier_k20,
                    "analyser": [
                        {
                            "id": "statisk",
                            "losare": "vatten.statisk_fyllning",
                            "parametrar": {
                                "idf": "dahlstrom-2010",
                                "aterkomsttid_ar": 100,
                                "varaktighet_min": 360,
                                "klimatfaktor": 1.4,
                                "regntyp": "block",
                                "takvatten": True,
                            },
                        },
                        {
                            "id": "dynamik",
                            "losare": "vatten.dynamik",
                            "parametrar": {
                                "idf": "dahlstrom-2010",
                                "aterkomsttid_ar": 100,
                                "varaktighet_min": 60,
                                "klimatfaktor": 1.4,
                                "slut_tid_s": 3600.0,
                                "takvatten": True,
                            },
                        },
                        {
                            "id": "skyfall_2d",
                            "losare": "vatten.2d",
                            "parametrar": {
                                "regn_mm": 40.0,
                                "varaktighet_min": 10.0,
                                "slut_tid_s": 600.0,
                                "subgrid_faktor": 4,
                                "oppna_rander": True,
                                "enhet": "cpu",
                                "precision": "f64",
                                "takvatten": True,
                            },
                        },
                        {"id": "lutning", "losare": "geometri.lutning", "parametrar": {}},
                    ],
                    "jamforelser": [
                        {
                            "analys": "statisk",
                            "utdata": "max_djup",
                            "fore": "fore",
                            "efter": "efter",
                            "troskel": 0.01,
                        }
                    ],
                },
                mal_rot / "skyfall",
                borttagna_prefix=rensa_prefix,
            )
            vatten_iv = _post_json(
                app,
                "/api/analys/intervall",
                {
                    "omrade_id": proj_id,
                    "scenario": konfig.scenario_slug,
                    "klimatfaktor_intervall": [1.0, 1.25],
                    "initial_forlust_mm_intervall": [0.0, 2.0],
                    "avtappning_mm_h_intervall": [0.0, 0.0],
                    "referensregn_mm": 60.0,
                },
            )
            _skriv_api_manifest(
                modul="webb.analys.intervall",
                ut_mapp=mal_rot / "skyfall" / "intervall",
                indata_filer=[("k1_recept", k1_ruta_mapp / "recept.json")],
                parametrar={"scenario": konfig.scenario_slug, "referensregn_mm": 60.0},
                resultat_data=vatten_iv,
                resultat_filnamn="intervall_forslag.json",
                matvarden={
                    "fore_storsta_max_djup_m": float(
                        vatten_iv["fore"]["sammanfattning"]["storsta_max_djup_m"]
                    ),
                    "efter_storsta_max_djup_m": float(
                        vatten_iv["efter"]["sammanfattning"]["storsta_max_djup_m"]
                    ),
                },
            )
            skyfall_tid_s = round(time.perf_counter() - t0, 3)
            print(
                f"[{konfig.projekt_id}] 1/9 skyfall+geometri+intervall klar ({skyfall_tid_s} s)",
                flush=True,
            )

            # 2. Dagsljus / Sol (alla 7 K21-lösare + M2 svf-intervall)
            t0 = time.perf_counter()
            dagsljus_kid, dagsljus_sam = _kor_k20_och_spara(
                app,
                fragemapp,
                proj_id,
                f"{konfig.projekt_id}-dagsljus",
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": f"{konfig.projekt_id}-dagsljus",
                    "beskrivning": (
                        "Dagsljus och solstudie (samtliga 7 K21-lösare) före och efter förslag."
                    ),
                    "scenarier": scenarier_k20,
                    "analyser": [
                        {
                            "id": "horisont",
                            "losare": "dagsljus.horisont",
                            "parametrar": {"azimutriktningar": 64, "cellstorlek_m": 2.0},
                        },
                        {
                            "id": "svf_mark",
                            "losare": "dagsljus.svf_mark",
                            "parametrar": {"azimutriktningar": 64, "cellstorlek_m": 2.0},
                        },
                        {
                            "id": "soltimmar_mark",
                            "losare": "dagsljus.soltimmar_mark",
                            "parametrar": {
                                "azimutriktningar": 180,
                                "cellstorlek_m": 2.0,
                                "datum": ["2026-03-20"],
                                "steg_min": 15,
                            },
                        },
                        {
                            "id": "soltimmar_sammanhangande",
                            "losare": "dagsljus.soltimmar_sammanhangande",
                            "parametrar": {
                                "azimutriktningar": 180,
                                "cellstorlek_m": 2.0,
                                "datum": ["2026-03-20"],
                                "steg_min": 15,
                            },
                        },
                        {
                            "id": "soltimmar_fasad",
                            "losare": "dagsljus.soltimmar_fasad",
                            "parametrar": {
                                "azimutriktningar": 180,
                                "cellstorlek_m": 2.0,
                                "datum": ["2026-03-20"],
                                "steg_min": 20,
                                "fasad_steg_m": 10.0,
                                "vaningshojd_m": 3.0,
                                "halvplansriktningar": 64,
                            },
                        },
                        {
                            "id": "vsc_fasad",
                            "losare": "dagsljus.vsc_fasad",
                            "parametrar": {
                                "azimutriktningar": 64,
                                "cellstorlek_m": 2.0,
                                "fasad_steg_m": 10.0,
                                "vaningshojd_m": 3.0,
                                "halvplansriktningar": 64,
                            },
                        },
                        {
                            "id": "skuggmask",
                            "losare": "dagsljus.skuggmask_vid_klockslag",
                            "parametrar": {
                                "azimutriktningar": 64,
                                "cellstorlek_m": 2.0,
                                "datum": "2026-06-21",
                                "klockslag": [9.0, 12.0, 15.0],
                                "utc_offset_h": 2.0,
                            },
                        },
                    ],
                    "jamforelser": [
                        {
                            "analys": "soltimmar_mark",
                            "utdata": "soltimmar",
                            "fore": "fore",
                            "efter": "efter",
                            "troskel": 0.1,
                        }
                    ],
                },
                mal_rot / "dagsljus",
                borttagna_prefix=rensa_prefix,
            )
            svf_iv = _post_json(
                app,
                "/api/analys/svf-intervall",
                {
                    "omrade_id": proj_id,
                    "scenario": konfig.scenario_slug,
                    "osakerhet_byggnad_m": 1.0,
                    "osakerhet_ny_byggnad_m": 0.5,
                    "antal_riktningar": 16,
                },
            )
            _skriv_api_manifest(
                modul="webb.analys.svf_intervall",
                ut_mapp=mal_rot / "dagsljus" / "svf_intervall",
                indata_filer=[("k1_recept", k1_ruta_mapp / "recept.json")],
                parametrar={"scenario": konfig.scenario_slug, "antal_riktningar": 16},
                resultat_data=svf_iv,
                resultat_filnamn="svf_intervall_forslag.json",
                matvarden={
                    "fore_svf_max_medel": float(svf_iv["fore"]["svf_max_medel"]),
                    "efter_svf_max_medel": float(svf_iv["efter"]["svf_max_medel"]),
                },
            )
            dagsljus_tid_s = round(time.perf_counter() - t0, 3)
            print(
                f"[{konfig.projekt_id}] 2/9 dagsljus+svf-intervall klar ({dagsljus_tid_s} s)",
                flush=True,
            )

            # 3. Mikroklimat / UTCI
            t0 = time.perf_counter()
            utci_res = _post_json(
                app,
                "/api/analys/varmestress",
                {
                    "omrade_id": proj_id,
                    "scenario": konfig.scenario_slug,
                    "forval": "platsens_smhi_p95",
                },
            )
            _skriv_api_manifest(
                modul="mikroklimat.utci",
                ut_mapp=mal_rot / "utci",
                indata_filer=[("utci_sommar", indata / "vader_luft" / "utci_sommar.json")],
                parametrar={"forval": "platsens_smhi_p95", "scenario": konfig.scenario_slug},
                resultat_data=utci_res,
                resultat_filnamn="varmestress.json",
                matvarden={
                    "utci_fore_medel_c": float(utci_res["fore"]["utci_medel_c"]),
                    "utci_efter_medel_c": float(utci_res["efter"]["utci_medel_c"]),
                },
            )
            utci_tid_s = round(time.perf_counter() - t0, 3)
            print(f"[{konfig.projekt_id}] 3/9 utci klar ({utci_tid_s} s)", flush=True)

            # 4. Ekologi + GYF
            t0 = time.perf_counter()
            ekologi_kid, ekologi_sam = _kor_k20_och_spara(
                app,
                fragemapp,
                proj_id,
                f"{konfig.projekt_id}-ekologi",
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": f"{konfig.projekt_id}-ekologi",
                    "beskrivning": (
                        f"Ekologisk konnektivitet ({konfig.ekologi_natverk}; "
                        f"{konfig.ekologi_kvalitetskalla_notis})."
                    ),
                    "scenarier": scenarier_k20,
                    "analyser": [
                        {
                            "id": "konnektivitet",
                            "losare": "ekologi.konnektivitet",
                            "parametrar": {
                                "natverk": konfig.ekologi_natverk,
                                "cellstorlek_m": 10.0,
                                "max_flackar": 120,
                            },
                            "indata": {"geografi": geo_manifest_rel},
                        }
                    ],
                    "jamforelser": [
                        {
                            "analys": "konnektivitet",
                            "utdata": "stromtathet",
                            "fore": "fore",
                            "efter": "efter",
                            "troskel": 0.01,
                        }
                    ],
                },
                mal_rot / "ekologi",
                borttagna_prefix=rensa_prefix,
            )
            ekologi_api = _post_json(
                app,
                "/api/analys/ekologi",
                {
                    "omrade_id": proj_id,
                    "natverk": konfig.ekologi_natverk,
                    "scenario": konfig.scenario_slug,
                    "cellstorlek_m": 10.0,
                },
            )
            _skriv_json(mal_rot / "ekologi" / "ekologi_api.json", ekologi_api)

            gyf_res = _post_json(
                app,
                "/api/analys/gyf",
                {
                    "omrade_id": proj_id,
                    "profil": "goteborg",
                    "scenario": konfig.scenario_slug,
                },
            )
            if isinstance(gyf_res.get("tillgangliga_profiler"), list):
                gyf_res["tillgangliga_profiler"] = [
                    p
                    for p in gyf_res["tillgangliga_profiler"]
                    if p.get("profil_id") == "goteborg"
                ]
            _skriv_api_manifest(
                modul="webb.analys.gyf",
                ut_mapp=mal_rot / "gyf",
                indata_filer=[("k1_recept", k1_ruta_mapp / "recept.json")],
                parametrar={"profil": "goteborg", "scenario": konfig.scenario_slug},
                resultat_data=gyf_res,
                resultat_filnamn="gyf.json",
                matvarden={
                    "gyf_fore": float(gyf_res["fore"]["gyf"]),
                    "gyf_efter": float(gyf_res["efter"]["gyf"]),
                },
                varningar=gyf_res.get("varningar", []),
            )
            ekologi_tid_s = round(time.perf_counter() - t0, 3)
            print(f"[{konfig.projekt_id}] 4/9 ekologi+gyf klar ({ekologi_tid_s} s)", flush=True)

            # 5. Buller (CPU/Rust Nord2000-skiss + GPU baslinje + Web API)
            t0 = time.perf_counter()
            buller_seg_k21 = [
                {
                    "id": s["id"],
                    "koordinater": s["koordinater"],
                    "adt_fordon_dygn": s["adt_fordon_dygn"],
                    "hastighet_km_h": s["hastighet_km_h"],
                    "andel_tung_pct": s["andel_tung_pct"],
                }
                for s in vagsegment
            ]
            buller_kid, buller_sam = _kor_k20_och_spara(
                app,
                fragemapp,
                proj_id,
                f"{konfig.projekt_id}-buller",
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": f"{konfig.projekt_id}-buller",
                    "beskrivning": (
                        "Vägtrafikbuller (skiss, NORD2000_KONFORM = False) "
                        "med öppna Göteborgs-ÅMVD."
                    ),
                    "scenarier": scenarier_k20,
                    "analyser": [
                        {
                            "id": "buller",
                            "losare": "buller.nord2000",
                            "parametrar": {
                                "vagsegment": buller_seg_k21,
                                "mottagarhojd_m": 2.0,
                                "raster_cell_m": 10.0,
                                "segment_langd_m": 25.0,
                                "fasad_steg_m": 20.0,
                                "max_vaningar": 1,
                                "reflexordning": 1,
                                "karna": "nord2000",
                                "enhet": "cpu",
                            },
                        }
                    ],
                },
                mal_rot / "buller",
                borttagna_prefix=rensa_prefix,
            )
            # GPU/baslinje-benchmark direkt via BullerNord2000
            gpu_baslinje_dir = mal_rot / "buller" / "gpu_baslinje"
            gpu_baslinje_dir.mkdir(parents=True, exist_ok=True)
            b_losare = BullerNord2000()
            b_param = b_losare.validera_parametrar(
                {
                    "vagsegment": buller_seg_k21,
                    "mottagarhojd_m": 2.0,
                    "raster_cell_m": 10.0,
                    "segment_langd_m": 25.0,
                    "fasad_steg_m": 20.0,
                    "max_vaningar": 1,
                    "reflexordning": 0,
                    "karna": "baslinje",
                    "enhet": buller_gpu_enhet,
                }
            )
            t_gpu_b = time.perf_counter()
            b_ut = b_losare.kor(
                LosarKontext(
                    scenario=RutScenario(id="fore", nyckel=bas_rutor[0].hash, rutor=bas_rutor),
                    parametrar=b_param,
                    indata={},
                    beroenden={},
                    utmapp=gpu_baslinje_dir,
                )
            )
            gpu_buller_tid_s = round(time.perf_counter() - t_gpu_b, 4)
            skriv_manifest(
                skapa_manifest(
                    modul="buller.nord2000.gpu_baslinje",
                    indata=[
                        FilPost(
                            "trafik",
                            "trafiksegment.json",
                            sha256_fil(indata / "trafiksegment.json"),
                        )
                    ],
                    parametrar={"karna": "baslinje", "enhet": buller_gpu_enhet},
                    utdata=[
                        FilPost(roll, fnamn, sha256_fil(gpu_baslinje_dir / fnamn))
                        for roll, fnamn in sorted(b_ut.filer.items())
                    ],
                    matvarden={**b_ut.matvarden, "kortid_s": gpu_buller_tid_s},
                    varningar=list(b_ut.varningar),
                ),
                gpu_baslinje_dir / "run.json",
            )
            buller_api = _post_json(
                app,
                "/api/analys/buller",
                {
                    "omrade_id": proj_id,
                    "scenario": konfig.scenario_slug,
                    "vagsegment": buller_seg_k21,
                    "raster_cell_m": 10.0,
                    "segment_langd_m": 25.0,
                    "fasad_steg_m": 20.0,
                    "max_vaningar": 1,
                    "reflexordning": 0,
                },
            )
            _skriv_json(mal_rot / "buller" / "buller_api.json", buller_api)
            buller_tid_s = round(time.perf_counter() - t0, 3)
            print(f"[{konfig.projekt_id}] 5/9 buller klar ({buller_tid_s} s)", flush=True)

            # 6. Luft (K21 wgpu LBM vindkomfort + halt + mkn + webb luft_skiss)
            t0 = time.perf_counter()
            indata_k20_dir = fragemapp / "indata_k20"
            indata_k20_dir.mkdir(parents=True, exist_ok=True)
            vagar_gpkg = _skriv_vagar_gpkg(vagsegment, indata_k20_dir / "vagar.gpkg")
            vader_csv = indata_k20_dir / "vader_vind.csv"
            shutil.copy2(indata / "vader_luft" / "vader_vind.csv", vader_csv)
            vagar_rel = vagar_gpkg.relative_to(fragemapp).as_posix()
            vader_rel = vader_csv.relative_to(fragemapp).as_posix()
            luft_kid, luft_sam = _kor_k20_och_spara(
                app,
                fragemapp,
                proj_id,
                f"{konfig.projekt_id}-luft",
                {
                    "kontrakt": "K20/v1",
                    "fraga_id": f"{konfig.projekt_id}-luft",
                    "beskrivning": (
                        "3D-luft (LBM vindkomfort och spridning) samt MKN-intervall med SMHI "
                        "station 71420 Göteborg A och bakgrundshalt (skiss utan CEDVAL-validering)."
                    ),
                    "scenarier": {"fore": {"bas": k1_ruta_rel}},
                    "analyser": [
                        {
                            "id": "vindkomfort",
                            "losare": "luft.vindkomfort",
                            "parametrar": {
                                "dx_m": 8.0,
                                "riktningar": 4,
                                "genomstromningar": 0.5,
                                "kriterium": "nen8100",
                                "backend": luft_backend,
                                "metod": "lbm",
                            },
                            "indata": {"vader": vader_rel},
                        },
                        {
                            "id": "halt",
                            "losare": "luft.halt",
                            "parametrar": {
                                "dx_m": 8.0,
                                "riktningar": 4,
                                "genomstromningar": 0.5,
                                "amne": "NOx",
                                "backend": luft_backend,
                                "metod": "lbm",
                            },
                            "indata": {"vagar": vagar_rel, "vader": vader_rel},
                        },
                        {
                            "id": "mkn",
                            "losare": "luft.mkn",
                            "beror_pa": ["halt"],
                            "parametrar": {
                                "bakgrund_ug_m3": no2_bg_arsmedel,
                                "emissionsfaktor_intervall": [0.85, 1.15],
                                "grans_dygn_ug_m3": 50.0,
                                "max_dygn_ar": 35,
                            },
                        },
                    ],
                },
                mal_rot / "luft",
                borttagna_prefix=rensa_prefix,
            )
            luft_skiss_res = _post_json(
                app,
                "/api/analys/luft_skiss",
                {
                    "omrade_id": proj_id,
                    "scenario": konfig.scenario_slug,
                    "anvand_skiss_schablon": True,
                    "vagsegment": vagsegment,
                },
            )
            _skriv_json(mal_rot / "luft" / "luft_skiss.json", luft_skiss_res)
            luft_tid_s = round(time.perf_counter() - t0, 3)
            print(f"[{konfig.projekt_id}] 6/9 luft klar ({luft_tid_s} s)", flush=True)

            # 7. Rutt (POST /api/rutt mot Göteborgs K1-ruta)
            t0 = time.perf_counter()
            rutt_res = _post_json(
                app,
                "/api/rutt",
                {
                    "omrade_id": "goteborg_rutt",
                    "tillat_testvarden": True,
                    "gransdjup_m": 0.20,
                    "fordon_typ": "slacksbil",
                    "max_aterkomsttid_ar": 100.0,
                    "klimatfaktor": 1.24,
                    "tidshorisont_ar": 50.0,
                    "antal_insatser": 2,
                },
            )
            rutt_dir = mal_rot / "rutt"
            rutt_dir.mkdir(parents=True, exist_ok=True)
            rutt_json_fil = _skriv_json(rutt_dir / "rutt_resultat.json", rutt_res)
            rutt_m_raw = dict(rutt_res["manifest"])
            rutt_m_raw["utdata"] = [
                {
                    "roll": "rutt_resultat",
                    "fil": rutt_json_fil.name,
                    "sha256": sha256_fil(rutt_json_fil),
                }
            ]
            skriv_manifest(RunManifest.fran_dict(rutt_m_raw), rutt_dir / "run.json")
            rutt_tid_s = round(time.perf_counter() - t0, 3)
            print(f"[{konfig.projekt_id}] 7/9 rutt klar ({rutt_tid_s} s)", flush=True)

            # 8. Surrogat (ParametriseradMall + LHS + FlodenMotor statisk & 2D)
            t0 = time.perf_counter()
            k1_obj = las_k1(k1_filer(k1_ruta_mapp))
            bas_recept = json.loads((k1_ruta_mapp / "recept.json").read_text(encoding="utf-8"))
            bas_sha = str(bas_recept["recept_sha256"])
            mall, mottagare = konfig.surrogat_byggare(bas_sha)
            urval = LatinHypercubeUrval(slumpfro=42)
            punkter = urval.valj_punkter(mall, 4)
            m_stat = FlodenMotor("statisk")
            m_stat.forbered_bas(k1_obj, bas_recept_sha256=bas_sha)
            m_2d = FlodenMotor("2d", subgrid_faktor=4)
            surr_res = []
            for p_lhs in punkter:
                lapp, r_param = bygg_lapp_och_regn(mall, p_lhs, bas_recept_sha256=bas_sha)
                p_sha = berakna_punkt_sha256(mall, p_lhs, bas_recept_sha256=bas_sha)
                lappad = _tillampa_lapp_snabb(k1_obj, lapp, bas_sha)
                surr_res.append(
                    m_stat.kor(
                        lappad,
                        {
                            **r_param,
                            "initialforlust_mm": {
                                1: 1.0,
                                4: 5.0,
                                5: 5.0,
                                6: 3.0,
                                8: 0.0,
                                9: 0.0,
                            },
                        },
                        mottagare,
                        p_sha,
                    )
                )
                surr_res.append(
                    m_2d.kor(
                        lappad,
                        {**r_param, "initialforlust_mm": 2.0, "jordart": "sand"},
                        mottagare,
                        p_sha,
                    )
                )
            surr_dir = mal_rot / "surrogat"
            surr_dir.mkdir(parents=True, exist_ok=True)
            skriv_forskningsdataset(
                surr_res,
                mall,
                surr_dir,
                punkter=punkter,
                mottagare=mottagare,
                bas_recept_sha256=bas_sha,
                inkludera_geometrier=False,
                indata=[
                    FilPost(
                        "k1_recept",
                        "recept.json",
                        sha256_fil(k1_ruta_mapp / "recept.json"),
                    )
                ],
                extra_parametrar={"urvalsstrategi": urval.namn, "slumpfro": 42, "antal_punkter": 4},
            )
            surrogat_tid_s = round(time.perf_counter() - t0, 3)
            print(f"[{konfig.projekt_id}] 8/9 surrogat klar ({surrogat_tid_s} s)", flush=True)

            # 9. Rapport (buller, luft, samlad + markdown)
            t0 = time.perf_counter()
            tjanst = FlodenTjanst(app, rot=repo_rot, mcp_mapp=bas / "mcp")
            rt = RapportTjanst(tjanst, lokala_forval={})
            rap_buller = _exportera_formell_rapport(
                rt,
                proj_id,
                amne="buller",
                korningar=[buller_kid],
                mal_dir=mal_rot / "rapport" / "buller",
            )
            rap_luft = _exportera_formell_rapport(
                rt,
                proj_id,
                amne="luft",
                korningar=[luft_kid],
                mal_dir=mal_rot / "rapport" / "luft",
            )
            rap_samlad = _exportera_formell_rapport(
                rt,
                proj_id,
                amne="samlad",
                amnen=["skyfall", "dagsljus", "ekologi", "luft", "buller"],
                korningar=[skyfall_kid, dagsljus_kid, ekologi_kid, luft_kid, buller_kid],
                fragor=["SK-01", "SK-06", "DL-01", "EK-01", "LU-01", "BU-01", "BU-05", "BU-15"],
                mal_dir=mal_rot / "rapport" / "samlad",
            )

            buller_fore_mv = next(
                j["matvarden"]
                for j in buller_sam["jobb"]
                if j["analys"] == "buller" and j["scenario"] == "fore"
            )
            luft_halt_mv = next(
                j["matvarden"] for j in luft_sam["jobb"] if j["analys"] == "halt"
            )
            md_filer = _skriv_markdown_rapporter(
                mal_dir=mal_rot / "rapport" / "markdown",
                konfig=konfig,
                buller_run_fil=mal_rot / "buller" / "buller" / "fore" / "run.json",
                luft_run_fil=mal_rot / "luft" / "halt" / "fore" / "run.json",
                laeq_max_dba=float(buller_fore_mv.get("laeq_max_dba") or 0.0),
                nox_max_ug_m3=float(luft_halt_mv.get("max_arsmedel_ug_m3") or 0.0),
            )
            rapport_tid_s = round(time.perf_counter() - t0, 3)
            print(f"[{konfig.projekt_id}] 9/9 rapport klar ({rapport_tid_s} s)", flush=True)

            # Sammanställ nyckeltal och run.json-inventering
            terr_arr, _ = las_geotiff(k1_ruta_mapp / "terrang.tif")
            skyfall_stat_fore = next(
                j["matvarden"]
                for j in skyfall_sam["jobb"]
                if j["analys"] == "statisk" and j["scenario"] == "fore"
            )
            skyfall_2d_fore = next(
                j["matvarden"]
                for j in skyfall_sam["jobb"]
                if j["analys"] == "skyfall_2d" and j["scenario"] == "fore"
            )
            lut_mv = next(
                j["matvarden"]
                for j in skyfall_sam["jobb"]
                if j["analys"] == "lutning" and j["scenario"] == "fore"
            )
            dag_svf_fore = next(
                j["matvarden"]
                for j in dagsljus_sam["jobb"]
                if j["analys"] == "svf_mark" and j["scenario"] == "fore"
            )
            dag_sol_fore = next(
                j["matvarden"]
                for j in dagsljus_sam["jobb"]
                if j["analys"] == "soltimmar_mark" and j["scenario"] == "fore"
            )
            dag_vsc_fore = next(
                j["matvarden"]
                for j in dagsljus_sam["jobb"]
                if j["analys"] == "vsc_fasad" and j["scenario"] == "fore"
            )
            eko_fore = next(
                j["matvarden"]
                for j in ekologi_sam["jobb"]
                if j["scenario"] == "fore"
            )
            eko_efter = next(
                j["matvarden"]
                for j in ekologi_sam["jobb"]
                if j["scenario"] == "efter"
            )
            luft_vk_mv = next(
                j["matvarden"] for j in luft_sam["jobb"] if j["analys"] == "vindkomfort"
            )
            luft_mkn_mv = next(
                j["matvarden"] for j in luft_sam["jobb"] if j["analys"] == "mkn"
            )

            # Surrogat mottagardjup
            surr_mottagare: dict[str, Any] = {}
            for m_namn in sorted({r.motor_namn for r in surr_res}):
                del_r = [r for r in surr_res if r.motor_namn == m_namn]
                m_map: dict[str, Any] = {}
                for mot in mottagare:
                    djup = [r.djup_per_mottagare_m[mot.mottagare_id] for r in del_r]
                    d_min, d_max = min(djup), max(djup)
                    st = klassificera_besked(d_min, d_max, mot.gransvarde_m)
                    m_map[mot.mottagare_id] = {
                        "gransvarde_m": mot.gransvarde_m,
                        "min_m": round(d_min, 4),
                        "max_m": round(d_max, 4),
                        "besked": st,
                        "besked_etikett": BESKED_ETIKETTER[st],
                    }
                surr_mottagare[m_namn] = m_map

            run_manifests = sorted(
                p.relative_to(mal_rot).as_posix() for p in mal_rot.rglob("run.json")
            )
            total_tid_s = round(time.perf_counter() - t_tot_start, 3)

            sammanfattning: dict[str, Any] = {
                "kontrakt": "floden-exempel-sammanfattning/v1",
                "projekt_id": konfig.projekt_id,
                "namn": konfig.projekt_namn,
                "kommun": "goteborg",
                "karna_3011": karna_3011,
                "oppen": True,
                "licens": "CC0-1.0 / CC-BY-4.0 (SMHI)",
                "skapat": datetime.now(UTC).isoformat(timespec="seconds"),
                "kord_med_enhet": {"buller_baslinje": buller_gpu_enhet, "luft": luft_backend},
                "gpu_diagnostik": gpu_diag,
                "terrang": {
                    "min_rh2000_m": round(float(terr_arr.min()), 2),
                    "max_rh2000_m": round(float(terr_arr.max()), 2),
                    "relief_m": round(float(terr_arr.max() - terr_arr.min()), 2),
                    "max_lutning_grader": round(float(lut_mv.get("max_lutning_grader", 0.0)), 2),
                },
                "domaner": {
                    "skyfall": {
                        "statisk_max_djup_m": round(float(skyfall_stat_fore["max_djup_m"]), 4),
                        "tvad_max_djup_m": round(float(skyfall_2d_fore["max_djup_m"]), 4),
                        "intervall_fore_max_djup_m": round(
                            float(vatten_iv["fore"]["sammanfattning"]["storsta_max_djup_m"]), 4
                        ),
                        "intervall_efter_max_djup_m": round(
                            float(vatten_iv["efter"]["sammanfattning"]["storsta_max_djup_m"]), 4
                        ),
                        "kortid_s": skyfall_tid_s,
                    },
                    "dagsljus": {
                        "svf_medel_fore": round(float(dag_svf_fore.get("svf_medel", 0.0)), 4),
                        "soltimmar_medel_fore": round(
                            float(dag_sol_fore.get("soltimmar_medel_h", 0.0)), 3
                        ),
                        "vsc_medel_pct_fore": round(
                            float(dag_vsc_fore.get("vsc_medel_procent") or 0.0), 2
                        ),
                        "svf_intervall_fore_max_medel": round(
                            float(svf_iv["fore"]["svf_max_medel"]), 4
                        ),
                        "svf_intervall_efter_max_medel": round(
                            float(svf_iv["efter"]["svf_max_medel"]), 4
                        ),
                        "kortid_s": dagsljus_tid_s,
                    },
                    "utci": {
                        "forval": "platsens_smhi_p95",
                        "fore_medel_c": round(float(utci_res["fore"]["utci_medel_c"]), 2),
                        "efter_medel_c": round(float(utci_res["efter"]["utci_medel_c"]), 2),
                        "kortid_s": utci_tid_s,
                    },
                    "gyf": {
                        "profil": "goteborg",
                        "fore": round(float(gyf_res["fore"]["gyf"]), 3),
                        "efter": round(float(gyf_res["efter"]["gyf"]), 3),
                    },
                    "ekologi": {
                        "natverk": konfig.ekologi_natverk,
                        "kvalitetskalla": konfig.ekologi_kvalitetskalla_notis,
                        "eca_fore_m2": round(float(eko_fore["eca_m2"]), 1),
                        "eca_efter_m2": round(float(eko_efter["eca_m2"]), 1),
                        "antal_flackar_fore": int(eko_fore["antal_flackar"]),
                        "kortid_s": ekologi_tid_s,
                    },
                    "buller": {
                        "metodstatus": str(BULLER_METODSTATUS),
                        "nord2000_konform": bool(NORD2000_KONFORM),
                        "rapport_sparrad": bool(RAPPORT_SPARRAD),
                        "nord2000_cpu_max_laeq_dba": round(
                            float(buller_fore_mv.get("laeq_max_dba") or 0.0), 2
                        ),
                        "baslinje_gpu_enhet": buller_gpu_enhet,
                        "baslinje_gpu_max_laeq_dba": round(
                            float(b_ut.matvarden.get("laeq_max_dba") or 0.0), 2
                        ),
                        "baslinje_gpu_kortid_s": gpu_buller_tid_s,
                        "kortid_s": buller_tid_s,
                    },
                    "luft": {
                        "metodstatus": "skiss",
                        "cedval_validerad": False,
                        "backend": str(luft_vk_mv.get("backend", luft_backend)),
                        "berakningsplats": str(luft_vk_mv.get("berakningsplats", "")),
                        "vind_forstarkning_max": round(
                            float(luft_vk_mv.get("forstarkning_max") or 0.0), 3
                        ),
                        "nox_3d_max_arsmedel_ug_m3": round(
                            float(luft_halt_mv.get("max_arsmedel_ug_m3") or 0.0), 3
                        ),
                        "mkn_bakgrund_no2_ug_m3": round(no2_bg_arsmedel, 3),
                        "mkn_dygn_over_50_intervall": [
                            int(luft_mkn_mv.get("lagst_antal_dygn", 0)),
                            int(luft_mkn_mv.get("hogst_antal_dygn", 0)),
                        ],
                        "luft_skiss_no2_tot_ug_m3": round(
                            float(luft_skiss_res["totalt"]["no2_arsmedel_ug_m3"]), 2
                        ),
                        "kortid_s": luft_tid_s,
                    },
                    "rutt": {
                        "antal_kanter_totalt": int(rutt_res["antal_kanter_totalt"]),
                        "antal_kanter_med_risk": int(rutt_res["antal_kanter_med_risk"]),
                        "max_kumulativ_kant_sannolikhet": round(
                            float(rutt_res["max_kumulativ_kant_sannolikhet"]), 4
                        ),
                        "kortid_s": rutt_tid_s,
                    },
                    "surrogat": {
                        "mall_id": mall.mall_id,
                        "antal_lhs_punkter": len(punkter),
                        "mottagare": surr_mottagare,
                        "kortid_s": surrogat_tid_s,
                    },
                    "rapport": {
                        "buller": rap_buller,
                        "luft": rap_luft,
                        "samlad": rap_samlad,
                        "markdown": md_filer,
                        "kortid_s": rapport_tid_s,
                    },
                },
                "run_manifests": run_manifests,
                "total_kortid_s": total_tid_s,
                "bristdokument": "docs/buller-och-luft-brister.md",
            }
            sam_json_ut = (
                mal_rot.parent / "sammanfattning.json"
                if mal_rot == ex_rot / "resultat"
                else mal_rot / "sammanfattning.json"
            )
            _skriv_json(sam_json_ut, sammanfattning)
            sam_md_ut = (
                ex_rot / "sammanfattning.md"
                if mal_rot == ex_rot / "resultat"
                else mal_rot / "sammanfattning.md"
            )
            _skriv_markdown_sammanfattning(sam_md_ut, sammanfattning, konfig)
            _rensa_prefix_i_katalog(mal_rot, rensa_prefix)
            return sammanfattning
        finally:
            app.stang()


def _tillampa_lapp_snabb(k1: Any, lapp: Any, bas_sha: str) -> Any:
    from lapp.tillampa import tillampa_lapp

    return tillampa_lapp(
        k1.mark_z,
        k1.osakerhet_z,
        k1.markslag,
        k1.geo,
        lapp,
        bas_brytlinjer=k1.brytlinjer,
        bas_oppningar=k1.oppningar,
        bas_recept_sha256=bas_sha,
    )


def _skriv_markdown_sammanfattning(
    fil: Path, s: Mapping[str, Any], konfig: GoteborgExempelKonfig
) -> None:
    d = s["domaner"]
    t = s["terrang"]
    diag = s.get("gpu_diagnostik") or {}
    adapter = diag.get("wgpu_adapter") or {}
    adapter_device = str(adapter.get("device") or "").strip()
    adapter_backend = str(adapter.get("backend_type") or "").strip()
    enhet_info = f"{s['kord_med_enhet']['buller_baslinje']} / {s['kord_med_enhet']['luft']}"
    if adapter_device and adapter_backend:
        gpu_rad = f"{adapter_device} ({adapter_backend}; {enhet_info})"
    else:
        dev_namn = (
            adapter_device
            or adapter_backend
            or str(diag.get("device_namn") or "").strip()
            or str(diag.get("backend_typ") or "").strip()
            or str(diag.get("rekommenderad_berakningsplats") or "").strip()
            or "CPU"
        )
        gpu_rad = f"{dev_namn} ({enhet_info})"
    n_run = len(s["run_manifests"])
    sky = d["skyfall"]
    dag = d["dagsljus"]
    utc = d["utci"]
    gyf = d["gyf"]
    eko = d["ekologi"]
    bul = d["buller"]
    luf = d["luft"]
    rut = d["rutt"]
    sur = d["surrogat"]
    rap = d["rapport"]
    rader = [
        f"# Sammanfattning: {s['namn']}",
        "",
        f"- **Projekt-ID:** `{s['projekt_id']}` (kommun: `goteborg`, EPSG:3011, RH 2000)",
        f"- **Karaktär:** {konfig.omrade_karaktar}",
        f"- **Licens:** {s['licens']} (`oppenhet.toml`: `oppen = true`, 0 stängda data)",
        f"- **Beräkningsenhet:** {gpu_rad}",
        f"- **Total körtid:** {s['total_kortid_s']} s ({n_run} verifierade `run.json`-manifest)",
        "",
        "## Viktiga metodbrasklappar (`buller` och `luft`)",
        "",
        f"> **Buller (`metodstatus = \"skiss\"`, "
        f"`NORD2000_KONFORM = {bul['nord2000_konform']}`):** "
        "Testsvit grupp N är inte godkänd (33/80), Rust-kärnan antar homogen atmosfär och "
        "resultaten får inte användas för formell riktvärdesprövning. "
        "**Luft (`metodstatus = \"skiss\"`, `cedval_validerad = False`):** "
        "3D-modellen saknar CEDVAL-vindtunnelvalidering och fotokemisk NO2-kemi; MKN-intervallet "
        "är en känslighetsgräns, inte en statistisk konfidens. "
        "Fullständig genomgång finns i "
        "[`docs/buller-och-luft-brister.md`](../../docs/buller-och-luft-brister.md).",
        "",
        "## Uppmätta körresultat per domän",
        "",
        "| Domän | Huvudmått (uppmätt vid körning) | Körtid (s) |",
        "|---|---|---:|",
        (
            f"| **Terräng & Geometri** | Höjdspann {t['min_rh2000_m']}–{t['max_rh2000_m']} "
            f"m RH 2000 (relief {t['relief_m']} m), "
            f"max lutning {t['max_lutning_grader']}° | – |"
        ),
        (
            f"| **Skyfall & Intervall (M2)** | Statisk max {sky['statisk_max_djup_m']} m, "
            f"2D max {sky['tvad_max_djup_m']} m; M2-intervall "
            f"{sky['intervall_fore_max_djup_m']} → {sky['intervall_efter_max_djup_m']} m | "
            f"{sky['kortid_s']} |"
        ),
        (
            f"| **Dagsljus & SVF-intervall (M2)** | SVF medel {dag['svf_medel_fore']}, "
            f"soltimmar {dag['soltimmar_medel_fore']} h, VSC {dag['vsc_medel_pct_fore']} %; "
            f"SVF-intervall {dag['svf_intervall_fore_max_medel']} → "
            f"{dag['svf_intervall_efter_max_medel']} | {dag['kortid_s']} |"
        ),
        (
            f"| **Mikroklimat (UTCI)** | SMHI p95 (`Göteborg A` 2025): "
            f"före {utc['fore_medel_c']} °C → efter {utc['efter_medel_c']} °C | "
            f"{utc['kortid_s']} |"
        ),
        f"| **GYF (`profil=\"goteborg\"`)** | Före {gyf['fore']} → efter {gyf['efter']} | – |",
        (
            f"| **Ekologi (`{eko['natverk']}`)** | ECA före {eko['eca_fore_m2']} m² → "
            f"efter {eko['eca_efter_m2']} m² ({eko['antal_flackar_fore']} fläckar; "
            f"{eko['kvalitetskalla']}) | {eko['kortid_s']} |"
        ),
        (
            f"| **Buller (skiss, ej Nord2000-konform)** | Nord2000-CPU max "
            f"{bul['nord2000_cpu_max_laeq_dba']} dBA; Baslinje ({bul['baslinje_gpu_enhet']}) "
            f"max {bul['baslinje_gpu_max_laeq_dba']} dBA ({bul['baslinje_gpu_kortid_s']} s) | "
            f"{bul['kortid_s']} |"
        ),
        (
            f"| **Luft (skiss, ej CEDVAL-validerad)** | `{luf['backend']}` "
            f"(`{luf['berakningsplats']}`): vindförst. max {luf['vind_forstarkning_max']}, "
            f"3D NOx max {luf['nox_3d_max_arsmedel_ug_m3']} µg/m³, "
            f"luft_skiss NO2 {luf['luft_skiss_no2_tot_ug_m3']} µg/m³ | {luf['kortid_s']} |"
        ),
        (
            f"| **Rutt (framkomlighet)** | {rut['antal_kanter_med_risk']}/"
            f"{rut['antal_kanter_totalt']} kanter med risk, "
            f"max kumulativ sannolikhet {rut['max_kumulativ_kant_sannolikhet']} | "
            f"{rut['kortid_s']} |"
        ),
        (
            f"| **Surrogat (`{sur['mall_id']}`)** | {sur['antal_lhs_punkter']} LHS-punkter × "
            f"(`statisk` + `2d`), `dataset.parquet` | {sur['kortid_s']} |"
        ),
        (
            "| **Rapport (M3)** | Godkända & exporterade skissrapporter: "
            "`buller`, `luft`, `samlad` (.pdf/.docx/.json) + Markdown | "
            f"{rap['kortid_s']} |"
        ),
        "",
        "## Exporterade rapporter & `run.json`-manifest",
        "",
        (
            f"- Bullerrapport: `{rap['buller']['pdf']}`, "
            f"`{rap['buller']['docx']}`, `{rap['buller']['rapport_json']}`"
        ),
        (
            f"- Luftrapport: `{rap['luft']['pdf']}`, "
            f"`{rap['luft']['docx']}`, `{rap['luft']['rapport_json']}`"
        ),
        (
            f"- Samlad rapport: `{rap['samlad']['pdf']}`, "
            f"`{rap['samlad']['docx']}`, `{rap['samlad']['rapport_json']}`"
        ),
        "",
        "Samtliga `run.json`-manifest under `resultat/`:",
        *[f"- `resultat/{rf}`" for rf in s["run_manifests"]],
        "",
    ]
    fil.write_text("\n".join(rader), encoding="utf-8")


def kor_cli(konfig: GoteborgExempelKonfig, argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=f"Kör öppet Göteborgsexempel: {konfig.projekt_namn}")
    ap.add_argument(
        "--utdata-rot",
        type=Path,
        default=None,
        help="Valfri utdatamapp (default: exempel/<projekt>/resultat).",
    )
    ap.add_argument(
        "--enhet",
        choices=("auto", "cpu", "wgpu"),
        default="auto",
        help="Beräkningsenhet för buller baslinje och luft 3D-LBM (default: auto).",
    )
    args = ap.parse_args(argv)
    sam = kor_goteborg_exempel(konfig, utdata_rot=args.utdata_rot, enhet=args.enhet)
    print(
        f"[OK] {sam['projekt_id']}: {len(sam['run_manifests'])} run.json, "
        f"total körtid {sam['total_kortid_s']} s"
    )
    return 0
