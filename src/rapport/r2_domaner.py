# ruff: noqa: E501
"""Rapporter R3-underlag: deterministiska tabeller för luft och buller (och skyfallets fältlista).

Tabellbyggarna gör Flodens beräkningsresultat (`sankgraf.bifurkation`, `luft.kanslighet`,
`buller.optimering`) till tabeller i svensk utredningsform: `bygg_faltmatningstabell`,
`bygg_mkn_intervallrad`, `bygg_bullerskarm_tabell` och `skapa_r2_fleromans_sammanfattning`.
Talen skrivs med `rapport.pastaende.formatera_tal` (decimalkomma, smalt hårt mellanslag mellan
tusental), alltså samma svenska sifferform som rapportkedjan.

**Status: underlag för R3 (luft och buller), delvis kopplat till belägg.** Modulen är testad
(`tests/rapport/test_r2_domaner.py`) men inte inkopplad i något användarflöde (CLI, webb, MCP
eller rapportkedja). `bygg_mkn_tabell_fran_belagg` är den enda byggaren som får användas för ett
rapporttal: den tar `Belagg` ur `FlodenBelaggKalla` (lösaren `luft.mkn`, K21) och formaterar med
beläggets egen enhet och upplösning. De övriga byggarna tar beräkningsobjekt direkt och är inte
rapportväg. Bullerskärmstabellen har ingen beläggsväg: Nord2000 är inte konformt (`buller_spar`).

**Tal får nå en rapport bara via belägg.** Rapporttal kommer ur `FlodenTjanst` och
`rapport.belaggskalla` (mått med enhet, avrundning och belägg per körning). Luft och buller har
inga körningar med belägg än, och därför får inget i den här modulen nå en rapport direkt:
tabellerna är underlag tills de domänerna har körningar med belägg och mått i
`belaggskalla.MATTKATALOG`. Då ska talen i rapporten hämtas därifrån, inte härifrån.
Modulen har ingen egen måttkatalog och ingen egen talformatering (båda var dubbletter av
`belaggskalla.MATTKATALOG` och `pastaende.formatera_tal` och är borttagna).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from buller.optimering import BullerSkarmVal
from luft.kanslighet import MknIntervallResultat
from rapport.pastaende import Belagg, PastaendeFel, formatera_tal
from sankgraf.bifurkation import BifurkationsPunkt


def _tal(varde: float, decimaler: int) -> str:
    """Talet med `decimaler` decimaler i rapportkedjans sifferform. Oändligt eller NaN blir "–"
    (en säkerhetsmarginal utan osäkerhet är oändlig och ska inte skrivas som ett tal)."""
    if not math.isfinite(varde):
        return "–"
    return formatera_tal(varde, None, 10.0**-decimaler, visa_enhet=False)


def bygg_faltmatningstabell(
    punkter: Sequence[BifurkationsPunkt],
    *,
    max_rader: int = 15,
) -> dict[str, Any]:
    """Bygger en deterministisk bilagetabell för fältinmätning av instabila överfallspunkter."""
    instabila = [p for p in punkter if p.instabil][: max(0, int(max_rader))]
    rader: list[dict[str, Any]] = []
    md_linjer = [
        (
            "| Nod | Överfall (E, N) | Överfallshöjd (m) | Marginal Δz (m) | "
            "Säkerhetsmarginal | Påverkad volym (m³) |"
        ),
        "| ---: | --- | ---: | ---: | ---: | ---: |",
    ]
    for p in instabila:
        sak_str = _tal(p.sakerhetsmarginal, 2)
        koord_str = f"{round(p.overfall_x)}, {round(p.overfall_y)}"
        rader.append(
            {
                "nod_id": p.nod_id,
                "overfall_e_m": round(p.overfall_x, 1),
                "overfall_n_m": round(p.overfall_y, 1),
                "overfall_hojd_m": round(p.overfall_hojd_m, 2),
                "marginal_m": round(p.marginal_m, 3),
                "sakerhetsmarginal": round(p.sakerhetsmarginal, 2)
                if math.isfinite(p.sakerhetsmarginal)
                else None,
                "paverkad_volym_m3": round(p.paverkad_volym_m3, 1),
            }
        )
        md_linjer.append(
            f"| {p.nod_id} | {koord_str} | {_tal(p.overfall_hojd_m, 2)} | "
            f"{_tal(p.marginal_m, 2)} | {sak_str} | "
            f"{_tal(p.paverkad_volym_m3, 0)} |"
        )
    if not instabila:
        md_linjer = [
            "Inga topologiskt instabila överfallspunkter identifierades inom angiven osäkerhet."
        ]
    return {
        "rubrik": "Överfallspunkter att mäta in i fält (bifurkationsanalys)",
        "antal_instabila": len(instabila),
        "rader": rader,
        "markdown": "\n".join(md_linjer),
    }


def bygg_mkn_intervallrad(
    platsnamn: str,
    iv: MknIntervallResultat,
) -> dict[str, Any]:
    """Sammanfattar ett monotont MKN-intervall i klarspråk för skissunderlag (R2)."""
    if iv.klarar_mkn_garanterat:
        status_text = "Klarar MKN-gränsen (≤ 35 dygn/år) i hela osäkerhetsintervallet."
    elif iv.bryter_mkn_garanterat:
        status_text = "Överskrider MKN-gränsen (> 35 dygn/år) i hela osäkerhetsintervallet."
    else:
        status_text = (
            "Ligger över MKN-gränsen (35 dygn/år) i delar av osäkerhetsintervallet – "
            "fördjupad utredning krävs."
        )
    return {
        "plats": platsnamn,
        "dygn_over_50_intervall": [iv.min_dygn_over_grans, iv.max_dygn_over_grans],
        "arsmedel_ug_m3_intervall": [
            round(iv.min_arsmedel_ug_m3, 1),
            round(iv.max_arsmedel_ug_m3, 1),
        ],
        "osaker_mkn_grans": iv.osaker_mkn_grans,
        "status_text": status_text,
    }


MKN_BELAGGSMATT: tuple[str, ...] = (
    "lagst_antal_dygn",
    "hogst_antal_dygn",
    "arsmedel_lagst_ug_m3",
    "arsmedel_hogst_ug_m3",
    "max_dygn_ar_antal_dygn",
)
"""Måtten (`matvarde.<analys>.<scenario>.<mått>`, lösaren `luft.mkn`) som tabellen kräver per rad."""


def _belagg_tal(b: Belagg) -> str:
    """Beläggets värde i rapportkedjans sifferform (egen upplösning; enheten står i kolumnrubriken)."""
    return formatera_tal(b.varde, b.enhet, b.upplosning, visa_enhet=False)


def bygg_mkn_tabell_fran_belagg(
    rader: Sequence[tuple[str, Mapping[str, Belagg]]],
) -> dict[str, Any]:
    """MKN-intervall per beräkningsfall (PM10), där **varje tal är ett belägg** (`Belagg`).

    `rader` är (beräkningsfall, {mått: belägg}) med måtten i `MKN_BELAGGSMATT`. Beläggen ska komma
    ur lösaren `luft.mkn`; annars `PastaendeFel`. Intervallet är en känslighet för källans och
    depositionens faktorer, inte en statistisk konfidens. Tabellen säger bara hur intervallet
    förhåller sig till det högsta antalet dygn per år (nivå 1 är sållning, ingen bedömning mot
    krav): "helt under", "helt över" eller "korsar" det talet.
    """
    md = [
        "| Beräkningsfall | Dygn över gränsen per år (lägst–högst) | PM10-årsmedel, µg/m³ (lägst–högst) "
        "| Intervallet mot högsta antal dygn | Belägg |",
        "| --- | ---: | ---: | --- | --- |",
    ]
    ut: list[dict[str, Any]] = []
    for fall, matt in rader:
        saknas = [m for m in MKN_BELAGGSMATT if m not in matt]
        if saknas:
            raise PastaendeFel(f"Beräkningsfallet '{fall}' saknar belägg för {', '.join(saknas)}.")
        for m in MKN_BELAGGSMATT:
            if matt[m].losare != "luft.mkn":
                raise PastaendeFel(
                    f"Belägget för {m} i '{fall}' kommer ur {matt[m].losare}, inte luft.mkn."
                )
        lag, hog, gr = matt["lagst_antal_dygn"], matt["hogst_antal_dygn"], matt["max_dygn_ar_antal_dygn"]
        if hog.varde < gr.varde:
            relation = "helt under"
        elif lag.varde > gr.varde:
            relation = "helt över"
        else:
            relation = "korsar"
        dygn = f"{_belagg_tal(lag)}–{_belagg_tal(hog)}"
        ars = (
            f"{_belagg_tal(matt['arsmedel_lagst_ug_m3'])}–"
            f"{_belagg_tal(matt['arsmedel_hogst_ug_m3'])}"
        )
        adresser = [matt[m].adress for m in MKN_BELAGGSMATT]
        ut.append(
            {
                "fall": fall,
                "dygn_over": dygn,
                "arsmedel": ars,
                "relation_till_hogsta_antal_dygn": relation,
                "belagg": adresser,
            }
        )
        md.append(
            f"| {fall} | {dygn} | {ars} | {relation} högsta antalet ({_belagg_tal(gr)}) "
            f"| {', '.join(adresser)} |"
        )
    return {
        "rubrik": "MKN-intervall för PM10 per beräkningsfall (känslighet, inte konfidens)",
        "rader": ut,
        "markdown": "\n".join(md),
    }


def buller_brasklapp() -> str:
    """Obligatorisk skiss-brasklapp för buller (`NORD2000_KONFORM = False`, 33/80 i testsvit N)."""
    return (
        "Buller (buller.nord2000) har metodstatus skiss och NORD2000_KONFORM = False "
        "(testsvit grupp N är inte godkänd: 33/80 godkända; Rust-kärnan antar homogen atmosfär "
        "utan VTT-R-02530-06). Resultaten är orienterande och får inte användas som formellt "
        "utredningsunderlag utan brasklapp."
    )


def buller_spar() -> str | None:
    """Skälet till att bullerunderlag är spärrat, eller `None` när skissrapporter tillåts."""
    from buller.losare_k21 import RAPPORT_SPARRAD
    from buller.nord2000.karna import Nord2000Karna

    if not RAPPORT_SPARRAD or Nord2000Karna.nord2000_konform is True:
        return None
    return (
        "Nord2000-kärnan är inte konform (`nord2000_konform = False`, testsvit N ej godkänd; "
        "se STATUS.md och docs/buller/logg), och rapportexport är spärrad."
    )


def bygg_bullerskarm_tabell(
    val: Sequence[BullerSkarmVal],
    *,
    riktvarde_db: float = 55.0,
) -> dict[str, Any]:
    """Bygger en deterministisk prioriteringstabell för bullerskärmar ur CELF-optimering."""
    rader: list[dict[str, Any]] = []
    md_linjer = [
        (
            "| Prioritet | Skärmsegment | Marginalvinst | Kumulativ vinst | "
            f"Nya godkända (≤ {riktvarde_db:.0f} dBA) |"
        ),
        "| ---: | --- | ---: | ---: | ---: |",
    ]
    for prio, post in enumerate(val, start=1):
        rader.append(
            {
                "prioritet": prio,
                "skarm_id": post.skarm_id,
                "marginal_vinst": round(post.marginal_vinst, 2),
                "kumulativ_vinst": round(post.kumulativ_vinst, 2),
                "vinst_ensam": round(post.vinst_ensam, 2),
                "nya_godkanda": post.nya_godkanda,
            }
        )
        md_linjer.append(
            f"| {prio} | {post.skarm_id} | {_tal(post.marginal_vinst, 1)} | "
            f"{_tal(post.kumulativ_vinst, 1)} | {post.nya_godkanda} |"
        )
    return {
        "rubrik": f"Prioriterade bullerskärmar (riktvärde {riktvarde_db:.0f} dBA)",
        "antal_skarmar": len(rader),
        "rader": rader,
        "markdown": "\n".join(md_linjer),
    }


def _fin(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _rensa_skrivbord_r2(skrivbord: Mapping[str, Any]) -> dict[str, Any]:
    """Extraherar enbart OSL-säkra aggregerade räknevärden ur `ekologi_skrivbord` (0 koordinater)."""
    from data_inlasning.artdatabanken import OSL_VARNING

    skydd_ra = skrivbord.get("skyddade_omraden")
    skydd: Mapping[str, Any] = skydd_ra if isinstance(skydd_ra, Mapping) else {}
    skog_ra = skrivbord.get("skogliga_varden")
    skog: Mapping[str, Any] = skog_ra if isinstance(skog_ra, Mapping) else {}
    art_ra = skrivbord.get("artfynd_publika")
    art: Mapping[str, Any] = art_ra if isinstance(art_ra, Mapping) else {}
    return {
        "skyddade_omraden": {
            "antal": int(skydd.get("antal") or 0),
            "antal_overlappar_karna": int(skydd.get("antal_overlappar_karna") or 0),
        },
        "skogliga_varden": {
            "antal": int(skog.get("antal") or 0),
            "antal_overlappar_karna": int(skog.get("antal_overlappar_karna") or 0),
        },
        "artfynd_publika": (
            {
                "antal_publika_fynd": int(art.get("antal_publika_fynd") or 0),
                "antal_unika_arter": int(art.get("antal_unika_arter") or 0),
                "antal_rodlistade_arter": int(art.get("antal_rodlistade_arter") or 0),
                "antal_fridlysta_arter": int(art.get("antal_fridlysta_arter") or 0),
                "antal_skyddsklassade_filtrerade": int(
                    art.get("antal_skyddsklassade_filtrerade") or 0
                ),
                "osl_begransning": True,
                "osl_varning": str(art.get("osl_varning") or OSL_VARNING),
            }
            if art
            else None
        ),
        "osl_varning": str(skrivbord.get("osl_varning") or OSL_VARNING),
    }


def skapa_r2_fleromans_sammanfattning(
    projektnamn: str,
    *,
    bifurkationer: Sequence[BifurkationsPunkt] | None = None,
    andel_2d_yta: float | None = None,
    svf_intervall: tuple[float, float] | None = None,
    mkn_intervall: Sequence[tuple[str, MknIntervallResultat]] | None = None,
    bullerskarmar: Sequence[BullerSkarmVal] | None = None,
    buller_riktvarde_db: float = 55.0,
    inkludera_buller: bool = False,
    ekologi_konnektivitet: Mapping[str, Any] | None = None,
    ekologi_skrivbord: Mapping[str, Any] | None = None,
    gyf_resultat: Mapping[str, Any] | None = None,
    utci_resultat: Mapping[str, Any] | None = None,
    luft_mkn_belagg: Sequence[tuple[str, Mapping[str, Belagg]]] | None = None,
    luft_skiss_resultat: Mapping[str, Any] | None = None,
    luft_halt_underlag: Sequence[Mapping[str, Any]] | None = None,
    luft_vindkomfort_underlag: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Bygger en samlad deterministisk R2-sammanfattning över körbara domäner.

    Endast domäner med faktiskt uppmätta/beräknade indata tas med; inga tal gissas eller
    interpoleras fram. Buller är hårt spärrat så länge `NORD2000_KONFORM` är `False` eller
    `RAPPORT_SPARRAD` är `True` (`buller_spar()`).
    """
    from buller.losare_k21 import NORD2000_KONFORM, RAPPORT_SPARRAD

    sparr = buller_spar()
    buller_ar_sparrat = sparr is not None or bool(RAPPORT_SPARRAD)
    if (bullerskarmar is not None or inkludera_buller) and buller_ar_sparrat:
        raise ValueError(
            sparr
            or "Buller är spärrat för rapport (NORD2000_KONFORM=False / RAPPORT_SPARRAD=True)."
        )

    domaner: dict[str, Any] = {}
    sparrade_domaner: dict[str, Any] = {}
    if buller_ar_sparrat:
        sparrade_domaner["buller"] = {
            "sparrad": True,
            "skal": sparr or "Buller är spärrat för rapport (Nord2000 ej konform).",
        }
    md: list[str] = [f"# Samlad R2-sammanfattning – {projektnamn}"]

    if bifurkationer is not None or andel_2d_yta is not None:
        skyfall_del: dict[str, Any] = {}
        md.append("\n## Skyfall")
        if andel_2d_yta is not None:
            procent = round(float(andel_2d_yta) * 100.0, 1)
            skyfall_del["andel_2d_yta_procent"] = procent
            md.append(
                f"- Andel aktiv markyta som kräver 2D-hydraulik: "
                f"**{_tal(procent, 1)} %**"
            )
        if bifurkationer is not None:
            falt = bygg_faltmatningstabell(bifurkationer)
            skyfall_del["faltmatning"] = falt
            md.append(
                f"- Instabila överfallspunkter att mäta in i fält: "
                f"**{falt['antal_instabila']} st**"
            )
            md.append("")
            md.append(falt["markdown"])
        domaner["skyfall"] = skyfall_del

    if svf_intervall is not None:
        svf_min, svf_max = float(svf_intervall[0]), float(svf_intervall[1])
        domaner["dagsljus"] = {
            "svf_intervall": [round(svf_min, 3), round(svf_max, 3)],
        }
        md.append("\n## Dagsljus och sol")
        md.append(
            f"- Monotont SVF-intervall (byggnadshöjdsosäkerhet): "
            f"**{_tal(svf_min, 2)}–{_tal(svf_max, 2)}**"
        )

    if ekologi_konnektivitet is not None or ekologi_skrivbord is not None:
        eko_del: dict[str, Any] = {}
        md.append("\n## Ekologi")
        if ekologi_konnektivitet is not None:
            eca_m2 = _fin(ekologi_konnektivitet.get("eca_m2"))
            pc = _fin(ekologi_konnektivitet.get("pc"))
            flackar_ra = ekologi_konnektivitet.get("antal_flackar")
            flackar = int(flackar_ra) if isinstance(flackar_ra, int) and not isinstance(flackar_ra, bool) else None
            delta_eca = _fin(ekologi_konnektivitet.get("delta_eca_m2"))
            konn_ut = {
                "eca_m2": eca_m2,
                "pc": pc,
                "antal_flackar": flackar,
                "delta_eca_m2": delta_eca,
            }
            eko_del["konnektivitet"] = konn_ut
            if eca_m2 is not None:
                md.append(f"- Ekvivalent sammanhängande habitatarea (ECA): **{_tal(eca_m2, 0)} m²**")
            if pc is not None:
                md.append(f"- Konnektivitetsindex (PC): **{_tal(pc, 5)}**")
            if flackar is not None:
                md.append(f"- Antal habitatfläckar: **{flackar} st**")
            if delta_eca is not None:
                md.append(f"- Förändring i ECA: **{_tal(delta_eca, 0)} m²**")
        if ekologi_skrivbord is not None:
            skriv = _rensa_skrivbord_r2(ekologi_skrivbord)
            eko_del["ekoskrivbord"] = skriv
            md.append(
                f"- Skyddade områden inom buffert: **{skriv['skyddade_omraden']['antal']} st** "
                f"({skriv['skyddade_omraden']['antal_overlappar_karna']} överlappar kärnan)"
            )
            md.append(
                f"- Skogliga naturvärden inom buffert: **{skriv['skogliga_varden']['antal']} st**"
            )
            art = skriv["artfynd_publika"]
            if art is not None:
                md.append(
                    f"- Publika artfynd (SLU Artdatabanken): **{art['antal_publika_fynd']} fynd**, "
                    f"**{art['antal_unika_arter']} unika arter** "
                    f"({art['antal_skyddsklassade_filtrerade']} skyddsklassade filtrerade)"
                )
            md.append(f"- OSL-begränsning: {skriv['osl_varning']}")
        domaner["ekologi"] = eko_del

    if gyf_resultat is not None:
        gyf_v = _fin(gyf_resultat.get("gyf"))
        rikt_v = _fin(gyf_resultat.get("riktmarke"))
        eko_yta = _fin(gyf_resultat.get("eko_effektiv_area_m2"))
        uppfyller = (
            bool(gyf_resultat["uppfyller_mal"])
            if "uppfyller_mal" in gyf_resultat and gyf_resultat["uppfyller_mal"] is not None
            else (gyf_v >= rikt_v if (gyf_v is not None and rikt_v is not None) else None)
        )
        metodst = str(gyf_resultat.get("metodstatus") or "skiss")
        domaner["gyf"] = {
            "gyf": gyf_v,
            "riktmarke": rikt_v,
            "uppfyller_mal": uppfyller,
            "eko_effektiv_area_m2": eko_yta,
            "metodstatus": metodst,
        }
        md.append(f"\n## Grönytefaktor (GYF, metodstatus: {metodst})")
        if gyf_v is not None:
            md.append(f"- GYF: **{_tal(gyf_v, 2)}**" + (f" (riktmärke **{_tal(rikt_v, 2)}**)" if rikt_v is not None else ""))
        if eko_yta is not None:
            md.append(f"- Ekoeffektiv yta: **{_tal(eko_yta, 0)} m²**")

    if utci_resultat is not None:
        st_block = (
            utci_resultat["statistik"]
            if isinstance(utci_resultat.get("statistik"), Mapping)
            else utci_resultat
        )
        utci_medel = _fin(st_block.get("utci_medel_c"))
        utci_p90 = _fin(st_block.get("utci_p90_c"))
        utci_max = _fin(st_block.get("utci_max_c"))
        tmrt_medel = _fin(st_block.get("t_mrt_medel_c"))
        stark_andel = _fin(st_block.get("andel_stark_varmestress"))
        metodst_u = str(utci_resultat.get("metodstatus") or "skiss")
        domaner["utci"] = {
            "utci_medel_c": utci_medel,
            "utci_p90_c": utci_p90,
            "utci_max_c": utci_max,
            "t_mrt_medel_c": tmrt_medel,
            "andel_stark_varmestress": stark_andel,
            "metodstatus": metodst_u,
        }
        md.append(f"\n## Termiskt mikroklimat (UTCI, metodstatus: {metodst_u})")
        if utci_medel is not None:
            md.append(f"- UTCI medel: **{_tal(utci_medel, 1)} °C**")
        if utci_p90 is not None:
            md.append(f"- UTCI p90: **{_tal(utci_p90, 1)} °C**")
        if utci_max is not None:
            md.append(f"- UTCI max: **{_tal(utci_max, 1)} °C**")
        if tmrt_medel is not None:
            md.append(f"- Medelstrålningstemperatur T_mrt: **{_tal(tmrt_medel, 1)} °C**")

    if mkn_intervall or luft_mkn_belagg or luft_skiss_resultat or luft_halt_underlag or luft_vindkomfort_underlag:
        luft_del: dict[str, Any] = {}
        md.append("\n## Luftkvalitet och vind")
        if mkn_intervall:
            mkn_rader = [bygg_mkn_intervallrad(plats, iv) for plats, iv in mkn_intervall]
            luft_del["mkn_platser"] = mkn_rader
            for rad in mkn_rader:
                d_min, d_max = rad["dygn_over_50_intervall"]
                md.append(
                    f"- **{rad['plats']}**: {d_min}–{d_max} dygn/år > 50 µg/m³ – {rad['status_text']}"
                )
        if luft_mkn_belagg:
            mkn_tab = bygg_mkn_tabell_fran_belagg(luft_mkn_belagg)
            luft_del["mkn_belagg"] = mkn_tab
            md.append("")
            md.append(mkn_tab["markdown"])
        if luft_skiss_resultat is not None:
            tot_ra = luft_skiss_resultat.get("totalt")
            tot: Mapping[str, Any] = tot_ra if isinstance(tot_ra, Mapping) else {}
            emk_ra = luft_skiss_resultat.get("emissionskalla")
            emk: Mapping[str, Any] = emk_ra if isinstance(emk_ra, Mapping) else {}
            no2_ar = _fin(tot.get("no2_arsmedel_ug_m3"))
            pm10_ar = _fin(tot.get("pm10_arsmedel_ug_m3"))
            pm10_d = _fin(tot.get("pm10_dygn_90_4_ug_m3"))
            metodst_l = str(luft_skiss_resultat.get("metodstatus") or "skiss")
            luft_del["luft_skiss"] = {
                "totalt": {
                    "no2_arsmedel_ug_m3": no2_ar,
                    "pm10_arsmedel_ug_m3": pm10_ar,
                    "pm10_dygn_90_4_ug_m3": pm10_d,
                },
                "no2_kemi_metod": luft_skiss_resultat.get("no2_kemi_metod"),
                "emissionskalla_sha256": emk.get("sha256"),
                "metodstatus": metodst_l,
            }
            md.append(f"- Luft-skiss (metodstatus: {metodst_l}):")
            if no2_ar is not None:
                md.append(f"  - Total NO₂ årsmedel: **{_tal(no2_ar, 1)} µg/m³**")
            if pm10_ar is not None:
                md.append(f"  - Total PM10 årsmedel: **{_tal(pm10_ar, 1)} µg/m³**")
            if pm10_d is not None:
                md.append(f"  - Total PM10 dygn (90,4-percentil): **{_tal(pm10_d, 1)} µg/m³**")
        if luft_halt_underlag:
            halt_poster: list[dict[str, Any]] = [
                {
                    "analys": h.get("analys"),
                    "scenario": h.get("scenario"),
                    "amne": h.get("amne"),
                    "max_arsmedel_ug_m3": _fin(h.get("max_arsmedel_ug_m3")),
                    "fil_sha256": h.get("fil_sha256"),
                    "metodstatus": str(h.get("metodstatus") or "skiss"),
                }
                for h in luft_halt_underlag
            ]
            luft_del["halt"] = halt_poster
            for h in halt_poster:
                max_ars = h["max_arsmedel_ug_m3"]
                if isinstance(max_ars, float):
                    md.append(
                        f"- 3D-spridning (`luft.halt`, {h['analys']}/{h['scenario']}, {h['amne']}): "
                        f"max årsmedel **{_tal(max_ars, 2)} µg/m³**"
                    )
        if luft_vindkomfort_underlag:
            vk_poster: list[dict[str, Any]] = [
                {
                    "analys": v.get("analys"),
                    "scenario": v.get("scenario"),
                    "kriterium": v.get("kriterium"),
                    "komfortklass_max": _fin(v.get("komfortklass_max")),
                    "forstarkning_max": _fin(v.get("forstarkning_max")),
                    "fil_sha256": v.get("fil_sha256"),
                    "metodstatus": str(v.get("metodstatus") or "skiss"),
                }
                for v in luft_vindkomfort_underlag
            ]
            luft_del["vindkomfort"] = vk_poster
            for v in vk_poster:
                forst_max = v["forstarkning_max"]
                if isinstance(forst_max, float):
                    md.append(
                        f"- Vindkomfort (`luft.vindkomfort`, {v['analys']}/{v['scenario']}): "
                        f"max vindförstärkning **{_tal(forst_max, 2)}**"
                    )
        domaner["luft"] = luft_del

    if bullerskarmar is not None or inkludera_buller:
        brasklapp = buller_brasklapp()
        buller_del: dict[str, Any] = {
            "metodstatus": "skiss",
            "nord2000_konform": bool(NORD2000_KONFORM),
            "rapport_sparrad": bool(RAPPORT_SPARRAD),
            "brasklapp": brasklapp,
        }
        md.append("\n## Buller (skiss – NORD2000_KONFORM = False)")
        md.append(f"> **Brasklapp (skiss):** {brasklapp}")
        if bullerskarmar is not None:
            tabell = bygg_bullerskarm_tabell(bullerskarmar, riktvarde_db=buller_riktvarde_db)
            buller_del.update(tabell)
            md.append(f"\n### {tabell['rubrik']}")
            md.append(tabell["markdown"])
        domaner["buller"] = buller_del

    return {
        "format": "floden-r2-sammanfattning/v1",
        "projektnamn": projektnamn,
        "domaner": domaner,
        "sparrade_domaner": sparrade_domaner,
        "markdown": "\n".join(md) + "\n",
    }
