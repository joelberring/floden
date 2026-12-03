# ruff: noqa: E501
"""Vilken körning en rapport bygger på (U2, K48): användarens förslag först, demokörningen sist.

Samma val för webben (`POST /api/projekt/<id>/rapporter`) och MCP (`rapport_skapa` utan `korningar`). En körning
är ett *underlag* av ett av tre slag (se `FlodenApiApp.korningsunderlag`):

- `forslag`: körd för ett ritat förslag (scenario) i projektet;
- `lage_idag`: projektets egen körning av befintligt läge (U5a, bara `fore`/`bas`); kan ligga till grund för en
  nulägesrapport (läget idag) i steg 3 (Rapport) utan ritförslag;
- `egen`: annan klar körning som hör till projektet (till exempel startad via MCP);
- `demo`: demokörningen som följer med projektet, utan eget förslag.

Förvalet är användarens senaste körning för förslaget (`forslag`), annars den senaste egna körningen (`egen` med
jämförelse före `lage_idag` utan jämförelse), och demokörningen bara om inget annat finns. Då står det i rapporten
(Underlag i handlingsrutan). En körning som saknas, hör till ett annat projekt eller inte har ämnets analys ger
`UnderlagFel` (404), inte en tyst reserv.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from rapport.skissrapport import RapportTjanst

RANG: Final[dict[str, int]] = {"forslag": 0, "egen": 1, "lage_idag": 1, "demo": 2, "okand": 3}
"""Förvalsordning: lägre rang väljs först."""


class UnderlagFel(Exception):
    """Ingen körning att bygga rapporten på. `status` är HTTP-status för webben (404 saknas, 409 inget att välja)."""

    def __init__(self, text: str, status: int = 404) -> None:
        super().__init__(text)
        self.status = status


def underlagstext(underlag: dict[str, Any] | None, sbk: bool = True) -> str:
    """Raden om underlaget i handlingsrutan, eller tom text när slaget inte är känt."""
    if not underlag:
        return ""
    slag = underlag.get("slag")
    sc = underlag.get("scenario")
    if slag == "forslag":
        namn = str(sc.get("namn")) if isinstance(sc, dict) and sc.get("namn") else None
        return f"gäller förslaget ”{namn}”" if namn else "gäller ett ritat förslag"
    if slag == "demo":
        return "demokörningen som följer med projektet; inget eget förslag är beräknat"
    if slag == "lage_idag":
        return "läget idag: projektets befintliga läge, utan ritat förslag (ingen jämförelse före och efter)"
    if slag == "egen":
        return "gäller en egen körning i projektet (inget sparat förslag är kopplat till den)" if not sbk else "egen körning i projektet"
    return ""


def korningar_for(rt: RapportTjanst, projekt: str, amne: str) -> list[dict[str, Any]]:
    """Klara körningar i projektet som rapporten om `amne` kan bygga på (ämnets analys med jämförelse, eller
    projektets körning av läget idag när nulägesrapport stöds; för luft gäller lösaren `luft.mkn` utan
    jämförelser), i förvalsordning: användarens förslag, egna körningar (med jämförelse före läget idag),
    demokörningen; nyast först inom varje grupp."""
    app = rt.tjanst.app
    ut: list[dict[str, Any]] = []
    for k in app.fragor.lista_korningar()["korningar"]:
        kid = str(k["korning_id"])
        if k.get("status") != "klar" or app.projekt_for_korning(kid) != projekt:
            continue
        try:
            post = rt._korningspost(kid, amne)  # noqa: SLF001 - samma kontroll som rapport_skapa
        except Exception:  # noqa: BLE001 - körningen duger inte för ämnet
            continue
        u = app.korningsunderlag(kid)
        har_jamforelser = bool(post["jamforelser"])
        # Luft (`luft.mkn`) har före och efter som separata analyser, aldrig [[jamforelser]].
        # Läget idag (nuläge utan ritförslag) stöds för ämnen som har nulägesrapport (skyfall, dagsljus,
        # ekologi m.fl. när körningen har giltiga antaganden och scenarier).
        if amne not in ("luft", "buller") and not har_jamforelser and (
            u["slag"] != "lage_idag" or not post["scenarier"]
        ):
            continue
        if amne == "ekologi" and "antaganden" in post and not post["antaganden"]:
            continue
        ut.append(
            {
                "korning_id": post["korning_id"],
                "fraga_id": post["fraga_id"],
                "skapad": k.get("skapad"),
                "slag": u["slag"],
                "scenario": u["scenario"],
                "_har_jamforelser": har_jamforelser,
            }
        )
    ut.sort(key=lambda x: str(x["skapad"] or ""), reverse=True)
    ut.sort(key=lambda x: (RANG.get(str(x["slag"]), 3), 0 if x["_har_jamforelser"] else 1))
    for post_ut in ut:
        post_ut.pop("_har_jamforelser", None)
    return ut


def valj_korning(
    rt: RapportTjanst,
    projekt: str,
    amne: str,
    *,
    korning_id: str | None = None,
    scenario: str | None = None,
) -> dict[str, Any]:
    """Körningen rapporten ska bygga på, som posten ur `korningar_for`.

    `korning_id` anges uttryckligen (valideras mot projektet, ämnet och eventuellt förslag), annars väljs
    användarens senaste körning för `scenario` (förslagets slug), och utan förslag förvalet ovan (inklusive
    läget idag när projektet saknar förslagskörning). Utan körning alls: `UnderlagFel` med vad som ska göras."""
    namn = {
        "skyfall": "skyfall",
        "dagsljus": "dagsljus och sol",
        "ekologi": "ekologi",
        "luft": "luft",
        "buller": "buller",
    }.get(amne, amne)
    kand = korningar_for(rt, projekt, amne)
    if scenario is not None:
        if not rt.tjanst.app.kartverktyg.finns_scenario(projekt, scenario):
            raise UnderlagFel(f"Förslaget '{scenario}' finns inte i projektet.", 404)
        kand_sc = [k for k in kand if isinstance(k["scenario"], dict) and k["scenario"].get("slug") == scenario]
    else:
        kand_sc = kand
    if korning_id is not None:
        post = next((k for k in kand if k["korning_id"] == korning_id), None)
        if post is None:
            # Samma svar för en körning som saknas och en i ett annat projekt: ingen ledtråd om andras körningar.
            raise UnderlagFel(f"Körningen '{korning_id}' finns inte i projektet eller duger inte för {amne}.", 404)
        if scenario is not None and post not in kand_sc:
            raise UnderlagFel(f"Körningen '{korning_id}' hör inte till förslaget '{scenario}'.", 400)
        return post
    if kand_sc:
        return kand_sc[0]
    if scenario is not None:
        raise UnderlagFel(
            f"Förslaget '{scenario}' har ingen klar beräkning av {namn} med före och efter. "
            "Kör beräkningen i steg 2 (Karta & analys) först.",
            409,
        )
    if amne == "luft":
        raise UnderlagFel(
            "Det finns ingen klar luftberäkning (luft.mkn) i projektet. "
            "Ange timserie (CSV) och bakgrundshalt (µg/m³) för att skapa rapporten.",
            409,
        )
    raise UnderlagFel(
        f"Det finns ingen klar beräkning av {namn} (läget idag eller förslag) i projektet. "
        "Kör en beräkning i steg 2 (Karta & analys) först.",
        409,
    )


def korningar_for_samlad(
    rt: RapportTjanst,
    projekt: str,
    amnen: list[str] | tuple[str, ...] | None = None,
    *,
    scenario: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Väljer en klar körning per körbart ämne för en samlad rapport.

    Om `amnen` är `None` upptäcks projektets körbara ämnen automatiskt; saknas något enskilt ämne
    utelämnas det (men om inga körbara ämnen alls finns kastas `UnderlagFel(409)`). Om `amnen` är
    uttryckligen angivet krävs en klar körning för varje begärt ämne.
    """
    from buller.losare_k21 import RAPPORT_SPARRAD
    from rapport.samlad import AMNESORDNING, ar_buller_amne, buller_avvisningsmeddelande

    if amnen is not None:
        if RAPPORT_SPARRAD and any(ar_buller_amne(a) for a in amnen):
            raise UnderlagFel(buller_avvisningsmeddelande(), 400)
        norm: list[str] = []
        for a in amnen:
            na = "dagsljus" if a == "sol" else a
            if na not in AMNESORDNING:
                raise UnderlagFel(f"Okänt ämne '{a}' för samlad rapport.", 400)
            if na not in norm:
                norm.append(na)
        mal = [a for a in AMNESORDNING if a in norm]
        strikt = True
    else:
        mal = list(AMNESORDNING)
        strikt = False

    if scenario is not None and not rt.tjanst.app.kartverktyg.finns_scenario(projekt, scenario):
        raise UnderlagFel(f"Förslaget '{scenario}' finns inte i projektet.", 404)

    valda: dict[str, dict[str, Any]] = {}
    if scenario is None:
        kand_per: dict[str, list[dict[str, Any]]] = {
            a: korningar_for(rt, projekt, a) for a in mal
        }
        spatial_mal = [a for a in mal if a != "luft"]
        spatial_aktiva = [a for a in spatial_mal if kand_per.get(a)]
        if spatial_aktiva:
            slug_tid: dict[str, str] = {}
            slug_domaner: dict[str, set[str]] = {}
            for a in spatial_aktiva:
                for k in kand_per[a]:
                    if k.get("slag") == "forslag" and isinstance(k.get("scenario"), dict):
                        slug = str(k["scenario"].get("slug") or "")
                        if not slug:
                            continue
                        slug_domaner.setdefault(slug, set()).add(a)
                        t = str(k.get("skapad") or "")
                        if t > slug_tid.get(slug, ""):
                            slug_tid[slug] = t

            hela_forslag = [
                s for s, doms in slug_domaner.items() if len(doms) == len(spatial_aktiva)
            ]
            if hela_forslag:
                valt_slug = max(hela_forslag, key=lambda s: slug_tid[s])
                for a in spatial_aktiva:
                    valda[a] = next(
                        k
                        for k in kand_per[a]
                        if k.get("slag") == "forslag"
                        and isinstance(k.get("scenario"), dict)
                        and k["scenario"].get("slug") == valt_slug
                    )
            else:
                icke_forslag = {
                    a: [k for k in kand_per[a] if k.get("slag") != "forslag"]
                    for a in spatial_aktiva
                }
                if all(icke_forslag[a] for a in spatial_aktiva):
                    for a in spatial_aktiva:
                        valda[a] = icke_forslag[a][0]
                elif strikt:
                    saknade = [a for a in spatial_mal if not kand_per.get(a)]
                    if saknade:
                        valj_korning(rt, projekt, saknade[0])
                    raise UnderlagFel(
                        "Projektets körningar har inget gemensamt scenario över de valda ämnena "
                        "(ett ritat förslag finns bara för enstaka ämnen medan övriga enbart har "
                        "läget idag). Kör samma förslag eller läget idag för alla valda ämnen, "
                        "eller ange körningar uttryckligen.",
                        409,
                    )
                else:
                    antal_icke = sum(1 for a in spatial_aktiva if icke_forslag[a])
                    basta_slug = max(
                        slug_domaner,
                        key=lambda s: (len(slug_domaner[s]), slug_tid[s]),
                        default=None,
                    )
                    antal_forslag = len(slug_domaner[basta_slug]) if basta_slug else 0
                    if antal_forslag > antal_icke and basta_slug is not None:
                        for a in spatial_aktiva:
                            for k in kand_per[a]:
                                if (
                                    k.get("slag") == "forslag"
                                    and isinstance(k.get("scenario"), dict)
                                    and k["scenario"].get("slug") == basta_slug
                                ):
                                    valda[a] = k
                                    break
                    else:
                        for a in spatial_aktiva:
                            if icke_forslag[a]:
                                valda[a] = icke_forslag[a][0]
        if strikt:
            saknade_s = [a for a in spatial_mal if a not in valda]
            if saknade_s:
                valj_korning(rt, projekt, saknade_s[0])
        if "luft" in mal:
            if kand_per.get("luft"):
                valda["luft"] = kand_per["luft"][0]
            elif strikt:
                valj_korning(rt, projekt, "luft")
        valda = {a: valda[a] for a in mal if a in valda}
    else:
        for a in mal:
            sc_a = None if a == "luft" else scenario
            try:
                valda[a] = valj_korning(rt, projekt, a, scenario=sc_a)
            except UnderlagFel as exc:
                if exc.status == 409 and sc_a is not None:
                    try:
                        valda[a] = valj_korning(rt, projekt, a)
                        continue
                    except UnderlagFel as exc2:
                        if strikt:
                            raise exc2 from exc
                        continue
                if strikt:
                    raise
    if not valda:
        raise UnderlagFel(
            "Det finns inga klara beräkningar för något körbart ämne i projektet. "
            "Kör beräkningar i steg 2 (Karta & analys) först.",
            409,
        )
    return valda
