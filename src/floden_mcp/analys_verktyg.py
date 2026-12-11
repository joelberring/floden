# ruff: noqa: E501
"""MCP-verktyg för projektbundna skissanalyser: `analys_gyf`, `analys_utci`, `analys_luft_skiss` och `analys_buller`.

Samtliga verktyg anropar exakt samma deterministiska analys- och lagringsfunktioner som webb-API:t
(`webb.gyf_utci`, `webb.cad_buller_api`, `webb.analys_lagring`), kräver rollen `utredare` (via
`SKRIVVERKTYG` i `server.py`) och respekterar K38-öppenhetsspärren (`Oppenhet`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from floden_mcp.karna_api import PROJEKT_ID, FlodenFel, FlodenTjanst
from floden_mcp.oppenhet import Oppenhet, OppenhetNekad
from webb.fel import FlodenWebbFel

Modell = Annotated[
    str | None,
    Field(
        description="Valfritt: vilken AI-modell som styr anropet (t.ex. 'claude-opus-5'). "
        "Loggas i körloggen; påverkar inget resultat."
    ),
]
Roll = Annotated[
    str | None,
    Field(
        description="Valfritt: modellens roll i arbetet (t.ex. 'utforskare', 'skribent'). "
        "Loggas i körloggen; påverkar inget resultat."
    ),
]
Projekt = Annotated[
    str,
    Field(
        description="Projekt-id: 'demokvarteret' eller id:t för ett projekt du har rollen "
        "utredare i (projekt_lista). Projekt vars underlag inte är öppna data nekas."
    ),
]

ANALYS_SKRIVVERKTYG: frozenset[str] = frozenset(
    {"analys_gyf", "analys_utci", "analys_luft_skiss", "analys_buller"}
)


def _webbfel_till_flodenfel(exc: FlodenWebbFel) -> FlodenFel:
    if exc.status_kod == 503:
        # Alla platser upptagna (åtgärdsplan 2.1): GYF och UTCI kan nu få 503, vilket de aldrig
        # fick förut. Säg det begripligt och när man kan försöka igen, inte ett rått HTTP-fel.
        sekunder = getattr(exc, "retry_after_s", None)
        nar = f"försök igen om {int(sekunder)} s" if sekunder else "försök igen om en stund"
        return FlodenFel(f"Servern är upptagen, {nar}. ({exc})", "upptagen")
    kod = {
        400: "fel_indata",
        403: "behorighet",
        404: "okand",
        409: "ej_klar",
        413: "fel_indata",
        422: "ogiltig",
    }.get(exc.status_kod, f"http_{exc.status_kod}")
    return FlodenFel(str(exc), kod)


def _kontrollera_projekt(
    tjanst: FlodenTjanst, oppenhet: Oppenhet, projekt: str
) -> Path | None:
    """Verifierar att `projekt` är känt (aldrig intern testsvitsarea) och uppfyller K38-öppenhet."""
    pid = projekt.strip()
    if not pid:
        raise FlodenFel("Projekt-id saknas eller är tomt.", "fel_indata")
    if pid == PROJEKT_ID:
        return None
    pm = tjanst.projektmapp(pid)
    if pm is None or not pm.is_dir():
        raise FlodenFel(f"Okänt projekt '{pid}'.", "okand")
    try:
        oppenhet.kontrollera_sokvag(pm)
    except OppenhetNekad as exc:
        raise FlodenFel(str(exc), "nekad_oppenhet") from exc
    if tjanst.projekt_oppen(pid) is not True:
        raise FlodenFel(
            "Nekad: projektets underlag är inte öppna data. Innehåll härlett ur icke-öppna "
            "data lämnas inte ut via MCP. Inget har lämnats ut.",
            "nekad_oppenhet",
        )
    return pm


def _till_andligt_tal(v: Any) -> float | None:
    if isinstance(v, int | float) and not isinstance(v, bool):
        f = float(v)
        if math.isfinite(f):
            return f
    return None


def _bygg_vagsegment_fran_projekt_trafik(
    pm: Path, geo_rot: Path | None
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Hämtar kompletta väglänkar ur projektets klippta `lager.trafik` utan att gissa värden."""
    from webb.cad_buller_api import hamta_projekt_trafik
    from webb.gyf_utci import max_luft_skiss_segment

    trafik = hamta_projekt_trafik(pm, geo_rot=geo_rot)
    features = list(trafik.get("features") or [])
    kandidater: list[tuple[float, str, dict[str, Any]]] = []
    saknar_adt = 0
    saknar_hastighet = 0
    saknar_andel_tung = 0
    saknar_geometri = 0

    for feat in features:
        if not isinstance(feat, Mapping):
            continue
        props = feat.get("properties")
        geom = feat.get("geometry")
        if not isinstance(props, Mapping) or not isinstance(geom, Mapping):
            continue
        koord = geom.get("coordinates")
        if not isinstance(koord, list) or len(koord) < 2:
            saknar_geometri += 1
            continue
        lank_id = str(props.get("lank_id") or feat.get("id") or "").strip()
        if not lank_id:
            continue
        adt = _till_andligt_tal(props.get("adt_fordon_dygn"))
        if adt is None or adt < 0.0:
            saknar_adt += 1
            continue
        hast = _till_andligt_tal(props.get("hastighet_km_h"))
        if hast is None or hast <= 0.0:
            saknar_hastighet += 1
            continue
        tung = _till_andligt_tal(props.get("andel_tung_pct"))
        if tung is None or not (0.0 <= tung <= 100.0):
            saknar_andel_tung += 1
            continue
        seg = {
            "id": lank_id,
            "gatunamn": str(props.get("gatunamn") or lank_id),
            "koordinater": koord,
            "adt_fordon_dygn": adt,
            "hastighet_km_h": hast,
            "andel_tung_pct": tung,
        }
        kandidater.append((-adt, lank_id, seg))

    kandidater.sort(key=lambda item: (item[0], item[1]))
    max_seg = max_luft_skiss_segment()
    valda = [item[2] for item in kandidater[:max_seg]]
    urval = {
        "antal_lankar_i_utsnitt": len(features),
        "antal_kompletta": len(kandidater),
        "antal_anvanda": len(valda),
        "kapade_over_grans": max(0, len(kandidater) - len(valda)),
        "bortfiltrerade_saknar_adt": saknar_adt,
        "bortfiltrerade_saknar_hastighet": saknar_hastighet,
        "bortfiltrerade_saknar_andel_tung": saknar_andel_tung,
        "bortfiltrerade_saknar_geometri": saknar_geometri,
    }
    if not valda:
        # Serverns skäl (t.ex. att geografin saknar trafiklager) följer med felet (L7).
        varningar = " ".join(
            str(v).strip() for v in (trafik.get("varningar") or []) if str(v).strip()
        )
        raise FlodenFel(
            "Projektets klippta trafiklager saknar kompletta väglänkar med ÅDT, hastighet och "
            f"tung andel (i utsnitt: {len(features)} länkar; saknar ÅDT: {saknar_adt}, "
            f"hastighet: {saknar_hastighet}, tung andel: {saknar_andel_tung}). "
            + (f"Skäl: {varningar} " if varningar else "")
            + "Ange 'vagsegment' uttryckligen eller komplettera trafikuppgifterna i projektet.",
            "fel_indata",
        )
    return valda, urval


