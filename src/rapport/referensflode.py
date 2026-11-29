# ruff: noqa: E501
"""AI-fritt referensflöde: skissunderlag skyfall för demokvarterets vattenfråga (R1).

Fasta påståenden (inga modeller) för frågorna SK-01 till SK-15, med belägg ur körningen
`demo-vatten`. Används av `tools/rapport_demo.py` och testerna. Riktningen i ett tal
(ökar/minskar) skrivs inte i texten, eftersom värdet kommer ur körningen.

Två språkprofiler (`rapport.sprak`): "sbk" (förval) skriver som en utredningstext från
stadsbyggnadskontoret – sakligt, opersonligt, slutsatsen först, utan att förvaltningen tar
ställning – och "neutral" är tonen i R1. Talen är samma platshållare i båda.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from demovarld.varld import LAMELL_DJUP_M, DemoVarld

JFR: Final[str] = "skyfall_max_djup_efter_minus_fore"


def gardens_mottagare(v: DemoVarld | None = None) -> dict[str, Any]:
    """Gården i det sydvästra kvarteret (där det nya huset byggs), som mottagare."""
    v = v or DemoVarld()
    kv = next(k for k in v.kvarter() if k[0] == 1 and k[1] == 1)
    _i, _j, x0, x1, y0, y1 = kv
    d = LAMELL_DJUP_M
    ring = [
        [v.e0_m + x0 + d, v.n0_m + y0 + d],
        [v.e0_m + x1 - d, v.n0_m + y0 + d],
        [v.e0_m + x1 - d, v.n0_m + y1 - d],
        [v.e0_m + x0 + d, v.n0_m + y1 - d],
    ]
    return {
        "namn": "garden",
        "polygon": ring,
        "beskrivning": "gården i det sydvästra kvarteret, där det nya huset byggs",
    }


def _m(adress: str, opt: str = "") -> str:
    return "{{matt:" + adress + (f"|{opt}" if opt else "") + "}}"


_FORLUST_PROFIL_TEXT: Final[dict[str, str]] = {
    "p110_schablon": "förlustprofil enligt Svenskt Vatten P110 (schablon)",
    "smhi_lik": "SMHI-lik jämförelseprofil",
}


def _losare_etikett(losare: str) -> str:
    if losare == "vatten.2d":
        return "Den tvådimensionella ytvattenberäkningen"
    if losare == "vatten.dynamik":
        return "Den händelsestyrda sänkgrafberäkningen"
    return "Beräkningen"


def sk05_pastaende(
    mv_prefix: str,
    *,
    sprakprofil: str = "sbk",
    losare: str = "vatten.statisk_fyllning",
    avtappning_mm_h: float = 0.0,
    har_infiltration: bool = False,
    forlust_profil: str | None = None,
    har_infiltrationsbelagg: bool = False,
    har_avtappning_omraden: bool = False,
) -> dict[str, Any]:
    """Bygger ett sanningsenligt SK-05-påstående utifrån faktisk lösare och förlustparametrar.

    - Konservativ körning (`avtappning_mm_h == 0`, inga områdesavdrag och ingen infiltration):
      behåller den sakliga texten om fullt ledningsnät utan markinfiltration (och undviker att
      kalla `vatten.2d` eller `vatten.dynamik` för statisk fyllning).
    - Aktiv avtappning (`> 0 mm/h` eller områdesavdrag) och/eller aktiv markinfiltration:
      redovisar körningens faktiska parametrar (och uppmätta infiltrations-/ytmagasineringsvolymer
      när `vatten.2d`-beläggen finns) samt anger att ett konservativt antagande också ska redovisas
      vid detaljplanering.
    """
    sbk = sprakprofil == "sbk"
    aktiv_avtappning = float(avtappning_mm_h) > 0.0 or bool(har_avtappning_omraden)
    aktiv_infiltration = bool(har_infiltration)
    belagg: list[str] = [f"{mv_prefix}.avtappning_mm_h", f"{mv_prefix}.takvatten_andel_ledning"]

    if not aktiv_avtappning and not aktiv_infiltration:
        if sbk:
            subjekt = (
                "Den tvådimensionella ytvattenberäkningen"
                if losare == "vatten.2d"
                else "Beräkningen"
            )
            text = (
                f"{subjekt} förutsätter att ledningsnätet är fullt under skyfallet. "
                f"Avtappningen till nätet är {_m(mv_prefix + '.avtappning_mm_h')}. Regnet på taken "
                "rinner ned till marken längs fasaderna, och andelen takvatten som leds direkt till "
                f"ledningsnätet är {_m(mv_prefix + '.takvatten_andel_ledning')}. Beräkningen tar inte "
                "hänsyn till infiltration i marken."
            )
        else:
            if losare == "vatten.2d":
                slut = "Den tvådimensionella beräkningen är körd utan markinfiltration."
            elif losare == "vatten.dynamik":
                slut = "Den händelsestyrda sänkgrafberäkningen räknar ingen infiltration."
            else:
                slut = "Statisk fyllning räknar ingen infiltration."
            text = (
                "Ledningsnätet antas fullt under skyfallet: avtappningen är "
                f"{_m(mv_prefix + '.avtappning_mm_h')}. Regnet på taken leds till marken längs "
                "fasaderna; andelen som går direkt till ledningsnätet är "
                f"{_m(mv_prefix + '.takvatten_andel_ledning')}. {slut}"
            )
        return {
            "fraga_id": "SK-05",
            "status": "visat",
            "fordjupning": "nej",
            "text": text,
            "belagg": belagg,
        }

    losare_namn = _losare_etikett(losare)
    profil_txt = _FORLUST_PROFIL_TEXT.get(str(forlust_profil or "").strip().lower(), "")
    profil_del = f" ({profil_txt})" if profil_txt else ""
    inf_vol_del = ""
    if aktiv_infiltration and losare == "vatten.2d" and har_infiltrationsbelagg:
        belagg.extend([f"{mv_prefix}.infiltrerat_m3", f"{mv_prefix}.initial_forlust_m3"])
        inf_vol_del = (
            f" med infiltrerad volym {_m(mv_prefix + '.infiltrerat_m3')} och "
            f"initial ytmagasinering {_m(mv_prefix + '.initial_forlust_m3')}"
        )

    tak_del = (
        "Regnet på taken rinner ned till marken längs fasaderna, och andelen takvatten som leds "
        f"direkt till ledningsnätet är {_m(mv_prefix + '.takvatten_andel_ledning')}."
        if sbk
        else "Regnet på taken leds till marken längs fasaderna; andelen som går direkt till "
        f"ledningsnätet är {_m(mv_prefix + '.takvatten_andel_ledning')}."
    )

    if aktiv_avtappning and aktiv_infiltration:
        text = (
            f"{losare_namn} inkluderar angiven avtappning till ledningsnätet och markinfiltration "
            f"enligt körningens parametrar{profil_del}. Avtappningen till nätet är "
            f"{_m(mv_prefix + '.avtappning_mm_h')}, och markinfiltration räknas per "
            f"markslag{inf_vol_del}. {tak_del} Vid detaljplanering ska även ett konservativt "
            "antagande utan ledningsavdrag och markinfiltration alltid redovisas."
        )
    elif aktiv_infiltration:
        text = (
            f"{losare_namn} har avtappning till ledningsnätet {_m(mv_prefix + '.avtappning_mm_h')}, "
            f"men inkluderar markinfiltration och initial ytmagasinering enligt körningens "
            f"parametrar{profil_del}{inf_vol_del}. {tak_del} Vid detaljplanering ska även ett "
            "konservativt antagande utan markinfiltration alltid redovisas."
        )
    else:
        avt_beskrivning = (
            "områdesvis angiven avtappning till ledningsnätet"
            if (har_avtappning_omraden and float(avtappning_mm_h) <= 0.0)
            else "angiven avtappning till ledningsnätet"
        )
        text = (
            f"{losare_namn} inkluderar {avt_beskrivning} enligt körningens parametrar{profil_del}: "
            f"grundavtappningen till nätet är {_m(mv_prefix + '.avtappning_mm_h')}. {tak_del} "
            "Beräkningen tar inte hänsyn till infiltration i marken. Vid detaljplanering ska även "
            "ett konservativt antagande med fullt ledningsnät alltid redovisas."
        )

    return {
        "fraga_id": "SK-05",
        "status": "visat",
        "fordjupning": "ja",
        "text": text,
        "belagg": belagg,
    }


def pastaenden(
    analys: str = "skyfall",
    sprakprofil: str = "sbk",
    *,
    regnkalla: str = "Stockholmsregn 2024 (Tabell 7)",
    regntyp: str | None = "block",
    losare: str = "vatten.statisk_fyllning",
    avtappning_mm_h: float = 0.0,
    har_infiltration: bool = False,
    forlust_profil: str | None = None,
    har_infiltrationsbelagg: bool = False,
    har_avtappning_omraden: bool = False,
) -> list[Mapping[str, Any]]:
    """De fasta påståendena (argument till `RapportTjanst.lagg_till_pastaende`)."""
    if sprakprofil == "sbk":
        return _pastaenden_sbk(
            analys,
            regnkalla=regnkalla,
            regntyp=regntyp,
            losare=losare,
            avtappning_mm_h=avtappning_mm_h,
            har_infiltration=har_infiltration,
            forlust_profil=forlust_profil,
            har_infiltrationsbelagg=har_infiltrationsbelagg,
            har_avtappning_omraden=har_avtappning_omraden,
        )
    if sprakprofil != "neutral":
        raise ValueError(f"Okänd språkprofil '{sprakprofil}'.")
    mv = f"matvarde.{analys}"
    jf = f"jamforelse.{JFR}"
    regntyp_sfx = f", som {regntyp}regn" if regntyp else ""
    sk07_saknat = (
        "Flöde och varaktighet vid grannar och nedströms mottagare (statisk fyllning ger inget förlopp)."
        if losare == "vatten.statisk_fyllning"
        else "Tidsserie för flöde och varaktighet vid grannar och nedströms mottagare."
    )
    return [
        {
            "fraga_id": "SK-01",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": f"Största vattendjup i beräkningsområdet är {_m(mv + '.fore.max_djup_m')} "
            f"före och {_m(mv + '.efter.max_djup_m')} efter förslaget.",
            "belagg": [f"{mv}.fore.max_djup_m", f"{mv}.efter.max_djup_m"],
            "saknat_underlag": [
                "Markanvändning, känsliga byggnader, entréer och riskkällor finns inte i "
                "underlaget."
            ],
            "ansvarig_funktion": "Beställaren (planhandläggaren)",
        },
        {
            "fraga_id": "SK-02",
            "status": "villkorat",
            "fordjupning": "ja",
            "text": f"Sållningen är gjord med {regnkalla}: återkomsttid "
            f"{_m(mv + '.efter.aterkomsttid_ar')}, varaktighet "
            f"{_m(mv + '.efter.varaktighet_min')}, klimatfaktor "
            f"{_m(mv + '.efter.klimatfaktor', 'avrundning=0,1')} och regnmängd "
            f"{_m(mv + '.efter.regn_mm', 'avrundning=1')}{regntyp_sfx}.",
            "belagg": [
                f"{mv}.efter.aterkomsttid_ar",
                f"{mv}.efter.varaktighet_min",
                f"{mv}.efter.klimatfaktor",
                f"{mv}.efter.regn_mm",
            ],
            "forutsattning": "Att beställaren fastställer dimensionerande regn och "
            "säkerhetsnivå, med högre nivå om samhällsviktig verksamhet berörs.",
            "ansvarig_funktion": "Beställaren med stadens skyfallsfunktion",
        },
        {
            "fraga_id": "SK-03",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": f"Under regnet rinner {_m(mv + '.fore.ut_m3')} ut över beräkningsområdets "
            f"kant före förslaget och {_m(mv + '.efter.ut_m3')} efter.",
            "belagg": [f"{mv}.fore.ut_m3", f"{mv}.efter.ut_m3"],
            "saknat_underlag": [
                "Tillrinningsområde, plangräns och nedströms mottagare; randvillkoret är fritt "
                "utflöde över rutans kant."
            ],
        },
        {
            "fraga_id": "SK-04",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Floden redovisar inte höjder och öppningar per objekt i skissen.",
            "saknat_underlag": [
                "Versionerad terräng med portar, trummor, kantstenar och entrétrösklar i "
                "RH 2000, kontrollerade på plats."
            ],
        },
        sk05_pastaende(
            f"{mv}.efter",
            sprakprofil="neutral",
            losare=losare,
            avtappning_mm_h=avtappning_mm_h,
            har_infiltration=har_infiltration,
            forlust_profil=forlust_profil,
            har_infiltrationsbelagg=har_infiltrationsbelagg,
            har_avtappning_omraden=har_avtappning_omraden,
        ),
        {
            "fraga_id": "SK-06",
            "status": "visat",
            "fordjupning": "ja",
            "text": f"Med förslaget blir vattnet djupare än tröskeln på {_m(jf + '.yta_okning_m2')} "
            f"mark, och den största ökningen i en cell är {_m(jf + '.max_okning')}. Ytan där "
            f"djupet minskar mer än tröskeln är {_m(jf + '.yta_minskning_m2')}.",
            "belagg": [f"{jf}.yta_okning_m2", f"{jf}.max_okning", f"{jf}.yta_minskning_m2"],
            "mottagare": "hela_omradet",
        },
        {
            "fraga_id": "SK-07",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": f"Den stående vattenvolymen i sänkorna är {_m(mv + '.fore.lagrat_m3')} före "
            f"och {_m(mv + '.efter.lagrat_m3')} efter förslaget.",
            "belagg": [f"{mv}.fore.lagrat_m3", f"{mv}.efter.lagrat_m3"],
            "saknat_underlag": [sk07_saknat],
        },
        {
            "fraga_id": "SK-07",
            "status": "visat",
            "fordjupning": "ja",
            "mottagare": "garden",
            "text": "I gården där huset byggs är största djupet på mark "
            f"{_m('omrade.garden.' + analys + '.efter.max_djup.max')} efter förslaget, och "
            "djupet ökar mer än tröskeln på "
            f"{_m('omrade.garden.skillnad.' + JFR + '.yta_okning_m2')}.",
            "belagg": [
                f"omrade.garden.{analys}.efter.max_djup.max",
                f"omrade.garden.skillnad.{JFR}.yta_okning_m2",
            ],
        },
        {
            "fraga_id": "SK-08",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Framkomligheten är inte bedömd.",
            "saknat_underlag": [
                "Rutt till entréerna i frågan (K7), fastställd fordonsgräns och tidsserie för "
                "djup och hastighet."
            ],
        },
        {
            "fraga_id": "SK-09",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Ingen skyddsåtgärd har prövats i skissen.",
            "motivering": "Frågan gäller genomförande och drift av en skyddsåtgärd; skissen "
            "prövar bara ett nytt hus utan åtgärd.",
        },
        {
            "fraga_id": "SK-10",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": "Känslighetsfall har inte körts. Resultatets osäkerhet styrs främst av "
            "höjdmodellens årgång och upplösning (inklusive eventuella tillfälliga byggschakt), "
            "antaget ledningsavdrag, markens infiltration, val av dimensionerande regn och "
            "klimatfaktor samt öppna randvillkor. Numerisk vattenbalans redovisas i den tekniska "
            "bilagan.",
            "saknat_underlag": [
                "Känslighetsfall för höjdmodell, regn, klimatfaktor, infiltration och "
                "ledningsavdrag samt jämförelse mot oberoende underlag."
            ],
        },
        {
            "fraga_id": "SK-11",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Skissen är ingen kombinerad dagvattenutredning.",
            "motivering": "Vardagsregn och rening räknas inte i Floden; frågan prövas i "
            "dagvattenutredningen.",
        },
        {
            "fraga_id": "SK-12",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": "Kartorna visar största vattendjup i meter med teckenförklaring och "
            "tomvärde; det största djupet efter förslaget är "
            f"{_m(mv + '.efter.max_djup_m')}.",
            "belagg": [f"{mv}.efter.max_djup_m"],
            "saknat_underlag": [
                "Vattenyta i RH 2000, sektioner genom kritiska passager och tidsserie."
            ],
        },
        {
            "fraga_id": "SK-13",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Inga åtgärder utanför beräkningsområdet ingår.",
            "motivering": "Skissen prövar inga åtgärder utanför området och ingen etappvis "
            "utbyggnad.",
        },
        {
            "fraga_id": "SK-14",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Räddningsväg och insatsplats är inte bedömda.",
            "saknat_underlag": [
                "Fordonsgräns ur brandunderlaget och hydrauliskt underlag längs räddningsvägen."
            ],
        },
        {
            "fraga_id": "SK-15",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Skissen omfattar ett beräkningsområde och en utredning.",
            "motivering": "Ingen sammanvägning av flera delområden eller utredningar behövs.",
        },
    ]


def _pastaenden_sbk(
    analys: str,
    *,
    regnkalla: str = "Stockholmsregn 2024 (Tabell 7)",
    regntyp: str | None = "block",
    losare: str = "vatten.statisk_fyllning",
    avtappning_mm_h: float = 0.0,
    har_infiltration: bool = False,
    forlust_profil: str | None = None,
    har_infiltrationsbelagg: bool = False,
    har_avtappning_omraden: bool = False,
) -> list[Mapping[str, Any]]:
    """Språkprofilen "sbk": samma frågor, status, belägg och platshållare, i utredningsprosa."""
    mv = f"matvarde.{analys}"
    jf = f"jamforelse.{JFR}"
    regntyp_del = f" som {regntyp}regn" if regntyp else ""
    sk07_saknat = (
        "Flöde och varaktighet vid grannar och mottagare nedströms. Beräkningen är statisk och visar inget förlopp."
        if losare == "vatten.statisk_fyllning"
        else "Tidsserie för flöde och varaktighet vid grannar och mottagare nedströms."
    )
    return [
        {
            "fraga_id": "SK-01",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": "Det största vattendjupet i beräkningsområdet är "
            f"{_m(mv + '.fore.max_djup_m')} före och {_m(mv + '.efter.max_djup_m')} efter "
            "förslaget. Underlag saknas för att bedöma hur översvämningen påverkar markens "
            "användning.",
            "belagg": [f"{mv}.fore.max_djup_m", f"{mv}.efter.max_djup_m"],
            "saknat_underlag": [
                "Markanvändning, känsliga byggnader, entréer och riskkällor ingår inte i "
                "underlaget."
            ],
            "ansvarig_funktion": "Beställaren (planhandläggaren)",
        },
        {
            "fraga_id": "SK-02",
            "status": "villkorat",
            "fordjupning": "ja",
            "text": f"Sållningen är gjord med {regnkalla}{regntyp_del}: "
            f"återkomsttid {_m(mv + '.efter.aterkomsttid_ar')}, varaktighet "
            f"{_m(mv + '.efter.varaktighet_min')}, klimatfaktor "
            f"{_m(mv + '.efter.klimatfaktor', 'avrundning=0,1')} och regnmängd "
            f"{_m(mv + '.efter.regn_mm', 'avrundning=1')}. Vilket regn och vilken "
            "säkerhetsnivå som ska gälla behöver bestämmas i planarbetet.",
            "belagg": [
                f"{mv}.efter.aterkomsttid_ar",
                f"{mv}.efter.varaktighet_min",
                f"{mv}.efter.klimatfaktor",
                f"{mv}.efter.regn_mm",
            ],
            "forutsattning": "Beställaren bestämmer dimensionerande regn och säkerhetsnivå, "
            "med högre nivå om samhällsviktig verksamhet berörs.",
            "ansvarig_funktion": "Beställaren tillsammans med stadens skyfallsfunktion",
        },
        {
            "fraga_id": "SK-03",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": f"Under regnet rinner {_m(mv + '.fore.ut_m3')} vatten ut över "
            f"beräkningsområdets kant före förslaget och {_m(mv + '.efter.ut_m3')} efter. "
            "Underlag saknas för att bedöma vart vattnet tar vägen efter plangränsen.",
            "belagg": [f"{mv}.fore.ut_m3", f"{mv}.efter.ut_m3"],
            "saknat_underlag": [
                "Tillrinningsområde, plangräns och mottagare nedströms. Beräkningen låter "
                "vattnet rinna fritt ut över områdets kant."
            ],
        },
        {
            "fraga_id": "SK-04",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Beräkningen redovisar inte höjder och öppningar för enskilda objekt. Frågan "
            "behöver utredas vidare i planarbetet.",
            "saknat_underlag": [
                "Terrängmodell med portar, trummor, kantstenar och trösklar vid entréer i "
                "höjdsystemet RH 2000, kontrollerad på plats."
            ],
        },
        sk05_pastaende(
            f"{mv}.efter",
            sprakprofil="sbk",
            losare=losare,
            avtappning_mm_h=avtappning_mm_h,
            har_infiltration=har_infiltration,
            forlust_profil=forlust_profil,
            har_infiltrationsbelagg=har_infiltrationsbelagg,
            har_avtappning_omraden=har_avtappning_omraden,
        ),
        {
            "fraga_id": "SK-06",
            "status": "visat",
            "fordjupning": "ja",
            "text": "Med förslaget blir vattnet djupare än tröskelvärdet på "
            f"{_m(jf + '.yta_okning_m2')} mark. Den största ökningen i en enskild beräkningsruta "
            f"är {_m(jf + '.max_okning')}. Vattendjupet minskar mer än tröskelvärdet på "
            f"{_m(jf + '.yta_minskning_m2')} mark. Frågan behöver utredas vidare i "
            "planarbetet.",
            "belagg": [f"{jf}.yta_okning_m2", f"{jf}.max_okning", f"{jf}.yta_minskning_m2"],
            "mottagare": "hela_omradet",
        },
        {
            "fraga_id": "SK-07",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": "Den stående vattenvolymen i lågpunkterna är "
            f"{_m(mv + '.fore.lagrat_m3')} före och {_m(mv + '.efter.lagrat_m3')} efter "
            "förslaget. Underlag saknas för att bedöma om skaderisken ökar för grannar eller "
            "nedströms.",
            "belagg": [f"{mv}.fore.lagrat_m3", f"{mv}.efter.lagrat_m3"],
            "saknat_underlag": [sk07_saknat],
        },
        {
            "fraga_id": "SK-07",
            "status": "visat",
            "fordjupning": "ja",
            "mottagare": "garden",
            "text": "På gården där huset byggs är det största vattendjupet på marken "
            f"{_m('omrade.garden.' + analys + '.efter.max_djup.max')} efter förslaget. "
            "Vattendjupet ökar mer än tröskelvärdet på "
            f"{_m('omrade.garden.skillnad.' + JFR + '.yta_okning_m2')} av gårdens mark.",
            "belagg": [
                f"omrade.garden.{analys}.efter.max_djup.max",
                f"omrade.garden.skillnad.{JFR}.yta_okning_m2",
            ],
        },
        {
            "fraga_id": "SK-08",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Framkomligheten är inte bedömd. Underlag saknas för att bedöma när "
            "tillträdet begränsas.",
            "saknat_underlag": [
                "Väg till entréerna, fastställd gräns för hur djupt vatten fordon klarar och "
                "tidsserie för vattendjup och hastighet."
            ],
        },
        {
            "fraga_id": "SK-09",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Skissen prövar ingen skyddsåtgärd.",
            "motivering": "Frågan gäller genomförande och drift av en skyddsåtgärd. Skissen "
            "prövar bara ett nytt hus utan åtgärd.",
        },
        {
            "fraga_id": "SK-10",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": "Känslighetsberäkningar har inte gjorts. Osäkerheten i underlaget styrs "
            "främst av höjdmodellens årgång och upplösning (inklusive eventuella tillfälliga "
            "byggschakt och mindre hinder), schablonmässigt ledningsavdrag, antagen infiltration "
            "i marken samt val av dimensionerande regn och klimatfaktor. Numerisk vattenbalans "
            "redovisas i den tekniska bilagan.",
            "saknat_underlag": [
                "Känslighetsberäkningar för höjdmodell, regn, klimatfaktor, infiltration och "
                "ledningsavdrag, samt jämförelse med ett oberoende underlag."
            ],
        },
        {
            "fraga_id": "SK-11",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Underlaget är ingen dagvattenutredning.",
            "motivering": "Floden räknar inte vardagsregn och rening. Frågan prövas i "
            "dagvattenutredningen.",
        },
        {
            "fraga_id": "SK-12",
            "status": "underlag_saknas",
            "fordjupning": "ja",
            "text": "Kartorna visar det största vattendjupet i meter, med teckenförklaring och "
            "förklaring av ytor utan värde. Det största djupet efter förslaget är "
            f"{_m(mv + '.efter.max_djup_m')}.",
            "belagg": [f"{mv}.efter.max_djup_m"],
            "saknat_underlag": [
                "Vattenytans höjd i höjdsystemet RH 2000, sektioner genom kritiska passager och "
                "tidsserie."
            ],
        },
        {
            "fraga_id": "SK-13",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Inga åtgärder utanför beräkningsområdet ingår.",
            "motivering": "Skissen prövar inga åtgärder utanför området och ingen utbyggnad i "
            "etapper.",
        },
        {
            "fraga_id": "SK-14",
            "status": "underlag_saknas",
            "fordjupning": "kan_inte_avgoras",
            "text": "Räddningsväg och insatsplats är inte bedömda.",
            "saknat_underlag": [
                "Gräns för fordonens framkomlighet ur brandunderlaget och beräkning av "
                "vattendjup och hastighet längs räddningsvägen."
            ],
        },
        {
            "fraga_id": "SK-15",
            "status": "ej_tillampligt",
            "fordjupning": "nej",
            "text": "Underlaget omfattar ett beräkningsområde och en utredning.",
            "motivering": "Ingen sammanvägning av flera delområden eller utredningar behövs.",
        },
    ]


__all__ = ["JFR", "gardens_mottagare", "pastaenden", "sk05_pastaende"]