def registrera_analysverktyg(
    *,
    verktyg: Callable[..., Callable[[Callable[..., Any]], Callable[..., Any]]],
    tjanst: FlodenTjanst,
    oppenhet: Oppenhet,
) -> None:
    """Registrerar MCP-verktygen `analys_gyf`, `analys_utci` och `analys_luft_skiss`."""

    @verktyg(
        "analys_gyf",
        "Kör deterministisk grönytefaktor-analys (GYF, skiss) för ett projekt (läget idag eller "
        "sparat scenario). När spara=true sparas resultatet atomiskt i projektets "
        "analys_resultat/gyf/ och hämtas automatiskt in i rapporter för ekologi/samlad.",
    )
    def analys_gyf(
        projekt: Projekt = PROJEKT_ID,
        profil: Annotated[
            str | None,
            Field(
                description="GYF-profil: 'goteborg', 'stockholm' eller 'malmo' (standard: 'stockholm')."
            ),
        ] = None,
        scenario: Annotated[
            str | None,
            Field(description="Valfritt sparat scenario (slug) för före/efter-jämförelse."),
        ] = None,
        tillagg: Annotated[
            list[dict[str, Any]] | None,
            Field(description="Valfria extra GYF-tillägg [{tillagg_id, area_m2, faktor?, namn?}]."),
        ] = None,
        spara: Annotated[
            bool,
            Field(description="Spara deterministiskt resultat i projektets analys_resultat/gyf/ (förval true)."),
        ] = True,
        modell: Modell = None,
        roll: Roll = None,
    ) -> dict[str, Any]:
        from webb.gyf_utci import kor_gyf_analys

        pm = _kontrollera_projekt(tjanst, oppenhet, projekt)
        payload: dict[str, Any] = {"omrade_id": projekt.strip()}
        if profil is not None:
            payload["profil"] = profil
        if scenario is not None:
            payload["scenario"] = scenario
        if tillagg is not None:
            payload["tillagg"] = tillagg
        try:
            # En av serverns platser för tunga beräkningar, som i webben (åtgärdsplan 2.1).
            with tjanst.app.fragor.plats_efter_validering("GYF-analysen"):
                svar = kor_gyf_analys(
                    tjanst.app.kartverktyg,
                    tjanst.app.projekt,
                    payload,
                    spara=bool(spara),
                    projekt_mapp=pm,
                )
        except FlodenWebbFel as exc:
            raise _webbfel_till_flodenfel(exc) from exc
        return {**svar, "sparad": bool(spara and pm is not None)}

    @verktyg(
        "analys_utci",
        "Kör deterministisk mikroklimat- och värmestressanalys (UTCI/T_mrt med verklig SVF, skiss) "
        "för ett projekt (läget idag eller sparat scenario). När spara=true sparas resultatet i "
        "projektets analys_resultat/utci/ och hämtas automatiskt in i rapporter för dagsljus/samlad.",
    )
    def analys_utci(
        projekt: Projekt = PROJEKT_ID,
        scenario: Annotated[
            str | None,
            Field(description="Valfritt sparat scenario (slug) för före/efter-jämförelse."),
        ] = None,
        forval: Annotated[
            str | None,
            Field(
                description="Väderförval: 'varmebolja', 'sommardag', 'platsens_smhi_p95', "
                "'platsens_smhi_p99' eller 'anpassa'."
            ),
        ] = None,
        t_luft_c: Annotated[float | None, Field(description="Lufttemperatur (°C).")] = None,
        relativ_fuktighet_pct: Annotated[
            float | None, Field(description="Relativ luftfuktighet (%).")
        ] = None,
        vind_10m_m_s: Annotated[float | None, Field(description="Vindhastighet på 10 m höjd (m/s).")] = None,
        sol_direkt_w_m2: Annotated[float | None, Field(description="Direkt solstrålning (W/m²).")] = None,
        sol_diffus_w_m2: Annotated[float | None, Field(description="Diffus solstrålning (W/m²).")] = None,
        solhojd_grad: Annotated[float | None, Field(description="Solhöjd (grader).")] = None,
        solazimut_grad: Annotated[float | None, Field(description="Solazimut (grader).")] = None,
        antal_riktningar: Annotated[
            int | None, Field(description="Antal horisontriktningar för SVF (8–180).")
        ] = None,
        spara: Annotated[
            bool,
            Field(description="Spara deterministiskt resultat i projektets analys_resultat/utci/ (förval true)."),
        ] = True,
        modell: Modell = None,
        roll: Roll = None,
    ) -> dict[str, Any]:
        from webb.gyf_utci import kor_varmestress_analys

        pm = _kontrollera_projekt(tjanst, oppenhet, projekt)
        payload: dict[str, Any] = {"omrade_id": projekt.strip()}
        valfria: dict[str, Any] = {
            "scenario": scenario,
            "forval": forval,
            "t_luft_c": t_luft_c,
            "relativ_fuktighet_pct": relativ_fuktighet_pct,
            "vind_10m_m_s": vind_10m_m_s,
            "sol_direkt_w_m2": sol_direkt_w_m2,
            "sol_diffus_w_m2": sol_diffus_w_m2,
            "solhojd_grad": solhojd_grad,
            "solazimut_grad": solazimut_grad,
            "antal_riktningar": antal_riktningar,
        }
        for k, v in valfria.items():
            if v is not None:
                payload[k] = v
        try:
            with tjanst.app.fragor.plats_efter_validering("värmestressanalysen"):
                svar = kor_varmestress_analys(
                    tjanst.app.kartverktyg,
                    tjanst.app.projekt,
                    payload,
                    lager_cache=tjanst.app._varmestress_lager,  # noqa: SLF001
                    spara=bool(spara),
                    projekt_mapp=pm,
                )
        except FlodenWebbFel as exc:
            raise _webbfel_till_flodenfel(exc) from exc
        return {**svar, "sparad": bool(spara and pm is not None)}

    @verktyg(
        "analys_luft_skiss",
        "Kör deterministisk Luft-skissanalys (NORTRIP vägdamm + Gaussisk linjekälleskiss + SMHI "
        "vindros/bakgrund + fotostationär NO2-kemi, metodstatus skiss). Utan 'vagsegment' hämtas "
        "kompletta väglänkar ur projektets klippta trafiklager (utan att hitta på saknade fält). "
        "När spara=true sparas resultatet i projektets analys_resultat/luft_skiss/.",
    )
    def analys_luft_skiss(
        projekt: Projekt = PROJEKT_ID,
        scenario: Annotated[
            str | None,
            Field(description="Valfritt scenarionamn för lagring (standard: 'nulage')."),
        ] = None,
        vagsegment: Annotated[
            list[dict[str, Any]] | None,
            Field(
                description="Valfria vägsegment [{id, adt_fordon_dygn, hastighet_km_h, "
                "andel_tung_pct, koordinater|langd_m, ...}]; utelämnat hämtar kompletta "
                "länkar från projektets trafiklager."
            ),
        ] = None,
        anvand_skiss_schablon: Annotated[
            bool,
            Field(
                description="Aktivt val att använda Flodens publika skiss-schablonset för "
                "emissionsfaktorer (data/luft/skiss_schablon_emission.toml)."
            ),
        ] = False,
        emissionsfaktorer_csv: Annotated[
            str | None, Field(description="Valfri egen emissionsfaktortabell som CSV-text.")
        ] = None,
        emissionsfaktorer_toml: Annotated[
            str | None, Field(description="Valfri egen emissionsfaktortabell som TOML-text.")
        ] = None,
        emissionsfaktorer_sha256: Annotated[
            str | None, Field(description="Valfri förväntad SHA-256 för egen emissionstabell.")
        ] = None,
        bakgrund: Annotated[
            dict[str, Any] | None,
            Field(
                description="Valfri explicit bakgrund {no2_arsmedel_ug_m3, pm10_arsmedel_ug_m3, "
                "pm10_p90_4_ug_m3, o3_arsmedel_ug_m3}; utelämnat läses från geografins vader_luft."
            ),
        ] = None,
        vindros: Annotated[
            dict[str, Any] | None,
            Field(description="Valfri explicit 16-sektors vindros; utelämnat läses från vader_luft."),
        ] = None,
        spara: Annotated[
            bool,
            Field(description="Spara deterministiskt resultat i projektets analys_resultat/luft_skiss/ (förval true)."),
        ] = True,
        modell: Modell = None,
        roll: Roll = None,
    ) -> dict[str, Any]:
        from webb.gyf_utci import kor_luft_skiss_analys

        pm = _kontrollera_projekt(tjanst, oppenhet, projekt)
        trafik_urval: dict[str, int] | None = None
        segment_indata = vagsegment
        if segment_indata is None:
            if pm is None:
                raise FlodenFel(
                    "Demokvarteret saknar trafiklager; ange 'vagsegment' och 'vindros' uttryckligen.",
                    "fel_indata",
                )
            try:
                segment_indata, trafik_urval = _bygg_vagsegment_fran_projekt_trafik(
                    pm, tjanst.app.geomapp
                )
            except FlodenWebbFel as exc:
                raise _webbfel_till_flodenfel(exc) from exc

        payload: dict[str, Any] = {
            "omrade_id": projekt.strip(),
            "vagsegment": segment_indata,
            "anvand_skiss_schablon": bool(anvand_skiss_schablon),
        }
        if scenario is not None:
            payload["scenario"] = scenario
        if emissionsfaktorer_csv is not None:
            payload["emissionsfaktorer_csv"] = emissionsfaktorer_csv
        if emissionsfaktorer_toml is not None:
            payload["emissionsfaktorer_toml"] = emissionsfaktorer_toml
        if emissionsfaktorer_sha256 is not None:
            payload["emissionsfaktorer_sha256"] = emissionsfaktorer_sha256
        if bakgrund is not None:
            payload["bakgrund"] = bakgrund
        if vindros is not None:
            payload["vindros"] = vindros

        try:
            svar = kor_luft_skiss_analys(
                pm,
                payload,
                geo_rot=tjanst.app.geomapp,
                spara=bool(spara),
            )
        except FlodenWebbFel as exc:
            raise _webbfel_till_flodenfel(exc) from exc

        ut: dict[str, Any] = {**svar, "sparad": bool(spara and pm is not None)}
        if trafik_urval is not None:
            ut["trafikurval"] = trafik_urval
        return ut

    @verktyg(
        "analys_buller",
        "Kör deterministisk vägtrafikbulleranalys (LAeq,24h i dB(A), metodstatus skiss, "
        "nord2000_konform=False) med metod='skiss' (3-bands snabbskiss med [L_min, L_max] och "
        "riskflaggor) eller metod='hybrid' (skiss + punktvis Nord2000 på flaggade fasader). "
        "Utan 'vagsegment' hämtas kompletta väglänkar ur projektets klippta trafiklager "
        "(lager.trafik) utan att hitta på trafikvärden.",
    )
    def analys_buller(
        projekt: Projekt = PROJEKT_ID,
        metod: Annotated[
            Literal["skiss", "hybrid"],
            Field(
                description="Beräkningsmetod: 'skiss' (snabb 3-bands 2.5D-skiss med osäkerhetsintervall, "
                "förval) eller 'hybrid' (skiss + Nord2000 på flaggade fasadpunkter)."
            ),
        ] = "skiss",
        scenario: Annotated[
            str | None,
            Field(description="Valfritt sparat scenario (slug) för före/efter-jämförelse."),
        ] = None,
        vagsegment: Annotated[
            list[dict[str, Any]] | None,
            Field(
                description="Valfria vägsegment i EPSG:3011 [{id, koordinater, adt_fordon_dygn, "
                "hastighet_km_h, andel_tung_pct}]; utelämnat hämtar kompletta länkar ur "
                "projektets trafiklager (lager.trafik)."
            ),
        ] = None,
        andringar: Annotated[
            list[dict[str, Any]] | None,
            Field(
                description="Valfria K9-ändringar (t.ex. byggnad eller bullerskärm) för "
                "före/efter-jämförelse utan sparat scenario."
            ),
        ] = None,
        mottagarhojd_m: Annotated[
            float | None,
            Field(description="Mottagarhöjd över mark i meter (standard 2,0 m)."),
        ] = None,
        raster_cell_m: Annotated[
            float | None,
            Field(description="Markrastrets cellstorlek i meter."),
        ] = None,
        riktvarden_db: Annotated[
            list[float] | None,
            Field(description="Valfria riktvärden i dB(A) för växelns riskflaggor (standard [55, 60])."),
        ] = None,
        max_kritiska_punkter: Annotated[
            int | None,
            Field(description="Max antal flaggade fasadpunkter för Nord2000 i hybridläge."),
        ] = None,
        modell: Modell = None,
        roll: Roll = None,
    ) -> dict[str, Any]:
        from webb.cad_buller_api import kor_buller_analys

        pm = _kontrollera_projekt(tjanst, oppenhet, projekt)
        trafik_urval: dict[str, int] | None = None
        segment_indata = vagsegment
        if segment_indata is None:
            if pm is None:
                raise FlodenFel(
                    "Demokvarteret saknar trafiklager (lager.trafik); ange 'vagsegment' "
                    "uttryckligen i EPSG:3011 med ÅDT, hastighet och tung andel.",
                    "fel_indata",
                )
            try:
                raw_seg, trafik_urval = _bygg_vagsegment_fran_projekt_trafik(
                    pm, tjanst.app.geomapp
                )
            except FlodenWebbFel as exc:
                raise _webbfel_till_flodenfel(exc) from exc
            segment_indata = [
                {k: v for k, v in seg.items() if k != "gatunamn"} for seg in raw_seg
            ]

        payload: dict[str, Any] = {
            "omrade_id": projekt.strip(),
            "metod": metod,
            "vagsegment": segment_indata,
        }
        if scenario is not None:
            payload["scenario"] = scenario
        if andringar is not None:
            payload["andringar"] = andringar
        if mottagarhojd_m is not None:
            payload["mottagarhojd_m"] = mottagarhojd_m
        if raster_cell_m is not None:
            payload["raster_cell_m"] = raster_cell_m
        if riktvarden_db is not None:
            payload["riktvarden_db"] = riktvarden_db
        if max_kritiska_punkter is not None:
            payload["max_kritiska_punkter"] = max_kritiska_punkter

        try:
            with tjanst.app.fragor.plats_efter_validering("bulleranalysen"):
                svar = kor_buller_analys(
                    tjanst.app.kartverktyg,
                    tjanst.app.projekt,
                    payload,
                    lager_cache=getattr(tjanst.app, "_buller_lager", None),
                )
        except FlodenWebbFel as exc:
            raise _webbfel_till_flodenfel(exc) from exc

        ut: dict[str, Any] = {**svar, "dataklass": "oppet"}
        if trafik_urval is not None:
            ut["trafikurval"] = trafik_urval
        return ut


__all__ = ["ANALYS_SKRIVVERKTYG", "registrera_analysverktyg"]
